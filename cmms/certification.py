"""Versioned certification; F02 and registry references remain separate sources."""
import json
import unicodedata
from datetime import date, datetime, timezone, timedelta
from stat import S_ISREG
from .db import connect, audit, js, now
from .service import Error, required, identifier, new_id, timestamp
from .department import scope_device, Department
from .presentation import department_reference

SCHEMA='''
CREATE TABLE IF NOT EXISTS certification_records (
 id TEXT PRIMARY KEY, device_id TEXT NOT NULL REFERENCES registry_devices(device_id),
 scope TEXT, revision INTEGER NOT NULL CHECK(revision=1), payload_json TEXT NOT NULL,
 actor_id TEXT NOT NULL, at TEXT NOT NULL, predecessor_id TEXT REFERENCES certification_records(id), reason TEXT
);
CREATE TABLE IF NOT EXISTS certification_confirmations (
 id TEXT PRIMARY KEY, record_id TEXT NOT NULL UNIQUE REFERENCES certification_records(id),
 device_id TEXT NOT NULL, scope TEXT NOT NULL, predecessor_id TEXT REFERENCES certification_records(id),
 predecessor_version INTEGER NOT NULL, effective_at TEXT NOT NULL,
 actor_id TEXT NOT NULL, authority_ref TEXT NOT NULL, at TEXT NOT NULL,
 UNIQUE(device_id,scope,predecessor_id)
);
CREATE UNIQUE INDEX IF NOT EXISTS certification_one_root ON certification_confirmations(device_id,scope) WHERE predecessor_id IS NULL;
CREATE TABLE IF NOT EXISTS certification_monitoring (
 id TEXT PRIMARY KEY, device_id TEXT NOT NULL REFERENCES registry_devices(device_id), revision INTEGER NOT NULL,
 mode TEXT NOT NULL CHECK(mode IN ('YES','NO','UNKNOWN')), scopes_json TEXT NOT NULL,
 relationship_verified INTEGER NOT NULL, basis TEXT NOT NULL, actor_id TEXT NOT NULL, at TEXT NOT NULL,
 UNIQUE(device_id,revision)
);
CREATE TABLE IF NOT EXISTS actor_identities (
 actor_id TEXT PRIMARY KEY REFERENCES actors(id), person_id TEXT NOT NULL, verified INTEGER NOT NULL
);
'''

GROUP_SCHEMA='''
CREATE TABLE IF NOT EXISTS certification_group_assignments (
 id TEXT PRIMARY KEY, device_id TEXT NOT NULL REFERENCES registry_devices(device_id),
 revision INTEGER NOT NULL, groups_json TEXT NOT NULL, basis TEXT NOT NULL,
 actor_id TEXT NOT NULL, at TEXT NOT NULL, UNIQUE(device_id,revision)
);
'''

def enabled(c):
    return bool(c.execute("SELECT 1 FROM sqlite_master WHERE name='certification_records' AND type='table'").fetchone())

def initialize_certification(path):
    from .repair_workflow import Workflow
    from .service import Service
    with connect(path) as c:
        Workflow(Service(path)).guard(c)
        c.executescript(SCHEMA+GROUP_SCHEMA)
        if 'started_at' not in {r[1] for r in c.execute('PRAGMA table_info(work_orders)')}:
            c.execute('ALTER TABLE work_orders ADD COLUMN started_at TEXT')
        for table in ('certification_records','certification_confirmations','certification_monitoring','certification_group_assignments'):
            for op in ('UPDATE','DELETE'):
                c.execute(f"CREATE TRIGGER IF NOT EXISTS {table}_no_{op.lower()} BEFORE {op} ON {table} BEGIN SELECT RAISE(ABORT,'certification history is append only'); END")
        c.execute("INSERT OR IGNORE INTO registry_meta VALUES('certification_policy',?)",(js({'mode':'KIỂM THỬ','thresholds':[30,7],'approved':False,'expiry_inclusive':True,'source':'Đề xuất v1.1; chưa là quy tắc bệnh viện'}),))

def calendar_day(value,field):
    if value in (None,''):return None
    try:
        if not isinstance(value,str) or date.fromisoformat(value).isoformat()!=value:raise ValueError()
    except ValueError:raise Error('Ngày không hợp lệ: '+field)
    return value

class Certification:
    GROUPS={'radiation','medical','measuring','safety'}
    LABELS={'failed':'Không đạt / chờ xác minh','expired':'Quá hạn','missing':'Thiếu hồ sơ / Cần đối soát','file_recheck':'Đã lưu chứng nhận · Chờ quét lại tệp','unknown':'Chưa xác định diện kiểm định','today':'Đến hạn hôm nay','soon':'Sắp hết hạn','valid':'Còn hạn','unmonitored':'Không theo dõi kiểm định'}
    PRIORITY={k:i for i,k in enumerate(LABELS)}
    def __init__(self,registry,clock=None):
        self.r=registry;self.s=registry.cmms;self.clock=clock or (lambda:datetime.now(timezone.utc))

    def guard(self,c):
        from .repair_workflow import Workflow
        Workflow(self.s).guard(c)
        if not enabled(c):raise Error('Chưa cấu hình kiểm định trên DB KIỂM THỬ',409)
        from .auth import operational,workflow_settings
        if operational(c):policy=workflow_settings(c,'certification_policy')
        else:policy=json.loads(c.execute("SELECT value FROM registry_meta WHERE key='certification_policy'").fetchone()[0])
        thresholds=policy.get('thresholds')
        if not isinstance(thresholds,list) or any(type(v)!=int or v<0 for v in thresholds) or len(thresholds)!=len(set(thresholds)) or type(policy.get('expiry_inclusive'))!=bool:
            raise Error('Explicit certification thresholds and expiry boundary required',409)
        return policy

    def day(self,c,instant=None):
        from .department import Department
        return Department(self.r,(lambda:datetime.fromisoformat(instant)) if instant else self.clock).day(c)

    def monitor(self,c,did,as_of=None):
        row=c.execute('SELECT * FROM certification_monitoring WHERE device_id=?'+(' AND at<=?' if as_of else '')+' ORDER BY revision DESC LIMIT 1',(did,as_of) if as_of else (did,)).fetchone()
        return {**dict(row),'scopes':json.loads(row['scopes_json'])} if row else {'revision':0,'mode':'UNKNOWN','scopes':[],'relationship_verified':False,'basis':None}

    def grouping(self,c,did,as_of=None):
        from .inspection_migration import extensions_enabled
        if not extensions_enabled(c):return {'inspection_groups':[],'inspection_group_revision':0,'inspection_groups_available':False}
        if not c.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='certification_group_assignments'").fetchone():
            return {'inspection_groups':[], 'inspection_group_revision':0, 'inspection_groups_available':False}
        row=c.execute('SELECT groups_json,revision FROM certification_group_assignments WHERE device_id=?'+(' AND at<=?' if as_of else '')+' ORDER BY revision DESC LIMIT 1',(did,as_of) if as_of else (did,)).fetchone()
        return {'inspection_groups':json.loads(row['groups_json']) if row else [], 'inspection_group_revision':row['revision'] if row else 0, 'inspection_groups_available':True}

    def current(self,c,did,scope,instant=None):
        instant=datetime.fromisoformat(instant).astimezone(timezone.utc).isoformat() if instant else self.clock().astimezone(timezone.utc).isoformat();head=None;version=0
        while True:
            row=c.execute('''SELECT r.*,f.effective_at,f.authority_ref,f.actor_id confirmer,f.id confirmation_id
                FROM certification_confirmations f JOIN certification_records r ON r.id=f.record_id
                WHERE f.device_id=? AND f.scope=? AND f.predecessor_id IS ? AND f.effective_at<=? AND f.at<=?''',
                (did,scope,head['id'] if head else None,instant,instant)).fetchone()
            if not row:break
            head={**dict(row),'payload':json.loads(row['payload_json'])};version=head['revision']
        return head,version

    def file_ready(self,c,actor,payload,did,authorize=True):
        from .repair_workflow import Workflow
        ref={'document_id':payload.get('document_id'),'version_id':payload.get('version_id')}
        identifier(ref['document_id'],'document_id');identifier(ref['version_id'],'version_id')
        if authorize:_,links=self.r._document_access(c,actor,ref['document_id'])
        else:links=c.execute('SELECT device_id FROM document_asset_links l WHERE document_id=? AND NOT EXISTS(SELECT 1 FROM document_unlinks u WHERE u.device_id=l.device_id AND u.document_id=l.document_id)',(ref['document_id'],)).fetchall()
        if did not in {r['device_id'] for r in links}:raise Error('Chứng nhận chưa liên kết đúng máy',409)
        Workflow(self.s).file_ready(c,actor,ref,None,check_access=authorize)

    def file_recheck_pending(self,c,payload):
        """Describe a retained file without granting proof of current safety."""
        storage=self.s.storage
        if not storage:return False
        row=c.execute('''SELECT a.*,b.storage_key,b.stored_bytes FROM document_versions v
            JOIN storage_attachments a ON a.version_id=v.id JOIN storage_blobs b ON b.id=a.blob_id
            WHERE v.id=? AND v.document_id=? AND a.tenant=? AND b.tenant=a.tenant AND b.scope=a.scope
            AND a.safety='CLEAN' AND (a.status IN ('READY','PRESERVED','NO_BENEFIT')
                OR (a.status='CHECKING' AND a.reason='SCANNER_VERSION_CHANGED'))''',
            (payload['version_id'],payload['document_id'],storage.config.tenant)).fetchone()
        if not row or storage.attachment_status(row,c)['reason']!='SCAN_PROOF_NOT_CURRENT':return False
        try:
            retained=storage.path(row['storage_key']).stat()
        except (OSError,ValueError,Error):return False
        return S_ISREG(retained.st_mode) and retained.st_size==row['stored_bytes']

    def state(self,c,actor,did,as_of=None,snapshot=None,*,include_documents=True):
        from .composition import current_scope
        # Department supplies only already validated facts from its own BEGIN.
        # Copy before historical substitution; file safety is still checked per source.
        document_links=snapshot.get('document_links') if snapshot is not None else None
        device=dict(snapshot['device']) if snapshot is not None else self.r._device(c,actor,did)
        if snapshot is not None:device['data']=dict(device['data'])
        policy=snapshot['policy'] if snapshot is not None else self.guard(c)
        thresholds=sorted(policy['thresholds']);instant=datetime.fromisoformat(as_of).astimezone(timezone.utc).isoformat() if as_of else self.clock().astimezone(timezone.utc).isoformat();today=snapshot['today'] if snapshot is not None else self.day(c,instant)
        empty_facts=snapshot is not None and snapshot.get('empty_facts',False)
        if as_of and not empty_facts:
            historical=c.execute('SELECT data_json FROM registry_versions WHERE device_id=? AND recorded_at<=? ORDER BY revision DESC LIMIT 1',(did,instant)).fetchone()
            device['data']=json.loads(historical[0]) if historical else {}
        monitoring={'revision':0,'mode':'UNKNOWN','scopes':[],'relationship_verified':False,'basis':None} if empty_facts else self.monitor(c,did,as_of)
        records=[] if empty_facts else c.execute('''SELECT r.id,r.scope,json_extract(r.payload_json,'$.result') AS result,f.record_id AS confirmed
            FROM certification_records r LEFT JOIN certification_confirmations f ON f.record_id=r.id AND f.at<=?
            WHERE r.device_id=?'''+(' AND r.at<=?' if as_of else '')+' ORDER BY r.rowid',
            (instant,did,instant) if as_of else (instant,did)).fetchall()
        references=[] if empty_facts else c.execute("SELECT id FROM registry_links WHERE device_id=? AND kind='KIEM_DINH'"+(' AND at<=?' if as_of else ''),(did,as_of) if as_of else (did,)).fetchall()
        scopes=set(monitoring['scopes'])|{r['scope'] for r in records};details=[];alerts=[];corrected=set();heads={}
        unclassified=monitoring['mode']=='UNKNOWN' and not records and not references
        for scope in scopes:
            heads[scope]=self.current(c,did,scope,instant);cursor=heads[scope][0]
            while cursor and cursor.get('predecessor_id'):
                corrected.add(cursor['predecessor_id']);old=c.execute('SELECT * FROM certification_records WHERE id=?',(cursor['predecessor_id'],)).fetchone();cursor=dict(old) if old else None
        if None in scopes and not any(r['scope'] is None and r['id'] not in corrected for r in records):scopes.remove(None)
        for scope in sorted(scopes,key=lambda s:s or ''):
            current,revision=heads[scope];p=current['payload'] if current else {};label='unknown' if unclassified else 'missing';days=None;complete=False
            if current:
                covered=current_scope(device['data'],p.get('composition_scope_snapshot')) and (device['data'].get('record_kind')!='SYSTEM' or (p.get('composition_scope_snapshot') or {}).get('kind')=='SYSTEM')
                complete=covered and bool(p.get('issued_on') or p.get('performed_on')) and all(p.get(k) for k in ('expires_on','number','organization','document_id','version_id'))
                if not covered:alerts.append({'scope':scope,'kind':'missing','message':'Chứng nhận thành phần hoặc cấu thành cũ không xác nhận toàn hệ thống'})
                if p.get('result')=='FAILED':label='failed'
                elif complete:
                    try:self.file_ready(c,actor,p,did,authorize=False)
                    except Error as error:
                        complete=False
                        if error.status==423 and self.file_recheck_pending(c,p):label='file_recheck'
                    if complete or label=='file_recheck':
                        days=(date.fromisoformat(p['expires_on'])-date.fromisoformat(today)).days
                    if complete:
                        label='expired' if days<0 or (days==0 and not policy['expiry_inclusive']) else 'today' if days==0 else 'soon' if thresholds and days<=thresholds[-1] else 'valid'
                if label=='file_recheck':alerts.append({'scope':scope,'kind':'file_recheck','message':'PDF chứng nhận đã lưu. Tệp mở được sau khi kiểm tra an toàn lại thành công.'})
                elif not complete:alerts.append({'scope':scope,'kind':'missing','message':'Thiếu bằng chứng / hồ sơ chưa hoàn chỉnh'})
            pending=[r['id'] for r in records if r['scope']==scope and r['id'] not in corrected and r['result']=='FAILED' and not r['confirmed']]
            if pending:label='failed';alerts.append({'scope':scope,'kind':'failed','message':'Không đạt chưa xác nhận · chờ xác minh','record_ids':pending})
            color='red' if label in ('failed','expired') else 'orange' if label=='today' or (label=='soon' and days<=thresholds[0]) else 'yellow' if label=='soon' else 'teal' if label=='valid' else 'amber'
            # Aggregate callers need dates/result only. Keep every source/completeness gate
            # above, without projecting document metadata or reauthorizing shared-file
            # details that are never returned by that caller. Detail/list default is unchanged.
            summary={'payload':{k:p.get(k) for k in ('expires_on','result')}} if current else None
            details.append({'scope':scope,'current':self.visible(c,actor,current,document_links=document_links) if current and include_documents else summary,'version':revision,'label':label,'label_text':self.LABELS[label],'color':color,'days_remaining':days,'complete':bool(complete),'pending_failed':bool(pending)})
        labels=[d['label'] for d in details]
        unresolved=monitoring['mode']=='UNKNOWN' or not monitoring['scopes'] or not monitoring['relationship_verified'] or any(s not in monitoring['scopes'] for s in scopes)
        if references and not records:unresolved=True;alerts.append({'kind':'missing','message':'Tham chiếu KIEM_DINH cũ chỉ là nguồn cần đối soát','reference_ids':[r['id'] for r in references]})
        if unresolved:labels.append('unknown' if unclassified else 'missing')
        if monitoring['mode']=='NO' and not records:label='unmonitored'
        else:label=min(labels or ['missing'],key=lambda k:self.PRIORITY[k])
        nearest=min((d['current']['payload']['expires_on'] for d in details if d['current'] and d['complete'] and d['current']['payload'].get('result')=='PASSED'),default=None)
        recorded=min((d['current']['payload']['expires_on'] for d in details if d['days_remaining'] is not None),default=None)
        color=next((d['color'] for d in sorted(details,key=lambda d:d['days_remaining'] if d['days_remaining'] is not None else 999999) if d['label']==label),'amber')
        from .auth import operational
        from .lifecycle import projection
        return {'lifecycle':snapshot['lifecycle'] if snapshot is not None else projection(c,did,as_of),'label':label,'label_text':self.LABELS[label],'color':color,'today':today,'monitoring':monitoring,'scopes':details,'alerts':alerts,'nearest_expiry':nearest,**({'recorded_expiry':recorded} if recorded!=nearest else {}),'mode':'OPERATIONAL' if (snapshot['operational'] if snapshot is not None else operational(c)) else 'KIỂM THỬ','policy_approved':bool(policy.get('approved')),'policy_revision':policy.get('revision'),'thresholds':policy['thresholds'],'expiry_inclusive':policy['expiry_inclusive']}

    def visible(self,c,actor,row,*,document_links=None):
        item=dict(row);item.pop('payload_json',None);p=item.get('payload') or json.loads(row['payload_json']);p=dict(p)
        if p.get('document_id'):
            try:
                doc_id=p['document_id']
                if document_links is not None:identifier(doc_id,'document_id')
                if document_links is None or doc_id not in document_links:
                    _,links=self.r._document_access(c,actor,doc_id)
                    devices={link['device_id'] for link in links}
                    if document_links is not None:document_links[doc_id]=devices
                else:
                    devices=document_links[doc_id]
                if row['device_id'] not in devices:raise Error('Chứng nhận không còn gắn với thiết bị',403)
            except Error:p.pop('document_id',None);p.pop('version_id',None);p['file_access']='DENIED'
        item['payload']=p;return item

    def department_display(self,c,device,as_of=None):
        # Resolve only after _device ACLs. A historical label uses its own source
        # revision; current keys remain intact for access checks and filters.
        data=device['data']
        if as_of:
            row=c.execute('SELECT data_json FROM registry_versions WHERE device_id=? AND recorded_at<=? ORDER BY revision DESC LIMIT 1',(device['device_id'],as_of)).fetchone()
            data=json.loads(row[0]) if row else {}
        reference=department_reference(c,data,historical=bool(as_of))
        return {'using_department_name':reference['label'],'department':reference}

    def record_documents(self,c,actor,did,history,as_of):
        documents={record['id']:[] for record in history}
        if not history or 'files_read' not in actor['permissions']:return documents
        for record in history:
            p=record['payload']
            if p.get('document_id') and p.get('version_id'):
                version=c.execute('SELECT id AS version_id,document_id,file_name FROM document_versions WHERE id=? AND document_id=?',
                                  (p['version_id'],p['document_id'])).fetchone()
                if version:documents[record['id']].append(dict(version))
        # Supplemental files use the existing immutable version metadata and device ACL.
        rows=c.execute('''SELECT v.id AS version_id,v.document_id,v.file_name,
                                 json_extract(v.metadata_json,'$.certification_record_id') AS record_id
                          FROM document_asset_links l JOIN document_versions v ON v.document_id=l.document_id
                          WHERE l.device_id=? AND json_type(v.metadata_json,'$.certification_record_id')='text'
                            AND (? IS NULL OR v.uploaded_at<=?) ORDER BY v.uploaded_at,v.id''',(did,as_of,as_of))
        for row in rows:
            files=documents.get(row['record_id'])
            if files is None or any(f['version_id']==row['version_id'] for f in files):continue
            try:
                _,links=self.r._document_access(c,actor,row['document_id'])
                if not any(link['device_id']==did for link in links):continue
            except Error:continue
            files.append({key:row[key] for key in ('version_id','document_id','file_name')})
        return documents

    def detail(self,actor_id,did,as_of=None):
        from .department import grants
        with connect(self.r.db_path) as c:
            c.execute('BEGIN');actor=self.s.actor(c,actor_id);device=self.r._device(c,actor,did);observed=grants(c,actor_id)
            if as_of:
                as_of=datetime.fromisoformat(timestamp(as_of)).astimezone(timezone.utc).isoformat()
                if datetime.fromisoformat(as_of)>self.clock():raise Error('Không xem trạng thái tương lai')
            state=self.state(c,actor,did,as_of)
            history=[self.visible(c,actor,r) for r in c.execute('SELECT * FROM certification_records WHERE device_id=?'+(' AND at<=?' if as_of else '')+' ORDER BY rowid DESC',(did,as_of) if as_of else (did,))]
            # Resolve only the people already referenced by this authorized device.
            from .presentation import RecordPresenter
            presenter=RecordPresenter(c,ids=[r['actor_id'] for r in history])
            documents=self.record_documents(c,actor,did,history,as_of)
            for record in history:
                record['presentation']={'actor':presenter.actor(record['actor_id'],record['payload'])}
                record['documents']=documents[record['id']]
            confirmations=[dict(r) for r in c.execute('SELECT * FROM certification_confirmations WHERE device_id=?'+(' AND at<=?' if as_of else ''),(did,as_of) if as_of else (did,))]
            references=c.execute("SELECT 1 FROM registry_links WHERE device_id=? AND kind='KIEM_DINH'"+(' AND at<=?' if as_of else '')+' LIMIT 1',(did,as_of) if as_of else (did,)).fetchone()
            result={'device_id':did,'data':device['data'],**self.grouping(c,did,as_of),**self.department_display(c,device,as_of),'registry_revision':device['revision'],**state,'history':history,'has_inspection_history':bool(history or references),'confirmations':confirmations,'record_state':device['state'],'permissions':[] if device['state']=='CANCELLED' else actor['permissions'],'as_of':as_of,'historical_read_only':bool(as_of) or device['state']=='CANCELLED'}
        from .scoped_read import recheck,certificate_references
        refs=[{'document_id':p['document_id'],'version_id':p.get('version_id')} for p in (item['payload'] for item in history) if p.get('document_id')]
        refs.extend(file for files in documents.values() for file in files)
        refs+=certificate_references(state)
        recheck(self.r,actor,did,observed,refs)
        return result

    def list(self,actor_id,filters=None):
        from .query import page_rows,calendar_range,in_calendar_range
        filters=filters or {};rows=[];departments={};scoped_total=0;group_counts={g:0 for g in sorted(self.GROUPS)};expiry=calendar_range(filters,'expiry_from','expiry_to')
        def fold(value):
            return ''.join(ch for ch in unicodedata.normalize('NFD',value.casefold().replace('đ','d')) if not unicodedata.combining(ch))
        query=filters.get('q') or ''
        if not isinstance(query,str):raise Error('Nội dung tìm kiếm không hợp lệ')
        query=fold(query.strip())
        group_filter=filters.get('inspection_group')
        if group_filter and group_filter not in self.GROUPS|{'all'}:raise Error('Nhóm kiểm định không hợp lệ')
        with connect(self.r.db_path) as c:
            c.execute('BEGIN');policy=self.guard(c);actor=self.s.actor(c,actor_id)
            from .inspection_migration import extensions_enabled,require_extensions
            groups_enabled=extensions_enabled(c)
            if group_filter:require_extensions(c)
            if group_filter and not c.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='certification_group_assignments'").fetchone():raise Error('Chưa cấu hình nhóm kiểm định',409)
            from .department import grants
            observed=grants(c,actor_id);visible=set()
            as_of=datetime.fromisoformat(timestamp(filters['as_of'])).astimezone(timezone.utc).isoformat() if filters.get('as_of') else None
            if as_of and datetime.fromisoformat(as_of)>self.clock():raise Error('Không xem trạng thái tương lai')
            grouped={}
            if groups_enabled and c.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='certification_group_assignments'").fetchone():
                sql='SELECT device_id,groups_json,revision,ROW_NUMBER() OVER (PARTITION BY device_id ORDER BY revision DESC) AS rank FROM certification_group_assignments'
                args=()
                if as_of:sql+=' WHERE at<=?';args=(as_of,)
                grouped={r['device_id']:{'inspection_groups':json.loads(r['groups_json']),'inspection_group_revision':r['revision'],'inspection_groups_available':True} for r in c.execute('SELECT * FROM ('+sql+') WHERE rank=1',args)}
            from .auth import operational
            from .lifecycle import enabled as lifecycle_enabled,projections,projection
            life=projections(c,as_of) if lifecycle_enabled(c) else None;today=self.day(c,as_of);real=operational(c)
            facts={r[0] for r in c.execute("SELECT device_id FROM certification_monitoring UNION SELECT device_id FROM certification_records UNION SELECT device_id FROM registry_links WHERE kind='KIEM_DINH'")}
            for raw,data in sorted(self.r._visible_records(c,actor),key=lambda item:item[0]['device_id']):
                if raw['state']=='CANCELLED':continue
                did=raw['device_id'];d={**dict(raw),'data':data}
                visible.add(did);scoped_total+=1;dep=data.get('using_department_id')
                for group in set(grouped.get(did,{}).get('inspection_groups',[])) & self.GROUPS:group_counts[group]+=1
                grouping=grouped.get(did,{'inspection_groups':[],'inspection_group_revision':0,'inspection_groups_available':True}) if group_filter else None
                if group_filter and (not grouping['inspection_groups'] if group_filter=='all' else group_filter not in grouping['inspection_groups']):continue
                if dep and dep not in departments:
                    name=c.execute("SELECT name FROM catalog_records WHERE id=? AND kind='department'",(dep,)).fetchone();departments[dep]={'id':dep,'name':name[0] if name else dep}
                if filters.get('department_id') and (dep not in (None,'') if filters['department_id']=='__MISSING__' else dep!=filters['department_id']):continue
                if query and query not in fold(' '.join(str(d['data'].get(k) or '') for k in ('asset_code','bhxh_code','device_name','serial_number','model'))):continue
                snapshot={'device':d,'policy':policy,'today':today,'lifecycle':life[did] if life is not None else projection(c,did,as_of),'operational':real,'empty_facts':did not in facts}
                state=self.state(c,actor,did,as_of,snapshot=snapshot)
                recorded_expiry=state.get('recorded_expiry',state['nearest_expiry'])
                if not in_calendar_range(recorded_expiry,expiry):continue
                rows.append({'device_id':did,'data':data,**(grouping or {}),**self.department_display(c,d,as_of),**state,'recorded_expiry':recorded_expiry})
            if filters.get('label'):rows=[r for r in rows if r['label']==filters['label']]
            counts={k:sum(r['label']==k for r in rows) for k in self.LABELS};page=page_rows(rows,filters)
            from .auth import operational
            self.s.actor(c,actor_id)
            result={**page,'scoped_total':scoped_total,'group_counts':group_counts,'departments':sorted(departments.values(),key=lambda d:(d['name'],d['id'])),'counts':counts,'today':self.day(c,as_of),'as_of':as_of,'historical_read_only':bool(as_of),'mode':'OPERATIONAL' if operational(c) else 'KIỂM THỬ','policy':self.guard(c),'timezone':Department(self.r,self.clock).guard(c)['timezone'],'permissions':actor['permissions'],'scope':'CURRENT_ROLE_AND_FILTERS'}
        # A fresh read sees revocations and device moves committed during projection.
        with connect(self.r.db_path) as c:
            c.execute('BEGIN');current=self.s.actor(c,actor_id)
            if grants(c,actor_id)!=observed:raise Error('Phạm vi quyền đã đổi; tải lại',403)
            if {raw['device_id'] for raw,_ in self.r._visible_records(c,current,visible) if raw['state']!='CANCELLED'}!=visible:
                raise Error('Phạm vi hồ sơ đã đổi; tải lại',403)
            from .scoped_read import check_references,certificate_references
            cache={}
            for row in result['rows']:
                check_references(c,self.r,current,row['device_id'],certificate_references(row),cache)
        return result

    def calendar(self,actor_id):
        """Lightweight day rollover check; does not project the device catalogue."""
        with connect(self.r.db_path) as c:
            self.s.actor(c,actor_id);self.guard(c)
            return {'today':self.day(c),'timezone':Department(self.r,self.clock).guard(c)['timezone']}

    def export(self,actor_id,filters=None):
        from .query import unpaged
        with connect(self.r.db_path) as c:
            c.execute('BEGIN IMMEDIATE');actor=self.s.actor(c,actor_id,'registry_export');data=self.list(actor_id,unpaged(filters))
            for r in data['rows']:scope_device(c,actor,r['data'],'registry_export')
            return js({**data,'export_scope':'ALL_FILTERED_ROWS'}).encode('utf8')

    def mutate(self,actor_id,action,payload,*,require_group=False):
        permission={'monitor':'cert_manage','group':'cert_manage','save':'cert_write','confirm':'cert_confirm'}.get(action)
        if not permission:raise Error('Thao tác kiểm định không hợp lệ')
        def target(c,actor):
            self.guard(c);d=self.r._device(c,actor,payload.get('device_id'));self.r._require_active(d);scope_device(c,actor,d['data'],permission)
            if require_group and action!='group':
                from .inspection_migration import require_extensions
                require_extensions(c)
                if not self.grouping(c,d['device_id'])['inspection_groups']:raise Error('Thiết bị chưa thuộc nhóm kiểm định; chỉ xem lịch sử',409)
            if action=='confirm':
                if not actor.get('authority_ref'):raise Error('Căn cứ thẩm quyền xác nhận không còn hiệu lực',403)
                row=c.execute('SELECT * FROM certification_records WHERE id=? AND device_id=?',(payload.get('record_id'),d['device_id'])).fetchone()
                if row:self.file_scope(c,actor,json.loads(row['payload_json']),d['device_id'])
            elif action=='save':
                fields=payload.get('fields')
                if not isinstance(fields,dict):raise Error('Trường chứng nhận không hợp lệ')
                self.file_scope(c,actor,fields,d['device_id'])
            return d
        def change(c,actor):
            d=target(c,actor);did=d['device_id'];policy=self.guard(c)
            if action=='group':
                from .inspection_migration import require_extensions
                require_extensions(c)
                if not c.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='certification_group_assignments'").fetchone():raise Error('Chưa cấu hình nhóm kiểm định',409)
                groups=payload.get('groups');basis=payload.get('basis');old=self.grouping(c,did)
                if type(payload.get('expected_revision')) is not int or payload['expected_revision']!=old['inspection_group_revision']:raise Error('Nhóm vừa thay đổi; tải lại',409)
                if not isinstance(groups,list) or any(not isinstance(x,str) or x not in self.GROUPS for x in groups) or len(groups)!=len(set(groups)):raise Error('Nhóm kiểm định không hợp lệ')
                if not isinstance(basis,str) or not basis.strip() or len(basis)>10000:raise Error('Cần căn cứ phân nhóm')
                rid=new_id('CERT-GROUP');rev=old['inspection_group_revision']+1
                c.execute('INSERT INTO certification_group_assignments VALUES(?,?,?,?,?,?,?)',(rid,did,rev,js(sorted(groups)),basis.strip(),actor_id,now()))
                result={'id':rid,'revision':rev,'device_id':did,'groups':sorted(groups)}
            elif action=='monitor':
                required(payload,'basis');old=self.monitor(c,did)
                if payload.get('expected_revision')!=old['revision']:raise Error('Phân loại vừa thay đổi; tải lại',409)
                mode=payload.get('mode');scopes=payload.get('scopes');verified=payload.get('relationship_verified')
                if mode not in ('YES','NO','UNKNOWN') or not isinstance(scopes,list) or len(scopes)>20 or len(scopes)!=len(set(scopes)) or any(not isinstance(s,str) or not s.strip() or len(s)>128 for s in scopes) or type(verified)!=bool:raise Error('Phân loại / phạm vi không hợp lệ')
                if mode=='YES' and not scopes:raise Error('Cần xác định ít nhất một phạm vi bắt buộc')
                if mode=='NO' and c.execute('SELECT 1 FROM certification_records WHERE device_id=?',(did,)).fetchone():raise Error('Không chuyển Không theo dõi để che hồ sơ đã ghi; cần đối soát có căn cứ',409)
                rid=new_id('CERT-MON');rev=old['revision']+1
                c.execute('INSERT INTO certification_monitoring VALUES(?,?,?,?,?,?,?,?,?)',(rid,did,rev,mode,js(scopes),verified,payload['basis'],actor_id,now()))
                result={'id':rid,'revision':rev,'device_id':did}
            elif action=='save':
                p=payload.get('fields')
                allowed={'scope','result','performed_on','issued_on','expires_on','number','organization','source_ref','source_checked','document_id','version_id','operation_scope'}
                if not isinstance(p,dict) or set(p)-allowed:raise Error('Trường chứng nhận không hợp lệ')
                p=dict(p)
                from .composition import operation
                p['composition_scope_snapshot']=operation(d['data'],p.pop('operation_scope',None),d['revision'])
                if p.get('scope') in (None,''):p['scope']=None
                if (p['scope'] is not None and (not isinstance(p['scope'],str) or not p['scope'].strip() or len(p['scope'])>128)) or p.get('result') not in ('PASSED','FAILED',None):raise Error('Chọn kết quả / phạm vi theo nguồn; không mặc định Đạt')
                for k in ('performed_on','issued_on','expires_on'):p[k]=calendar_day(p.get(k),k)
                for k in ('number','organization','source_ref'):
                    if p.get(k) is not None and (not isinstance(p[k],str) or len(p[k])>10000):raise Error('Trường nguồn không hợp lệ: '+k)
                if type(p.get('source_checked',False))!=bool:raise Error('Xác minh nguồn phải là boolean')
                if p['performed_on'] and p['expires_on'] and p['expires_on']<p['performed_on']:raise Error('Ngày hết hạn không được trước ngày kiểm định')
                if p['performed_on'] and p['performed_on']>self.day(c):raise Error('Ngày kiểm định thực tế không nằm trong tương lai')
                if p['issued_on'] and p['issued_on']>self.day(c):raise Error('Ngày cấp chứng nhận không nằm trong tương lai')
                if p['issued_on'] and p['expires_on'] and p['expires_on']<p['issued_on']:raise Error('Ngày hết hạn không được trước ngày cấp chứng nhận')
                if p['performed_on'] and p['issued_on'] and p['issued_on']<p['performed_on']:raise Error('Ngày cấp chứng nhận không được trước ngày kiểm định')
                original=payload.get('predecessor_id');reason=payload.get('reason')
                if original:
                    row=c.execute('SELECT device_id,scope FROM certification_records WHERE id=?',(original,)).fetchone()
                    if not row or row['device_id']!=did or row['scope'] not in (None,p['scope']):raise Error('Bản đính chính không cùng máy / phạm vi',409)
                    required(payload,'reason')
                p['business_kind']='KIEM_DINH';p['device_snapshot']={'device_id':did,'revision':d['revision'],'data':d['data']};rid=new_id('CERT')
                c.execute('INSERT INTO certification_records VALUES(?,?,?,?,?,?,?,?,?)',(rid,did,p['scope'],1,js(p),actor_id,now(),original,reason))
                result={'id':rid,'record_id':rid,'revision':1,'device_id':did,'confirmed':False}
            else:
                if not actor.get('authority_ref'):raise Error('Chưa có căn cứ thẩm quyền xác nhận KIỂM THỬ',403)
                row=c.execute('SELECT * FROM certification_records WHERE id=? AND device_id=?',(payload.get('record_id'),did)).fetchone()
                if not row:raise Error('Không tìm thấy hồ sơ đang xác nhận',404)
                if payload.get('record_revision')!=row['revision']:raise Error('Hồ sơ vừa thay đổi; tải lại trước xác nhận',409)
                p=json.loads(row['payload_json']);required(p,'source_ref')
                certificate_date=p.get('issued_on') or p.get('performed_on')
                if not certificate_date:raise Error('Cần ngày cấp chứng nhận hoặc ngày kiểm định theo nguồn')
                from .composition import current_scope
                if not current_scope(d['data'],p.get('composition_scope_snapshot')):raise Error('Cấu thành thay đổi; cần hồ sơ đối soát phiên bản mới',409)
                required(p,'scope')
                if p.get('source_checked') is not True or p.get('result') not in ('PASSED','FAILED'):raise Error('Cần kiểm tra nguồn kết quả trước xác nhận')
                if p['result']=='PASSED':
                    required(p,'expires_on','number','organization','document_id','version_id');self.file_ready(c,actor,p,did)
                head,version=self.current(c,did,row['scope'])
                expected=payload.get('current_id')
                if expected!=(head['id'] if head else None) or payload.get('current_revision')!=version:raise Error('Hồ sơ hiện hành vừa bị thay thế; tải lại',409)
                if head and (row['predecessor_id']!=head['id'] or not row['reason']):raise Error('Chọn đúng hồ sơ hiện hành và lý do thay thế',409)
                effective=timestamp(payload.get('effective_at'))
                effective=datetime.fromisoformat(effective).astimezone(timezone.utc).isoformat()
                if self.day(c,effective)<certificate_date:raise Error('Hiệu lực không trước ngày cấp chứng nhận / ngày kiểm định theo nguồn')
                if head and (effective<head['effective_at'] or certificate_date<(head['payload'].get('issued_on') or head['payload'].get('performed_on')) or (p.get('performed_on') and head['payload'].get('performed_on') and p['performed_on']<head['payload']['performed_on'])):raise Error('Nhập bù không thay thế căn cứ hiện hành mới hơn',409)
                if c.execute('SELECT 1 FROM certification_confirmations WHERE device_id=? AND scope=? AND predecessor_id IS ?',(did,row['scope'],expected)).fetchone():raise Error('Hồ sơ gốc đã có bản thay thế hoặc bản chờ hiệu lực; tải lại',409)
                fid=new_id('CERT-OK')
                c.execute('INSERT INTO certification_confirmations VALUES(?,?,?,?,?,?,?,?,?,?)',(fid,row['id'],did,row['scope'],expected,version,effective,actor_id,actor['authority_ref'],now()))
                result={'id':fid,'record_id':row['id'],'revision':1,'device_id':did,'confirmed':True,'effective_at':effective}
            from .auth import operational
            audit(c,actor_id,'CERTIFICATION_'+action.upper(),did,None,{**result,'scope':payload.get('fields',{}).get('scope'),'simulation':not operational(c),'policy_revision':policy.get('revision')})
            return result
        return self.r._write(actor_id,permission,'CERTIFICATION_'+action,payload,change,target)

    def file_scope(self,c,actor,p,did):
        for field in ('document_id','version_id'):
            if p.get(field) is not None:identifier(p[field],field)
        if p.get('document_id'):
            _,links=self.r._document_access(c,actor,p['document_id'])
            if did not in {r['device_id'] for r in links}:raise Error('Chứng nhận chưa liên kết đúng máy',409)
            if p.get('version_id') and not c.execute('SELECT 1 FROM document_versions WHERE id=? AND document_id=?',(p['version_id'],p['document_id'])).fetchone():raise Error('Sai phiên bản chứng nhận',409)
