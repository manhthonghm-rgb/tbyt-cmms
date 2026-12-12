"""One scoped device view, reusing registry, department, repair, PM and logbook."""
import json
from collections import Counter
from .db import connect, js
from .registry_schema import fingerprint
from .reconciliation import confirmation_basis
from .department import Department,enabled as department_enabled,authorize,scope_device
from .auth import authority_read_snapshot
from .registry import _scope_key
from .service import Error, identifier
from .operational import workflow_ready
from .query import page_rows,unpaged

class Standard:
    def __init__(self,registry,logbook):self.r=registry;self.book=logbook;self.department=Department(registry)

    def department_link(self,c,row):
        data=row['data'];linked=data.get('using_department_id');source=data.get('source_using_department')
        if linked:
            valid=c.execute("SELECT 1 FROM catalog_records WHERE id=? AND kind='department' AND selectable=1",(linked,)).fetchone()
            status='LINKED' if valid else 'INVALID_LINK'
        elif not source:status='MISSING_SOURCE_REFERENCE'
        else:
            count=c.execute("SELECT COUNT(*) FROM catalog_records WHERE kind='department' AND selectable=1 AND name=?",(source,)).fetchone()[0]
            status='UNIQUE_NAME_NOT_LINKED' if count==1 else 'AMBIGUOUS_NAME' if count>1 else 'LABEL_UNMATCHED'
        return {'status':status,'link_complete':status=='LINKED',
                'reference_exception':status in ('INVALID_LINK','MISSING_SOURCE_REFERENCE','AMBIGUOUS_NAME','LABEL_UNMATCHED'),
                'source_review_does_not_complete_link':True,'assignment_applied_by_review':False}

    def _actor(self,c,actor_id,export=False):
        actor=self.r.cmms.actor(c,actor_id,'registry_export' if export else 'read')
        if export and department_enabled(c) and 'department_export' not in actor['permissions']:
            raise Error('Thiếu quyền xuất thông tin tại khoa',403)
        return actor

    def _signature(self,actor):
        return fingerprint({k:actor.get(k) for k in ('id','active','site','role','roles','permissions','department_ids')})

    def _devices(self,c,actor,rows,*,recheck=False):
        # Fetch in one SQLite statement, then check in the caller's original row order.
        ids=[r['device_id'] for r in rows]
        columns='device_id,revision,data_json' if recheck else '*'
        records={r['device_id']:r for r in c.execute(
            'SELECT '+columns+' FROM registry_devices WHERE device_id IN (SELECT value FROM json_each(?))',(js(ids),))}
        allowed=set()
        for projected in rows:
            did=projected['device_id']
            identifier(did,'device_id')
            row=records.get(did)
            if row is None:raise Error('Không tìm thấy hồ sơ tài sản',404)
            device=dict(row)
            raw=device.pop('data_json')
            # The bytes just fetched from the fresh transaction can establish an exact match.
            # Noncanonical legacy JSON still takes the original parsed fingerprint comparison.
            data=projected['data'] if recheck and raw==js(projected['data']) else json.loads(raw)
            device['data']=data
            if not recheck:device['source']=json.loads(device.pop('source_json'))
            if actor['site'] and data.get('site')!=actor['site']:
                raise Error('Tài sản ngoài phạm vi cơ sở được cấp',403)
            scope=_scope_key(data)
            if scope not in allowed:
                scope_device(c,actor,data)
                allowed.add(scope)
            yield device

    def _recheck(self,actor,rows,export=False):
        # New connection sees revocation/expiry or a changed device committed during projection.
        with connect(self.r.db_path) as c, authority_read_snapshot(c):
            current=self._actor(c,actor['id'],export)
            if self._signature(current)!=self._signature(actor):raise Error('Quyền đã đổi; tải lại danh sách',403)
            for row,device in zip(rows,self._devices(c,current,rows,recheck=True)):
                if export and department_enabled(c):authorize(c,current,device['data'].get('using_department_id'),'department_export',site=device['data'].get('site'))
                if device['revision']!=row['revision'] or (device['data'] is not row['data'] and fingerprint(device['data'])!=fingerprint(row['data'])):
                    raise Error('Hồ sơ đã đổi khi tải; thử lại',409)

    def review(self,c,row):
        if not c.execute("SELECT 1 FROM sqlite_master WHERE name='reconciliation_items'").fetchone():
            return {'status':'WAIT_CONFIRMATION','reason':'NO_SOURCE_REVIEW'}
        item=c.execute('''SELECT i.*,r.source_sha FROM reconciliation_items i JOIN reconciliation_runs r ON r.id=i.run_id
          WHERE i.device_id=? ORDER BY r.at DESC,r.rowid DESC LIMIT 1''',(row['device_id'],)).fetchone()
        if not item:return {'status':'WAIT_CONFIRMATION','reason':'OUTSIDE_REVIEWED_SOURCE_SCOPE'}
        if item['device_revision']!=row['revision'] or item['device_hash']!=fingerprint(row['data']):
            return {'status':'WAIT_CONFIRMATION','reason':'CHANGED_AFTER_SOURCE_REVIEW'}
        payload=json.loads(item['result_json'])
        # A confirmation may expire because source provenance changed without a data edit.
        stored=c.execute('SELECT * FROM registry_devices WHERE device_id=?',(row['device_id'],)).fetchone()
        basis=confirmation_basis(c,stored)
        if payload.get('business_confirmation') and not basis:
            return {'status':'WAIT_CONFIRMATION','reason':'CHANGED_AFTER_BUSINESS_CONFIRMATION'}
        return {'status':item['status'],'run_id':item['run_id'],'source_sha256':item['source_sha'],
                'business_confirmation':basis,'findings':payload['findings'],'clinical_permission_granted':False}

    def list(self,actor_id,filters=None,export=False):
        filters=unpaged(filters) if export else (filters or {})
        if filters.get('source_review') not in (None,'','RECONCILED','WAIT_CONFIRMATION'):raise Error('Bộ lọc đối soát không hợp lệ')
        rows=self.r.list(actor_id,filters)
        with connect(self.r.db_path) as c, authority_read_snapshot(c):
            actor=self._actor(c,actor_id,export);items=[];devices={}
            has_department=department_enabled(c)
            show_state=has_department and workflow_ready(c,'department_policy')
            has_reviews=c.execute("SELECT 1 FROM sqlite_master WHERE name='reconciliation_items'").fetchone() if rows else None
            department_links={}
            for row,device in zip(rows,self._devices(c,actor,rows)):
                if device['revision']!=row['revision']:raise Error('Hồ sơ đã đổi',409)
                review=self.review(c,row) if has_reviews else {'status':'WAIT_CONFIRMATION','reason':'NO_SOURCE_REVIEW'}
                if filters.get('source_review') and review['status']!=filters['source_review']:continue
                devices[row['device_id']]=device
                data=row['data']
                key=(data.get('using_department_id'),data.get('source_using_department'))
                if all(isinstance(k,str) or k is None for k in key):
                    if key not in department_links:department_links[key]=self.department_link(c,row)
                    link=dict(department_links[key])
                else:link=self.department_link(c,row)
                items.append({**row,'source_review':review,'department_link':link})
            page=page_rows(items,filters)
            visible=page.pop('rows')
            snapshot=self.department.page_state_snapshot(c,[devices[r['device_id']] for r in visible]) if show_state and visible else None
            for item in visible:
                item['department_state']=self.department.state(c,actor,devices[item['device_id']],snapshot=snapshot) if show_state else None
            export_allowed='registry_export' in actor['permissions'] and (not has_department or 'department_export' in actor['permissions'])
        self._recheck(actor,rows,export)
        counts=Counter(x['source_review']['status'] for x in items)
        return {'devices':visible,**page,'count':len(items),'review_counts':dict(counts),'scope':'CURRENT_PERMISSIONS_AND_FILTERS','export_allowed':export_allowed,
                'department_link_counts':dict(Counter(x['department_link']['status'] for x in items)),
                'department_reference_exceptions':sum(x['department_link']['reference_exception'] for x in items),
                'department_links_incomplete':sum(not x['department_link']['link_complete'] for x in items),
                'device_identity':'SHARED_STABLE_DEVICE_ID','clinical_permission_granted_by_review':False}

    def detail(self,actor_id,device_id,base):
        book=self.book.detail(actor_id,device_id,base);row=book['registry']
        with connect(self.r.db_path) as c:
            actor=self._actor(c,actor_id)
            axes=self.department.state(c,actor,row) if department_enabled(c) and workflow_ready(c,'department_policy') else None
            review=self.review(c,row)
            link=self.department_link(c,row)
        self._recheck(actor,[row])
        return {'device_id':device_id,'revision':row['revision'],'registry':row,'source_review':review,
                'department_link':link,'department_state':axes,'repair':book['flow'],'certification':book['certification'],
                'maintenance':book['maintenance'],'logbook':book,'same_device_no_duplicate_input':True}
