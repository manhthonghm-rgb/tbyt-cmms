"""Shared policy documents use existing file storage, without device associations."""
import json
from .auth import has_global_permission, operational
from .service import Error


def allowed(c, actor_id, write=False):
    if not operational(c):return False
    file_permission='files_write' if write else 'files_read'
    roles=('policy_manage',) if write else ('policy_manage','policy_approve')
    return has_global_permission(c,actor_id,file_permission) and any(has_global_permission(c,actor_id,p) for p in roles)


def is_source(c, document_id):
    row=c.execute('SELECT value FROM registry_meta WHERE key=?',('policy_source:'+document_id,)).fetchone()
    return bool(row and row[0]=='POLICY_SOURCE_V1')


def require_access(c, actor_id, write=False):
    if not allowed(c,actor_id,write):raise Error('Nguồn chính sách chung cần quyền tệp và quyền chính sách toàn cục đang hiệu lực',403)


def validate_upload(c, actor_id, payload):
    require_access(c,actor_id,True)
    if payload.get('policy_source') is not True or 'devices' in payload or 'repair_context' in payload or payload.get('classification','DOCUMENT')!='DOCUMENT':
        raise Error('Nguồn chính sách chung không gắn thiết bị hoặc lần sửa chữa')
    if payload.get('document_id') and not is_source(c,payload['document_id']):raise Error('Không chuyển tài liệu thiết bị thành nguồn chính sách chung',409)


def listing(registry, c, actor_id):
    result={'source_read_allowed':allowed(c,actor_id),'source_upload_allowed':allowed(c,actor_id,True),'sources':[]}
    if not result['source_read_allowed']:return result
    current=registry.cmms.actor(c,actor_id,'files_read')
    result['scanner_available']=bool(registry.storage and registry.storage.scanner.available)
    result['content_validation_only']=bool(registry.storage and registry.storage.content_only)
    for row in c.execute("SELECT key FROM registry_meta WHERE key LIKE 'policy_source:%' AND value='POLICY_SOURCE_V1' ORDER BY key"):
        doc,_=registry._document_access(c,current,row[0].split(':',1)[1])
        versions=[]
        for v in c.execute('''SELECT v.id,v.revision,v.file_name,v.uploaded_at,v.metadata_json,
                a.source_sha,a.source_bytes,a.status,a.safety,a.reason,a.policy,a.elapsed_ms,a.details_json,a.scan_tag
                FROM document_versions v LEFT JOIN storage_attachments a ON a.version_id=v.id
                WHERE v.document_id=? ORDER BY v.revision DESC''',(doc['id'],)):
            item=dict(v);item['metadata']=json.loads(item.pop('metadata_json'))
            if registry.storage:item.update(registry.storage.attachment_status(v,c))
            item.pop('details_json',None);item.pop('scan_tag',None)
            versions.append(item)
        result['sources'].append({**doc,'versions':versions})
    return result
