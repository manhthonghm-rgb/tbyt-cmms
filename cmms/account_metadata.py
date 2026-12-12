"""Read-only account presentation; never treats catalog suggestions as authority."""
import json
from datetime import datetime, timezone

from .auth import active_grants, actor
from .service import Error

ROLE_METADATA = [
    {'id': 'viewer', 'label': 'Tra cứu', 'description': 'Đọc hồ sơ trong phạm vi được cấp; không mặc nhiên đọc mọi tệp hoặc xuất báo cáo.'},
    {'id': 'reporter', 'label': 'Đầu mối tại khoa', 'description': 'Báo hỏng, bàn giao, cập nhật và tiếp nhận tại khoa theo phạm vi.'},
    {'id': 'dispatcher', 'label': 'Điều phối', 'description': 'Tiếp nhận, phân loại, phân công và theo dõi xử lý.'},
    {'id': 'technician', 'label': 'Kỹ thuật viên', 'description': 'Thực hiện sửa chữa, bảo trì theo phân công và phạm vi.'},
    {'id': 'inspector', 'label': 'Người kiểm tra độc lập', 'description': 'Kiểm tra sau sửa chữa; quản lý và xác nhận hồ sơ kiểm định theo quyền.'},
    {'id': 'releaser', 'label': 'Người quyết định sử dụng lại', 'description': 'Quyết định sử dụng lại trong khoa/cơ sở được ủy quyền; không tự có quyền phê duyệt chính sách toàn viện.'},
    {'id': 'policy_approver', 'label': 'Người phê duyệt chính sách', 'description': 'Thẩm quyền phê duyệt chính sách toàn viện, phải có căn cứ riêng.'},
    {'id': 'admin', 'label': 'Quản trị kỹ thuật', 'description': 'Quản trị tài khoản, danh mục, dữ liệu và sao lưu; không tự có thẩm quyền chuyên môn.'},
    {'id': 'lifecycle_recorder', 'label': 'Người ghi nhận phân loại', 'description': 'Ghi nhận phân loại có nguồn trong khoa/cơ sở được cấp; không kết luận không sửa được.'},
    {'id': 'lifecycle_inspector', 'label': 'Người xác nhận kết luận kỹ thuật', 'description': 'Xác nhận hoặc đánh giá lại kết luận không sửa được; độc lập với người tham gia sửa.'},
    {'id': 'liquidation_manager', 'label': 'Người xử lý Kho chờ thanh lý', 'description': 'Chờ thanh lý, rút đề nghị và hoàn tất hồ sơ theo căn cứ ủy quyền; không cấp quyền sử dụng.'},
]
for _role in ROLE_METADATA:
    _role.update(global_scope=_role['id'] in ('admin', 'policy_approver'), requires_source=_role['id'] not in ('admin', 'viewer'))


def actor_labels(c, actor_ids):
    """Resolve only actors referenced by records the caller has already authorized."""
    ids = sorted({aid for aid in actor_ids if isinstance(aid, str) and aid})
    labels = {aid: 'Không còn thông tin tài khoản (' + aid + ')' for aid in ids}
    if not ids:
        return labels
    tables = {r[0] for r in c.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    from .auth import reconciliation_issues
    issues = reconciliation_issues(c, 'identities')
    identity = 'actor_identities' in tables
    accounts = 'auth_users' in tables
    columns = 'a.id,a.name,' + ('u.username' if accounts else 'NULL username')
    columns += ',p.name person_name' if identity else ',NULL person_name'
    joins = ' LEFT JOIN auth_users u ON u.actor_id=a.id' if accounts else ''
    if identity:
        joins += " LEFT JOIN actor_identities i ON i.actor_id=a.id AND i.verified=1 LEFT JOIN catalog_records p ON p.id=i.person_id AND p.kind='person'"
    # Batch by actors, never query once per history row or expose a whole directory.
    for offset in range(0, len(ids), 500):
        batch = ids[offset:offset + 500]
        for row in c.execute('SELECT ' + columns + ' FROM actors a' + joins +
                             ' WHERE a.id IN (' + ','.join('?' for _ in batch) + ')', batch):
            if row['person_name'] and row['id'] not in issues:
                labels[row['id']] = row['person_name']
            else:
                name = (row['name'] or '').strip()
                username = row['username']
                labels[row['id']] = (name if name and name != row['id'] else username or row['id'])
                if username:
                    labels[row['id']] += ' (tài khoản ' + username + '; chưa xác minh liên kết nhân sự)'
    return labels


def account_presentation(c, user):
    """Status is evaluated from live account and effective grants, not active alone."""
    from .account_activation import is_pending
    pending = is_pending(c, user['id'])
    expired = bool(user['valid_until'] and datetime.fromisoformat(user['valid_until']) <= datetime.now(timezone.utc))
    count = len(active_grants(c, user['id']))
    actor_row = c.execute('SELECT active FROM actors WHERE id=?', (user['id'],)).fetchone()
    inactive = not user['active'] or not actor_row or not actor_row['active']
    status = 'inactive' if inactive else 'expired' if expired else 'pending_activation' if pending else 'no_effective_grants' if not count else 'effective'
    provision = None
    if c.execute("SELECT 1 FROM sqlite_master WHERE name='auth_account_provisioning'").fetchone():
        provision = c.execute('SELECT state,person_id,department_id FROM auth_account_provisioning WHERE actor_id=?', (user['id'],)).fetchone()
    identity = c.execute('SELECT person_id,verified FROM actor_identities WHERE actor_id=?',(user['id'],)).fetchone()
    return {**user, 'account_status': status, 'effective_grant_count': count,
            'identity_verified': bool(identity and identity['verified'] and not user.get('identity_reconciliation')),
            'linked_person_id': identity['person_id'] if identity else None,
            'activation': {'status': provision['state'] if provision else None, 'pending': pending},
            'person_proposal': {'person_id': provision['person_id'], 'department_id': provision['department_id'], 'identity_verified': False} if provision else None}


def selection_metadata(c, operator, db_path, storage):
    """Only list document sources visible through the established all-device ACL."""
    from .registry import Registry
    current = actor(c, operator, 'auth_manage')
    registry = Registry(db_path, storage) if storage is not None else None
    catalogs = [dict(r) for r in c.execute('SELECT id,kind,code,name,department_id,revision,selectable FROM catalog_records ORDER BY name,id')]
    documents = []
    for row in (c.execute('SELECT id FROM asset_documents ORDER BY title,id') if registry is not None else []):
        try:
            doc, links = registry._document_access(c, current, row['id'])
        except Error:
            continue
        versions = []
        for v in c.execute('''SELECT v.id,v.revision,v.file_name,a.safety,a.status,a.details_json,a.scan_tag,a.source_sha,a.source_bytes
                FROM document_versions v LEFT JOIN storage_attachments a ON a.version_id=v.id
                WHERE v.document_id=? ORDER BY v.revision DESC''', (doc['id'],)):
            ready = bool(storage and storage.evidence_ready(v,c))
            versions.append({'id': v['id'], 'label': 'Phiên bản '+str(v['revision'])+' · '+v['file_name'],
                             'eligible': ready, 'reason': None if ready else 'Chưa có kết quả quét an toàn hợp lệ; không dùng làm căn cứ.'})
        documents.append({'id': doc['id'], 'title': doc['title'], 'versions': versions})
    # Scope source remains the current catalog; a site label never confers access.
    sites = sorted({str(json.loads(r[0]).get('site')) for r in c.execute('SELECT data_json FROM registry_devices') if json.loads(r[0]).get('site')})
    return {'people': [r for r in catalogs if r['kind'] == 'person'],
            'departments': [r for r in catalogs if r['kind'] == 'department'],
            'sites': [{'value': s, 'label': s} for s in sites], 'documents': documents}
