"""Fresh, scoped authorization for device detail projections."""
from .db import connect
from .department import grants
from .service import Error


def recheck(registry, actor, device_id, observed_grants, references=()):
    """Call after closing the projection snapshot; inspect only returned references."""
    with connect(registry.db_path) as c:
        c.execute('BEGIN')
        current = registry.cmms.actor(c, actor['id'])
        if (grants(c, actor['id']) != observed_grants or
                any(current.get(key) != actor.get(key) for key in ('site', 'permissions', 'department_ids', 'roles'))):
            raise Error('Phạm vi quyền đã đổi; tải lại', 403)
        registry._device(c, current, device_id)
        check_references(c, registry, current, device_id, references)


def check_references(c, registry, actor, device_id, references, cache=None, *, decoded_snapshot=None):
    """Check document/device pairs within this fresh transaction, once per source."""
    cache = {} if cache is None else cache
    documents = cache.setdefault('documents', {})
    versions = cache.setdefault('versions', set())
    for ref in references:
        did, vid = ref['document_id'], ref.get('version_id')
        if did not in documents:
            _, links = registry._document_access(c, actor, did, decoded_snapshot=decoded_snapshot)
            documents[did] = {link['device_id'] for link in links}
        if device_id not in documents[did]:
            raise Error('Tài liệu không còn gắn với thiết bị; tải lại', 403)
        if vid and (did, vid) not in versions:
            if not c.execute('SELECT 1 FROM document_versions WHERE id=? AND document_id=?', (vid, did)).fetchone():
                raise Error('Phiên bản tài liệu đã đổi; tải lại', 409)
            versions.add((did, vid))


def certificate_references(state):
    """Return only certificate references actually present in the projection."""
    payloads = [(scope['current'].get('payload') or {}) for scope in (state or {}).get('scopes', []) if scope.get('current')]
    return [{'document_id': p['document_id'], 'version_id': p.get('version_id')}
            for p in payloads if p.get('document_id')]
