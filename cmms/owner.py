"""Explicit owner capability enrollment; never professional/source verification.

Only the trusted administrative console invokes enrollment. No HTTP action,
default account, identity, clinical policy or scanner result is created here.
The existing operational schema is retained; the binding is checked against an
append-only audit proof whenever an owner grant is used.
"""
import hashlib
import json
import sqlite3
from datetime import datetime, timezone
from pathlib import Path

from .db import Connection, audit, js, now, verify_audit
from .service import Error, identifier, new_id, required, timestamp

OWNER_BINDING_KEY='owner_admin_binding'
OWNER_PERMISSION_VERSION='OWNER_CAPABILITIES_V1'
OWNER_PERMISSIONS=frozenset({
    'accept','asset_confirm','asset_edit','assign','audit','auth_manage','backup',
    'catalog_edit','cert_confirm','cert_manage','cert_write','check','correct',
    'department_export','department_receive','department_resolve','department_update',
    'export','files_read','files_write','finance_read','finish','handover','import',
    'pm_complete','pm_readings','pm_release','pm_start','pm_write','policy_approve',
    'policy_manage','read','registry_export','registry_import','release','reopen',
    'repair_files_write','report','resume','start','supplement','triage','wait',
})
_ACTIONS={'OWNER_ADMIN_ENROLL','OWNER_ADMIN_ATTESTATION_RESTORED'}
_PAYLOAD_KEYS={'username','actor_id','expected_revision','request_key',
               'authorization_ref','authorized_at','declaration','valid_to'}


def _connection(path, readonly=False):
    path=Path(path)
    if path.is_symlink() or not path.is_file():raise Error('Existing operational database required',409)
    c=sqlite3.connect(path.resolve().as_uri()+('?mode=ro' if readonly else '?mode=rw'),
                      uri=True,timeout=15,factory=Connection)
    c.row_factory=sqlite3.Row
    c.execute('PRAGMA foreign_keys=ON')
    if readonly:c.execute('PRAGMA query_only=ON')
    return c


def _payload(value):
    if not isinstance(value,dict) or set(value)-_PAYLOAD_KEYS:
        raise Error('Unexpected owner enrollment fields; provenance is server-owned')
    p=dict(value)
    if p.get('username')!='admin':raise Error('Owner enrollment is restricted to the existing admin account',403)
    identifier(p.get('actor_id'),'actor_id');identifier(p.get('request_key'),'request_key')
    if type(p.get('expected_revision')) is not int or p['expected_revision']<1:
        raise Error('Exact current account revision required')
    required(p,'authorization_ref','authorized_at','declaration')
    p['authorized_at']=timestamp(p['authorized_at'])
    if datetime.fromisoformat(p['authorized_at'])>datetime.now(timezone.utc):
        raise Error('Authorization time cannot be in the future')
    p['valid_to']=timestamp(p['valid_to']) if p.get('valid_to') else None
    return p


def _binding(c):
    row=c.execute('SELECT value FROM registry_meta WHERE key=?',(OWNER_BINDING_KEY,)).fetchone()
    if not row:return None
    try:
        record=json.loads(row[0])
        if not isinstance(record,dict):raise ValueError()
        return record
    except (ValueError,TypeError):raise Error('Owner binding is invalid; no owner authority accepted',403)


def _canonical(record):
    return {k:v for k,v in record.items() if k not in ('audit_seq','audit_event_hash')}


def _valid_record(c,record,check_subject=True):
    """Validate immutable enrollment provenance, independently of current activity."""
    try:
        if (record['record_version']!=1 or record['permission_version']!=OWNER_PERMISSION_VERSION
                or record['username']!='admin' or record['source_kind']!='USER_ATTESTED'
                or record['capabilities']!=sorted(OWNER_PERMISSIONS)
                or record['external_credential_verified'] is not False
                or record['clinical_policy_approved'] is not False
                or record['revision']!=1 or record['revoked'] is not False
                or record['recorded_by']!='TRUSTED_ADMIN_CONSOLE'):
            return False
        tenant=c.execute("SELECT value FROM storage_meta WHERE key='tenant'").fetchone()
        if not tenant or record['scope']!={'tenant':tenant[0],'department_id':'*','site':None,
                                          'includes_future_departments_sites':True}:return False
        user=c.execute('SELECT actor_id FROM auth_users WHERE username=?',('admin',)).fetchone()
        if check_subject and (not user or user[0]!=record['actor_id']):return False
        p=_payload(record['authorization'])
        if p['actor_id']!=record['actor_id'] or p['valid_to']!=record['valid_to']:return False
        if hashlib.sha256(js(p).encode()).hexdigest()!=record['request_digest']:return False
        if p['request_key']!=record['request_key']:return False
        if not record['authority_ref'].startswith('OWNER-ATTEST-'):return False
        if timestamp(record['recorded_at'])!=record['valid_from']:return False
        if type(record['audit_seq']) is not int:return False
        proof=c.execute('SELECT * FROM audit WHERE seq=?',(record['audit_seq'],)).fetchone()
        if (not proof or proof['action'] not in _ACTIONS or proof['entity_id']!=record['grant_id']
                or proof['event_hash']!=record['audit_event_hash']):return False
        if proof['actor_id']!=('SYSTEM_TRUSTED_CONSOLE' if proof['action']=='OWNER_ADMIN_ENROLL' else 'SYSTEM_OFFLINE_RESTORE'):return False
        expected=hashlib.sha256(js([proof['at'],proof['actor_id'],proof['action'],proof['entity_id'],
                                   proof['before_json'],proof['after_json'],proof['previous_hash']]).encode()).hexdigest()
        if expected!=proof['event_hash']:return False
        event=json.loads(proof['after_json'])
        return js(event.get('attestation'))==js(_canonical(record))
    except (KeyError,TypeError,ValueError,AttributeError,Error):return False


def owner_grant_valid(c,grant):
    """An owner role string or client flag alone never grants capabilities."""
    try:
        record=_binding(c)
        user=c.execute('SELECT u.active,u.valid_until,a.active actor_active FROM auth_users u JOIN actors a ON a.id=u.actor_id WHERE u.actor_id=?',(grant['actor_id'],)).fetchone()
        if (not user or not user['active'] or not user['actor_active']
                or (user['valid_until'] and datetime.fromisoformat(user['valid_until'])<=datetime.now(timezone.utc))):return False
        return bool(record and _valid_record(c,record)
            and grant['role']=='owner_admin' and grant['id']==record['grant_id']
            and grant['actor_id']==record['actor_id'] and grant['department_id']=='*'
            and grant['site'] is None and grant['authority_ref']==record['authority_ref']
            and grant['valid_from']==record['valid_from'] and grant['valid_to']==record['valid_to']
            and json.loads(grant['permissions_json'])==sorted(OWNER_PERMISSIONS))
    except (KeyError,TypeError,ValueError,Error):return False


def current_owner(c,actor_id):
    from .auth import actor,active_grants
    try:
        actor(c,actor_id,'auth_manage')
        return any(g['role']=='owner_admin' for g in active_grants(c,actor_id))
    except Error:return False


def protect_owner_account(c,operator,target):
    """Other technical admins cannot take over the enrolled owner account."""
    marker=c.execute('SELECT 1 FROM registry_meta WHERE key=?',(OWNER_BINDING_KEY,)).fetchone()
    if not marker:return
    # Even a corrupt binding must not silently remove account protection.
    row=c.execute("SELECT actor_id FROM auth_users WHERE username='admin'").fetchone()
    if row and target==row[0] and operator!=row[0]:
        raise Error('The enrolled owner account can only be managed by that account or a separately authorized trusted recovery',403)


def _plan(c,p):
    from .auth import guard,actor,active_grants
    guard(c)
    user=c.execute('SELECT u.*,a.active actor_active,a.name FROM auth_users u JOIN actors a ON a.id=u.actor_id WHERE u.username=?',('admin',)).fetchone()
    if not user or user['actor_id']!=p['actor_id']:raise Error('The exact existing admin actor must match',409)
    if user['revision']!=p['expected_revision']:raise Error('Account revision changed; review the target again',409)
    actor(c,p['actor_id'],'auth_manage')
    record=_binding(c);digest=hashlib.sha256(js(p).encode()).hexdigest()
    if record:
        if not _valid_record(c,record):raise Error('Existing owner provenance is invalid',403)
        if record['request_key']!=p['request_key'] or record['request_digest']!=digest:
            raise Error('Owner enrollment is already recorded; no implicit renewal or replacement',409)
        return {'actor_id':p['actor_id'],'username':'admin','display_name':user['name'],
                'existing':True,'binding':record,'effective':current_owner(c,p['actor_id'])}
    if not any(g['role']=='admin' and g['department_id']=='*' and g['site'] is None
               and 'auth_manage' in g['permissions'] for g in active_grants(c,p['actor_id'])):
        raise Error('An existing active global technical-admin grant is required',403)
    if p['valid_to'] and datetime.fromisoformat(p['valid_to'])<=datetime.now(timezone.utc):
        raise Error('New owner grant expiry must be in the future')
    tenant=c.execute("SELECT value FROM storage_meta WHERE key='tenant'").fetchone()
    if not tenant or not tenant[0]:raise Error('Current tenant metadata required',409)
    return {'actor_id':p['actor_id'],'username':'admin','display_name':user['name'],'existing':False,
            'capabilities':sorted(OWNER_PERMISSIONS),'permission_version':OWNER_PERMISSION_VERSION,
            'scope':{'tenant':tenant[0],'department_id':'*','site':None,'includes_future_departments_sites':True},
            'source_kind':'USER_ATTESTED','authorization':p,'external_credential_verified':False,
            'clinical_policy_approved':False,'effective':False}


def enrollment_plan(db_path,payload):
    p=_payload(payload)
    with _connection(db_path,readonly=True) as c:
        return {**_plan(c,p),'target_database':str(Path(db_path).resolve())}


def enroll_owner(db_path,payload):
    """Trusted-console internal operation; never exposed as an HTTP action."""
    p=_payload(payload)
    with _connection(db_path) as c:
        c.execute('BEGIN IMMEDIATE');plan=_plan(c,p)
        if plan['existing']:
            r=plan['binding']
            return {'actor_id':r['actor_id'],'grant_id':r['grant_id'],'source_kind':'USER_ATTESTED',
                    'created':False,'effective':plan['effective'],'authority_ref':r['authority_ref']}
        verify_audit(c)
        recorded=now();gid=new_id('OWNER-GRANT')
        record={'record_version':1,'permission_version':OWNER_PERMISSION_VERSION,'grant_id':gid,
                'actor_id':p['actor_id'],'username':'admin','capabilities':sorted(OWNER_PERMISSIONS),
                'scope':plan['scope'],'source_kind':'USER_ATTESTED','authorization':p,
                'authority_ref':new_id('OWNER-ATTEST'),'recorded_by':'TRUSTED_ADMIN_CONSOLE',
                'recorded_at':recorded,'valid_from':recorded,'valid_to':p['valid_to'],
                'revision':1,'revoked':False,'external_credential_verified':False,
                'clinical_policy_approved':False,'request_key':p['request_key'],
                'request_digest':hashlib.sha256(js(p).encode()).hexdigest()}
        c.execute('INSERT INTO department_grants VALUES(?,?,?,?,?,?,0)',
                  (gid,p['actor_id'],'*',js(sorted(OWNER_PERMISSIONS)),recorded,p['valid_to']))
        c.execute('INSERT INTO auth_grant_details VALUES(?,?,?,?)',(gid,'owner_admin',None,record['authority_ref']))
        audit(c,'SYSTEM_TRUSTED_CONSOLE','OWNER_ADMIN_ENROLL',gid,None,{'attestation':record})
        proof=c.execute('SELECT seq,event_hash FROM audit ORDER BY seq DESC LIMIT 1').fetchone()
        record.update(audit_seq=proof['seq'],audit_event_hash=proof['event_hash'])
        c.execute('INSERT INTO registry_meta VALUES(?,?)',(OWNER_BINDING_KEY,js(record)))
        # Re-authentication is required after privilege enrollment.
        c.execute('DELETE FROM auth_sessions WHERE actor_id=?',(p['actor_id'],))
        return {'actor_id':p['actor_id'],'grant_id':gid,'source_kind':'USER_ATTESTED',
                'created':True,'effective':current_owner(c,p['actor_id']),'authority_ref':record['authority_ref']}


def binding_summary(c):
    try:r=_binding(c)
    except Error:return {'source_kind':'USER_ATTESTED','valid':False,'effective':False}
    if not r:return None
    g=c.execute('SELECT revoked,valid_from,valid_to FROM department_grants WHERE id=?',(r.get('grant_id'),)).fetchone()
    return {'actor_id':r.get('actor_id'),'grant_id':r.get('grant_id'),'source_kind':'USER_ATTESTED',
            'valid':_valid_record(c,r),'effective':current_owner(c,r.get('actor_id','')),
            'permission_version':r.get('permission_version'),'scope':r.get('scope'),
            'authority_ref':r.get('authority_ref'),'authorization_ref':r.get('authorization',{}).get('authorization_ref'),
            'recorded_at':r.get('recorded_at'),'recorded_by':r.get('recorded_by'),
            'current_revoked':bool(g['revoked']) if g else True,'valid_to':g['valid_to'] if g else None,
            'external_credential_verified':False,'clinical_policy_approved':False}


def restore_owner_binding(dest,current):
    """Current absence/revocation wins; preserve provenance with a new audit link."""
    record=_binding(current)
    dest.execute('DELETE FROM registry_meta WHERE key=?',(OWNER_BINDING_KEY,))
    if record is None:return
    if not _valid_record(current,record,check_subject=False):raise ValueError('Current owner attestation is invalid; restore refused')
    subject=current.execute("SELECT actor_id FROM auth_users WHERE username='admin'").fetchone()
    if not subject or subject[0]!=record.get('actor_id'):return
    value=_canonical(record)
    audit(dest,'SYSTEM_OFFLINE_RESTORE','OWNER_ADMIN_ATTESTATION_RESTORED',record['grant_id'],None,
          {'attestation':value,'source_audit_event_hash':record['audit_event_hash'],
           'source_audit_seq':record['audit_seq'],'current_authorization_preserved':True})
    proof=dest.execute('SELECT seq,event_hash FROM audit ORDER BY seq DESC LIMIT 1').fetchone()
    value.update(audit_seq=proof['seq'],audit_event_hash=proof['event_hash'])
    dest.execute('INSERT INTO registry_meta VALUES(?,?)',(OWNER_BINDING_KEY,js(value)))
