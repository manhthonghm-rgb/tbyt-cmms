"""Narrow, append-only invalidation of an untouched preliminary department report.

Eligibility is checked only on writes/cancellation, never by scanning the schema
for every row of the department list. A historical marker remains visible even
if a later dependency makes dossier cancellation ineligible.
"""
import json

from .service import Error, decode

POLICY = 'PRELIMINARY_REPORT_VOID_V1'
SPECIAL_POLICY = 'SPECIAL_CHECK_PRELIMINARY_ENTRY_ERROR_VOID_V1'


def requested_policy(payload):
    policy=payload.get('void_policy',POLICY)
    if not isinstance(policy,str) or policy not in (POLICY,SPECIAL_POLICY):
        raise Error('Chính sách hủy hiệu lực chưa hỗ trợ',400)
    return policy


def _origin_policy(payload,policy):
    if policy==POLICY:
        return payload.get('category')=='problem' and payload.get('safety') is False
    return (policy==SPECIAL_POLICY and payload.get('category')=='special_check'
            and payload.get('safety') is True and payload.get('required_policy_unconfirmed') is True)


def void_payload(before,assignment,reason,policy=POLICY,authorization_ref=None):
    if policy not in (POLICY,SPECIAL_POLICY):_fail()
    result={'policy':policy,'before_request':before,'before_assignment':assignment,'status':'VOIDED','revision':2,'reason':reason}
    if policy==SPECIAL_POLICY:
        if not isinstance(authorization_ref,str) or not authorization_ref.strip() or len(authorization_ref)>2000:_fail()
        result['entry_error']={'scope':'ENTIRE_REPORT','original_category':'special_check','original_safety':True,
            'safety_clearance':False,'use_permission_changed':False,'authorization_ref':authorization_ref}
    return result


def marker(c, request_id, as_of=None):
    try:return _marker(c,request_id,as_of)
    except (ValueError,KeyError,TypeError,AttributeError):_fail()


def _marker(c, request_id, as_of=None):
    rows = c.execute("SELECT * FROM department_events WHERE request_id=? AND kind='request_voided' AND (? IS NULL OR recorded_at<=?) ORDER BY rowid",
                     (request_id, as_of, as_of)).fetchall()
    if not rows:
        return None
    row=decode(rows[0]);p=row['payload'];before=p.get('before_request',{})
    policy=p.get('policy')
    if (len(rows)!=1 or policy not in (POLICY,SPECIAL_POLICY) or p.get('status')!='VOIDED' or p.get('revision')!=2
            or not isinstance(before,dict) or before.get('id')!=request_id or before.get('status')!='CHO_XAC_DINH'
            or before.get('revision')!=1 or not isinstance(row['reason'],str) or not row['reason'].strip()
            or p.get('reason')!=row['reason']):
        _fail()
    origin=c.execute('SELECT * FROM department_events WHERE id=?',(row['predecessor_id'],)).fetchone()
    if (not origin or origin['kind']!='problem' or origin['request_id']!=request_id
            or not _origin_policy(json.loads(origin['payload_json']),policy)
            or origin['device_id']!=row['device_id'] or origin['department_id']!=row['department_id']):
        _fail()
    if policy==SPECIAL_POLICY:
        expected=void_payload(before,p.get('before_assignment'),row['reason'],policy,p.get('entry_error',{}).get('authorization_ref'))
        if p!=expected or p['entry_error']['original_safety'] is not True or p['entry_error']['safety_clearance'] is not False or p['entry_error']['use_permission_changed'] is not False:_fail()
    evidence=[decode(r) for r in c.execute("SELECT * FROM audit WHERE entity_id=? AND action='DEPARTMENT_REQUEST_VOIDED'",(row['device_id'],))
              if json.loads(r['after_json']).get('event_id')==row['id']]
    if len(evidence)!=1 or not _event_matches(evidence[0],row):
        _fail()
    result={k: row[k] for k in ('id', 'actor_id', 'reason', 'recorded_at', 'predecessor_id')}
    if policy==SPECIAL_POLICY:result.update(policy=policy,entry_error=p['entry_error'])
    return result


def _fail():
    raise Error('Phiếu không còn là báo sơ bộ nguyên trạng; giữ hồ sơ để đối soát', 409)


def validate(c, device_id, request_id, *, voided=False, policy=POLICY):
    try:return _validate(c,device_id,request_id,voided=voided,policy=policy)
    except (ValueError,KeyError,TypeError,AttributeError):_fail()


def _validate(c, device_id, request_id, *, voided=False, policy=POLICY):
    """Prove the exact origin (+ void pair), audit and absence of other work.

    An automatic initial routing row is inert only when it still exactly matches
    its sole route audit, has revision 1 and has never been received or changed.
    Unknown request/FK/entity relations fail closed.
    """
    req = decode(c.execute('SELECT * FROM requests WHERE id=?', (request_id,)).fetchone())
    if not req or set(req)!={'id','asset_id','status','reporter_id','unit_label','symptom','impact','occurred_at','created_at','triage','initial_check_id','revision'}:
        _fail()
    events = [decode(r) for r in c.execute('SELECT * FROM department_events WHERE request_id=? ORDER BY rowid', (request_id,))]
    if len(events) != (2 if voided else 1):
        _fail()
    origin = events[0]
    if (origin['kind'] != 'problem' or origin['device_id'] != device_id or origin['predecessor_id'] is not None
            or origin['reason'] is not None or origin['actor_id'] != req['reporter_id']
            or origin['department_id'] != req['unit_label'] or origin['payload'].get('description') != req['symptom']
            or not _origin_policy(origin['payload'],policy)
            or origin['occurred_at'] != req['occurred_at']):
        _fail()
    before = dict(req)
    before['status'] = 'CHO_XAC_DINH'
    before['revision'] = 1
    if (req['status'] != ('VOIDED' if voided else 'CHO_XAC_DINH') or req['revision'] != (2 if voided else 1)
            or req['asset_id'] is not None or req['initial_check_id'] is not None or req['triage'] is not None
            or req['impact']!='Chưa xác nhận'):
        _fail()
    audits = [decode(r) for r in c.execute('SELECT * FROM audit WHERE entity_id=? ORDER BY seq', (request_id,))]
    task = None
    tables = [r[0] for r in c.execute("SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'")]
    if 'assignment_tasks' in tables:
        row = c.execute('SELECT * FROM assignment_tasks WHERE request_id=?', (request_id,)).fetchone()
        task = dict(row) if row else None
    route = [a for a in audits if a['action'] == 'ASSIGNMENT_ROUTE']
    if task:
        if (task['revision'] != 1 or task['acknowledged_at'] is not None or task['acknowledged_by'] is not None
                or task['support_json'] != '[]' or task['lead_id'] != task['primary_id']
                or task['department_id'] != origin['department_id'] or len(route) != 1
                or route[0]['before'] is not None or route[0]['after'] != task):
            _fail()
    elif route:
        _fail()
    if any(a['action'] != 'ASSIGNMENT_ROUTE' for a in audits):
        _fail()
    for table in tables:
        if table in ('requests', 'department_events', 'assignment_tasks', 'audit', 'mutation_receipts'):
            continue
        quoted = '"' + table.replace('"', '""') + '"'
        columns = {r['name'] for r in c.execute('PRAGMA table_info(' + quoted + ')')}
        refs = columns & {'request_id', 'entity_id'}
        foreign_keys=list(c.execute('PRAGMA foreign_key_list(' + quoted + ')'))
        refs.update(r['from'] for r in foreign_keys if r['table'] == 'requests')
        for col in refs:
            name = '"' + col.replace('"', '""') + '"'
            if c.execute('SELECT 1 FROM ' + quoted + ' WHERE ' + name + '=? LIMIT 1', (request_id,)).fetchone():
                _fail()
        event_refs=(columns & {'event_id','predecessor_id'}) | {r['from'] for r in foreign_keys if r['table']=='department_events'}
        for col in event_refs:
            name='"'+col.replace('"','""')+'"'
            if c.execute('SELECT 1 FROM '+quoted+' WHERE '+name+' IN ('+','.join('?' for _ in events)+') LIMIT 1',[e['id'] for e in events]).fetchone():
                _fail()
    # registry_links has JSON references rather than a request_id column.
    references=[request_id,*[e['id'] for e in events]]
    if c.execute('SELECT 1 FROM registry_links l, json_tree(l.reference_json) j WHERE j.atom IN ('+','.join('?' for _ in references)+') LIMIT 1', references).fetchone():
        _fail()
    ids = [e['id'] for e in events]
    children = c.execute('SELECT id FROM department_events WHERE predecessor_id IN (' + ','.join('?' for _ in ids) + ')', ids).fetchall()
    if {r[0] for r in children} != ({events[1]['id']} if voided else set()):
        _fail()
    origin_audit = [decode(r) for r in c.execute("SELECT * FROM audit WHERE entity_id=? AND action='DEPARTMENT_PROBLEM'", (device_id,))
                    if json.loads(r['after_json']).get('event_id') == origin['id']]
    if len(origin_audit) != 1 or not _event_matches(origin_audit[0], origin):
        _fail()
    if voided:
        event = events[1]
        p = event['payload']
        if (event['kind'] != 'request_voided' or event['device_id'] != device_id
                or event['department_id'] != origin['department_id'] or event['predecessor_id'] != origin['id']
                or event['occurred_at'] is not None or not isinstance(event['reason'], str) or not event['reason'].strip()
                or p != void_payload(before,task,event['reason'],policy,p.get('entry_error',{}).get('authorization_ref'))):
            _fail()
        if policy==SPECIAL_POLICY and (p['entry_error']['original_safety'] is not True or p['entry_error']['safety_clearance'] is not False or p['entry_error']['use_permission_changed'] is not False):_fail()
        evidence = [decode(r) for r in c.execute("SELECT * FROM audit WHERE entity_id=? AND action='DEPARTMENT_REQUEST_VOIDED'", (device_id,))
                    if json.loads(r['after_json']).get('event_id') == event['id']]
        if len(evidence) != 1 or not _event_matches(evidence[0], event):
            _fail()
    return req, origin, task


def _event_matches(a, e):
    return (a['actor_id'] == e['actor_id'] and a['before'] is None
            and a['after'] == {'event_id': e['id'], 'device_id': e['device_id'], 'request_id': e['request_id'],
                              'department_id': e['department_id'], 'occurred_at': e['occurred_at'],
                              'recorded_at': e['recorded_at'], 'predecessor_id': e['predecessor_id'], **e['payload']})


def cancellation_events(c, device_id):
    rows = c.execute('SELECT * FROM department_events WHERE device_id=?', (device_id,)).fetchall()
    if not rows:
        return True
    if any(r['request_id'] is None for r in rows):
        return False
    try:
        from .db import verify_audit
        verify_audit(c)
        for rid in {r['request_id'] for r in rows}:
            void=c.execute("SELECT payload_json FROM department_events WHERE request_id=? AND kind='request_voided'",(rid,)).fetchone()
            policy=json.loads(void[0]).get('policy') if void else None
            validate(c, device_id, rid, voided=True,policy=policy)
    except (Error, ValueError, KeyError, TypeError, AttributeError):
        return False
    return True
