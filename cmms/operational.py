"""Explicit sourced policy proposals, separate from professional approval."""
import json
from zoneinfo import ZoneInfo,ZoneInfoNotFoundError
from .auth import operational,actor,active_grants,reconciliation_issues,clear_reconciliation,workflow_settings
from .db import connect,audit,js,now
from .service import Error,required,new_id

KEYS={'department_policy','repair_policy','certification_policy','maintenance_policy','lifecycle_policy'}

def policy_ready(c,key):
    if not operational(c):return True
    if reconciliation_issues(c,'policies').get(key):return False
    row=c.execute('SELECT value FROM registry_meta WHERE key=?',(key,)).fetchone()
    if not row:return False
    value=json.loads(row[0])
    return bool(value.get('approved') and value.get('mode')=='OPERATIONAL' and value.get('source_ref'))

def workflow_ready(c,key):
    if not operational(c):return True
    try:workflow_settings(c,key)
    except Error:return False
    return True

def policies(registry,actor_id):
    with connect(registry.db_path) as c:
        actor(c,actor_id)
        from .policy_sources import listing
        return {'policies':{k:json.loads(r[0]) if (r:=c.execute('SELECT value FROM registry_meta WHERE key=?',(k,)).fetchone()) else None for k in KEYS},'drafts':{k:json.loads(r[0]) if (r:=c.execute('SELECT value FROM registry_meta WHERE key=?',('draft:'+k,)).fetchone()) else None for k in KEYS},'basic_workflows':{k:workflow_ready(c,k) and not c.execute('SELECT 1 FROM registry_meta WHERE key=?',(k,)).fetchone() for k in KEYS},'approval_is_separate':True,'restore_reconciliation':reconciliation_issues(c,'policies'),**listing(registry,c,actor_id)}

def validate(key,value):
    if key not in KEYS or not isinstance(value,dict):raise Error('Unknown policy')
    value=dict(value);required(value,'source_ref')
    if key=='department_policy':
        required(value,'timezone')
        try:ZoneInfo(value['timezone'])
        except (ValueError,ZoneInfoNotFoundError):raise Error('Unknown IANA timezone')
        if type(value.get('ordinary_report_approval'))!=bool:raise Error('Report approval process must be chosen explicitly')
    if key=='repair_policy':
        items=value.get('checklist')
        if not isinstance(items,list) or not items or len(items)>100 or any(not isinstance(i,dict) or not isinstance(i.get('key'),str) or not i['key'] or not i.get('label') or not i.get('source_ref') for i in items):raise Error('Explicit sourced technical checklist required')
        if len({i['key'] for i in items})!=len(items):raise Error('Duplicate checklist key')
        required(value,'release_authority_source')
    if key=='certification_policy':
        values=value.get('thresholds')
        if not isinstance(values,list) or any(type(v)!=int or v<0 for v in values) or len(values)!=len(set(values)):raise Error('Reminder thresholds must be explicit non-negative days')
        if type(value.get('expiry_inclusive'))!=bool:raise Error('Expiry boundary must be explicitly confirmed')
    if key=='maintenance_policy':required(value,'procedure_source')
    if key=='lifecycle_policy':required(value,'authority_source')
    return value

def save_policy(registry,actor_id,payload):
    if not isinstance(payload,dict):raise Error('Policy payload required')
    key=payload.get('key');action=payload.get('action')
    if key not in KEYS or action not in ('propose','approve','withdraw'):raise Error('Unknown policy operation')
    def change(c,current):
        old=c.execute('SELECT value FROM registry_meta WHERE key=?',(key,)).fetchone()
        prior=json.loads(old[0]) if old else {};revision=prior.get('revision',0)
        if payload.get('expected_revision')!=revision:raise Error('Policy changed; reload before writing',409)
        if action=='propose':
            draft=c.execute('SELECT value FROM registry_meta WHERE key=?',('draft:'+key,)).fetchone()
            draft_revision=json.loads(draft[0]).get('revision',0) if draft else 0
            if payload.get('expected_draft_revision',0)!=draft_revision:raise Error('Proposal changed; reload before writing',409)
            value=validate(key,payload.get('value'));value.update({'mode':'OPERATIONAL','approved':False,'revision':draft_revision+1,'proposed_by':actor_id,'at':now()})
            c.execute('INSERT OR REPLACE INTO registry_meta VALUES(?,?)',('draft:'+key,js(value)))
            audit(c,actor_id,'POLICY_PROPOSE',key,prior,value)
            return {'key':key,'draft':value,'active_unchanged':True}
        delegation=next((g for g in active_grants(c,actor_id) if g['department_id']=='*' and not g['site'] and 'policy_approve' in g['permissions'] and g['authority_ref']),None)
        if not delegation:
            raise Error('Explicit global professional policy delegation required; technical admin is insufficient',403)
        if action=='withdraw':
            if not prior:raise Error('Policy absent',404)
            value={**prior,'approved':False,'revision':revision+1,'withdrawn_by':actor_id,'at':now()}
        else:
            draft=c.execute('SELECT value FROM registry_meta WHERE key=?',('draft:'+key,)).fetchone()
            if not draft:raise Error('Sourced policy proposal required',409)
            value=validate(key,json.loads(draft[0]));required(payload,'document_id','version_id')
            if payload.get('expected_draft_revision')!=value['revision']:raise Error('Proposal changed; review the current version before approval',409)
            registry._document_access(c,current,payload['document_id'])
            if not c.execute('SELECT 1 FROM document_versions WHERE id=? AND document_id=?',(payload['version_id'],payload['document_id'])).fetchone():raise Error('Source version does not belong to the policy document')
            # The original file must pass the same live scanner/integrity gate as download.
            from .repair_workflow import Workflow
            Workflow(registry.cmms).file_ready(c,current,{'document_id':payload['document_id'],'version_id':payload['version_id']},'POLICY-'+payload['version_id'])
            value.update({'mode':'OPERATIONAL','approved':True,'revision':revision+1,'approved_by':actor_id,'authority_ref':delegation['authority_ref'],'source_document_id':payload['document_id'],'source_version_id':payload['version_id'],'at':now()})
        c.execute('INSERT OR REPLACE INTO registry_meta VALUES(?,?)',(key,js(value)))
        clear_reconciliation(c,'policies',key)
        audit(c,actor_id,'POLICY_'+action.upper(),key,prior,value)
        return {'key':key,'policy':value}
    permission='policy_manage' if action=='propose' else 'policy_approve'
    def replay_guard(c,current):
        if action!='propose' and not any(g['department_id']=='*' and not g['site'] and 'policy_approve' in g['permissions'] and g['authority_ref'] for g in active_grants(c,actor_id)):
            raise Error('Current global professional delegation required',403)
    return registry._write(actor_id,permission,'POLICY_'+action,payload,change,replay_guard)
