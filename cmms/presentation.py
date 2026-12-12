"""Scoped, read-only labels. IDs, authority, source payloads and audit stay intact."""
from datetime import datetime
from zoneinfo import ZoneInfo


def display_time(value):
    """Vietnamese display only; never infer an offset for an unzoned source."""
    if not isinstance(value, str) or not value:
        return value
    try:
        if len(value) == 10:
            return datetime.strptime(value, '%Y-%m-%d').strftime('%d/%m/%Y')
        instant = datetime.fromisoformat(value)
        if instant.tzinfo is None:
            return value + ' (chưa rõ múi giờ)'
        return instant.astimezone(ZoneInfo('Asia/Ho_Chi_Minh')).strftime('%d/%m/%Y %H:%M:%S') + ' (UTC+07:00)'
    except ValueError:
        return value


def display_data(value, key=''):
    """A separate human export copy; technical JSON, DB and audit remain raw."""
    if isinstance(value, dict):
        return {k: display_data(v, k) for k, v in value.items()}
    if isinstance(value, list):
        return [display_data(v, key) for v in value]
    temporal = key in ('at', 'time', 'as_of', 'document_date', 'photo_captured_date', 'valid_from', 'valid_to', 'valid_until') or key.endswith(('_at', '_on'))
    return display_time(value) if temporal else value


def department_name(c, department_id):
    if not department_id:
        return None
    if not c.execute("SELECT 1 FROM sqlite_master WHERE name='catalog_records'").fetchone():
        return None
    row = c.execute("SELECT name FROM catalog_records WHERE id=? AND kind='department'", (department_id,)).fetchone()
    return row['name'] if row else None


def _name(value, identifier):
    return isinstance(value, str) and bool(value.strip()) and value != identifier


def _actor_name(value, identifier):
    return (_name(value, identifier) and value != 'Chưa có tên tài khoản' and
            value != 'Không còn thông tin tài khoản (' + identifier + ')')


def department_reference(c, data, historical=False, frozen=None):
    data = data or {}
    did = data.get('using_department_id')
    snapshots = [frozen, data.get('using_department_id_snapshot')]
    if historical:
        for snapshot in snapshots:
            if isinstance(snapshot, dict) and did and snapshot.get('id') == did and _name(snapshot.get('name'), did):
                return {'id': did, 'label': snapshot['name'], 'source': 'SNAPSHOT'}
    name = department_name(c, did)
    if _name(name, did):
        return {'id': did, 'label': name + (' (tên hiện tại)' if historical else ''), 'source': 'CURRENT'}
    if 'using_department_id' not in data:
        source = data.get('source_using_department')
        if _name(source, did):
            return {'id': None, 'label': source + ' (nguồn chưa liên kết)', 'source': 'SOURCE_TEXT'}
    return {'id': did, 'label': 'Chưa có tên đơn vị' if did else 'Chưa xác định đơn vị sử dụng', 'source': 'UNKNOWN'}


def actor_ids(payload):
    ids = [payload.get(k) for k in ('assigned_to', 'assignee_id', 'owner', 'reporter_id')]
    for key in ('participants', 'performed_by', 'entered_by'):
        ids.extend(payload.get(key) or [])
    for key in ('check', 'release'):
        ids.append((payload.get(key) or {}).get('actor_id'))
    ids.append((payload.get('actor_snapshot') or {}).get('id'))
    return {aid for aid in ids if isinstance(aid, str) and aid}


class RecordPresenter:
    """Call only after record/file ACLs; batch only referenced accounts, including inactive ones."""
    def __init__(self, c, payloads=(), ids=(), names=None):
        from .account_metadata import actor_labels
        self.c = c
        referenced = set(ids)
        for payload in payloads:
            referenced.update(actor_ids(payload))
        self.names = (actor_labels(c, referenced) if referenced else {}) if names is None else names

    def actor(self, aid, payload=None):
        payload = payload or {}
        if not aid:
            return {'id': None, 'label': 'Chưa xác định', 'source': 'UNKNOWN'}
        frozen = ((payload.get('presentation_snapshot') or {}).get('actors') or {}).get(aid)
        if isinstance(frozen, dict) and frozen.get('id') == aid and _actor_name(frozen.get('label'), aid):
            return {'id': aid, 'label': frozen['label'], 'source': 'SNAPSHOT'}
        snapshot = payload.get('actor_snapshot') or {}
        if snapshot.get('id') == aid and _actor_name(snapshot.get('name'), aid):
            return {'id': aid, 'label': snapshot['name'] + ' (tên tài khoản tại thời điểm ghi)', 'source': 'SNAPSHOT_ACCOUNT'}
        name = self.names.get(aid)
        if _actor_name(name, aid):
            return {'id': aid, 'label': name + ' (tên hiện tại)', 'source': 'CURRENT'}
        if name == 'Không còn thông tin tài khoản (' + aid + ')':
            return {'id': aid, 'label': name, 'source': 'UNKNOWN'}
        return {'id': aid, 'label': 'Chưa có tên tài khoản', 'source': 'UNKNOWN'}

    def work(self, form):
        p = form.get('payload') or form.get('after') or {}
        aid = form.get('actor_id') or (p.get('actor_snapshot') or {}).get('id')
        fields = {}
        for key in ('assigned_to', 'assignee_id', 'owner', 'reporter_id'):
            if p.get(key):
                fields[key] = self.actor(p[key], p)['label']
        for key in ('participants', 'performed_by', 'entered_by'):
            if p.get(key):
                fields[key] = ', '.join(self.actor(a, p)['label'] for a in p[key])
        for key in ('occurred_at', 'started_at', 'completed_at', 'next_at', 'inspection_started_at', 'inspection_ended_at'):
            if p.get(key):
                fields[key] = display_time(p[key])
        data = (p.get('device_snapshot') or {}).get('data') or {}
        frozen = (p.get('presentation_snapshot') or {}).get('department') or p.get('using_department_snapshot')
        return {'actor': self.actor(aid, p), 'fields': fields,
                'check_actor': self.actor((p.get('check') or {}).get('actor_id'), p),
                'release_actor': self.actor((p.get('release') or {}).get('actor_id'), p),
                'department': department_reference(self.c, data, True, frozen),
                'recorded_at': display_time(form.get('at'))}


def freeze_work_labels(c, payload, actor_id, sender_id=None):
    """Automatic metadata on a new event only; never update an earlier revision."""
    from .account_metadata import actor_labels
    ids = actor_ids(payload) | {actor_id}
    if sender_id:
        ids.add(sender_id)
    names = actor_labels(c, ids)
    actors = {aid: {'id': aid, 'label': name if _actor_name(name, aid) else 'Chưa có tên tài khoản'}
              for aid, name in names.items()}
    data = (payload.get('device_snapshot') or {}).get('data') or {}
    did = data.get('using_department_id')
    return {'actors': actors, 'sender_id': sender_id,
            'department': {'id': did, 'name': department_name(c, did)}}


def present_records(c, forms, events, handovers, history):
    payloads = [f.get('payload') or {} for f in forms] + [e.get('after') or {} for e in events]
    receipt_events = [e for e in history if e.get('action') == 'HANDOVER']
    ids = [h['receiver_id'] for h in handovers]
    ids += [(e.get('before') or {}).get('assigned_to') for e in receipt_events]
    presenter = RecordPresenter(c, payloads, [a for a in ids if isinstance(a, str)])
    for form in forms:
        form['presentation'] = presenter.work(form)
    for event in events:
        event['presentation'] = presenter.work(event)
    for h in handovers:
        form = next((f for f in forms if f['id'] == h['id'] and f['stage'] == 'handover'), None)
        p = form['payload'] if form else {}
        matches = [e for e in receipt_events if e.get('entity_id') == h['wo_id'] and
                   (e.get('after') or {}).get('handover_id') == h['id']]
        event = matches[0] if len(matches) == 1 else None
        if not p and event:
            p = event.get('after') or {}
        frozen = p.get('presentation_snapshot') or {}
        sender = (event.get('before') or {}).get('assigned_to') if event else None
        conflict = bool(sender and frozen.get('sender_id') and sender != frozen['sender_id'])
        sender = sender or frozen.get('sender_id')
        receiver = presenter.actor(h['receiver_id'], p)
        if form and form['actor_id'] != h['receiver_id']:
            receiver = {'id': h['receiver_id'], 'label': 'Người nhận cần đối soát', 'source': 'CONFLICT'}
        data = (p.get('device_snapshot') or {}).get('data') or {}
        sender_ref = presenter.actor(sender, p)
        if conflict:
            sender_ref = {'id': None, 'label': 'Phân công tại bàn giao cần đối soát', 'source': 'CONFLICT'}
        h['presentation'] = {'sender': sender_ref, 'receiver': receiver,
            'department': department_reference(c, data, True, frozen.get('department')),
            'recorded_at': display_time(h['recorded_at'])}


def present_maintenance(c, rows):
    presenter = RecordPresenter(c, [r['payload'] for r in rows], [r['actor_id'] for r in rows])
    for row in rows:
        row['presentation'] = presenter.work({'payload': {**row['payload'], 'device_snapshot': row['device_snapshot']},
                                               'actor_id': row['actor_id'], 'at': row['at']})
