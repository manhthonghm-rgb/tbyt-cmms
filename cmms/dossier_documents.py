"""Read-only dossier folders; logical documents and repair request IDs stay distinct."""
import json
from .service import Error

FOLDERS = (
    ('DEVICE_PHOTO', 'Ảnh thật thiết bị'), ('CO_CQ', 'CO, CQ'),
    ('REPAIR_PHOTO', 'Ảnh sửa chữa'), ('TECHNICAL', 'Hướng dẫn sử dụng & tài liệu kỹ thuật'),
    ('OTHER', 'Tài liệu khác'),
)


def repairs(c, device, unconfirmed=None):
    """A report is evidence of type; updates/drafts/attachments never create a visit."""
    result = []
    ordinal = 0
    has_department = bool(c.execute("SELECT 1 FROM sqlite_master WHERE name='department_events'").fetchone())
    scope = 'SELECT * FROM requests WHERE asset_id=?'
    params = [device['legacy_asset_id']]
    if has_department:
        scope += ' OR (asset_id IS NULL AND id IN (SELECT request_id FROM department_events WHERE device_id=?))'
        params.append(device['device_id'])
    sql = ("WITH scoped AS ("+scope+") SELECT r.*, first_report.report_seq FROM scoped r LEFT JOIN "
           "(SELECT entity_id, MIN(seq) report_seq FROM audit WHERE action='F01_BAO_HONG' "
           "AND entity_id IN (SELECT id FROM scoped) GROUP BY entity_id) first_report ON first_report.entity_id=r.id "
           "ORDER BY report_seq IS NULL,report_seq,r.id")
    rows = c.execute(sql, params).fetchall()
    events = {}
    if has_department:
        for event in c.execute("SELECT request_id,payload_json FROM department_events WHERE kind IN ('problem','unidentified','feedback') AND request_id IN ("+scope.replace('SELECT *', 'SELECT id')+") ORDER BY rowid", params):
            events.setdefault(event['request_id'], json.loads(event['payload_json']))
    resolved = {}
    def category_for(rid):
        trail = set()
        while rid not in resolved:
            if rid in trail:
                category = 'UNCONFIRMED';break
            trail.add(rid)
            payload = events.get(rid)
            if payload is None:
                category = None;break
            if payload.get('category') is not None:
                category = payload['category'];break
            parent = payload.get('related_request_id')
            if parent not in events:
                category = 'UNCONFIRMED';break
            rid = parent
        else:
            category = resolved[rid]
        for item in trail:resolved[item] = category
        return category
    for row in rows:
        category = category_for(row['id'])
        report = row['report_seq'] is not None
        if category == 'UNCONFIRMED' or not report:
            if unconfirmed is not None and category in (None, 'problem', 'UNCONFIRMED'):
                unconfirmed.append(row['id'])
            continue
        if category not in (None, 'problem'):
            continue
        ordinal += 1
        if row['status'] == 'VOIDED':
            continue
        result.append({'request_id': row['id'], 'number': ordinal,
                       'title': row['symptom'], 'status': row['status'], 'created_at': row['created_at']})
    return result


def validate_metadata(c, device, metadata, mime):
    folder = metadata.get('dossier_folder')
    if folder is not None and folder not in dict(FOLDERS):
        raise Error('Thư mục tài liệu không hợp lệ', 422)
    rid = metadata.get('repair_request_id')
    if rid and (folder != 'REPAIR_PHOTO' or rid not in {r['request_id'] for r in repairs(c, device)}):
        raise Error('Phiếu sửa chữa không thuộc thiết bị hoặc chưa đủ căn cứ đúng loại', 422)
    if folder in ('DEVICE_PHOTO', 'REPAIR_PHOTO') and not mime.startswith('image/'):
        raise Error('Thư mục ảnh cần tệp PNG/JPEG', 422)
    if metadata.get('repair_group_title') and not rid:
        raise Error('Tên công việc cần gắn phiếu sửa chữa đã xác minh', 422)


def project(c, device, documents, links):
    unconfirmed = []
    groups = repairs(c, device, unconfirmed)
    by_id = {g['request_id']: g for g in groups}
    refs = [l['reference'] for l in links]
    unlinked = {r.get('link_id') for r in refs if r.get('relation') == 'REPAIR_ATTACHMENT_UNLINK'}
    folders = [{'id': key, 'name': name, 'document_ids': []} for key, name in FOLDERS]
    folder_map = {f['id']: f for f in folders}
    for g in groups:
        g['document_ids'] = []
    unresolved = []
    has_form_files = bool(c.execute("SELECT 1 FROM sqlite_master WHERE name='repair_form_files'").fetchone())
    visible_ids = {doc['id'] for doc in documents}
    bindings = {}
    if has_form_files:
        for row in c.execute('SELECT ff.link_id,f.request_id FROM repair_form_files ff JOIN repair_forms f ON f.id=ff.form_id JOIN registry_links l ON l.id=ff.link_id WHERE l.device_id=?', (device['device_id'],)):
            if row['request_id'] in by_id:
                bindings.setdefault(row['link_id'], set()).add(row['request_id'])
    linked = {}
    for link in links:
        ref = link['reference']
        if ref.get('relation') != 'REPAIR_ATTACHMENT' or ref.get('document_id') not in visible_ids or link['id'] in unlinked:
            continue
        context = ref.get('context', {})
        members = linked.setdefault(ref['document_id'], set())
        members.update(bindings.get(link['id'], set()))
        if context.get('device_id') == device['device_id'] and context.get('request_id') in by_id:
            members.add(context['request_id'])
    for doc in documents:
        latest = next((v for v in doc['versions'] if v['revision'] == doc['revision']), None)
        metadata = doc.get('folder_selection') or next((v['metadata'] for v in doc['versions'] if v['metadata'].get('dossier_folder')), latest['metadata'] if latest else {})
        folder = metadata.get('dossier_folder', 'OTHER')
        if folder not in folder_map or (folder in ('DEVICE_PHOTO', 'REPAIR_PHOTO') and (not latest or not str(latest.get('mime') or '').startswith('image/'))):
            folder = 'OTHER'
        memberships = set(linked.get(doc['id'], set()))
        if metadata.get('repair_request_id') in by_id:
            memberships.add(metadata['repair_request_id'])
        if memberships and latest and str(latest.get('mime') or '').startswith('image/'):
            folder = 'REPAIR_PHOTO'
        folder_map[folder]['document_ids'].append(doc['id'])
        if folder == 'REPAIR_PHOTO':
            if len(memberships) == 1:
                group = by_id[next(iter(memberships))]
                group['document_ids'].append(doc['id'])
                if metadata.get('repair_group_title'):
                    group.setdefault('job_title', metadata['repair_group_title'])
            else:
                unresolved.append(doc['id'])
    folder_map['REPAIR_PHOTO']['groups'] = groups
    folder_map['REPAIR_PHOTO']['unresolved_document_ids'] = unresolved
    return {'folders': folders, 'repair_count': len(groups), 'unconfirmed_request_count': len(unconfirmed),
            'count_basis': 'Phiếu báo hỏng đã ghi nhận đúng loại sửa chữa; loại nghiệp vụ khác không tính. Không suy từ số sự kiện hoặc số ảnh. Phiếu thiếu căn cứ hoặc đã hủy hiệu lực không tính. Số thứ tự theo mốc báo hỏng gốc đã lưu; không đánh lại số các phiếu sau khi một phiếu bị hủy hiệu lực.'}
