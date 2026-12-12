"""Local account authentication. No defaults, web setup endpoint or seeded rights."""
import hashlib
import hmac
import ipaddress
import json
import os
import re
import secrets
import sqlite3
import threading
import time
from contextlib import contextmanager,nullcontext
from datetime import datetime, timezone
from urllib.parse import urlsplit

from .db import audit, connect, js, now
from .service import Error, identifier, new_id, required, PERMISSIONS
from . import anonymous_challenge

# Freeze operational role definitions before any synthetic fixture config mutates
# legacy module globals. Runtime/test permissions cannot bleed across contexts.
ROLE_PERMISSIONS={role:frozenset(value) for role,value in PERMISSIONS.items()}

SCHEMA = '''
CREATE TABLE auth_users(actor_id TEXT PRIMARY KEY REFERENCES actors(id),username TEXT UNIQUE NOT NULL,password_hash TEXT NOT NULL,active INTEGER NOT NULL DEFAULT 1,valid_until TEXT,revision INTEGER NOT NULL DEFAULT 1);
CREATE TABLE auth_sessions(token_hash TEXT PRIMARY KEY,actor_id TEXT REFERENCES actors(id),csrf TEXT NOT NULL,created REAL NOT NULL,last_seen REAL NOT NULL,expires REAL NOT NULL,user_revision INTEGER);
CREATE TABLE auth_attempts(bucket TEXT PRIMARY KEY,window_start REAL NOT NULL,attempts INTEGER NOT NULL);
CREATE TABLE auth_grant_details(grant_id TEXT PRIMARY KEY REFERENCES department_grants(id),role TEXT NOT NULL,site TEXT,authority_ref TEXT);
'''
MODE='LOCAL_ACCOUNTS_V1'
PASSWORD_N=2**17
PASSWORD_R=8
PASSWORD_P=1
# One scrypt worker leaves room for web and ClamAV in the 2 GB / 1 CPU service.
HASH_SLOTS=threading.BoundedSemaphore(1)
SYSTEM_PERMISSIONS={'read','import','backup','audit','export','asset_edit','asset_confirm','catalog_edit','files_read','files_write','finance_read','registry_import','registry_export','department_export','auth_manage','policy_manage'}
EXTRA_PERMISSIONS={
    'reporter':{'department_update','department_receive','department_export'},
    'dispatcher':{'department_export','department_resolve'},
    'inspector':{'cert_write','cert_confirm','cert_manage'},
    'technician':{'pm_write','pm_start','pm_complete','pm_readings'},
    'releaser':{'pm_release','policy_approve'},
}
LIFECYCLE_ROLES={
    'lifecycle_recorder':{'read','files_read','registry_export','lifecycle_classify'},
    'lifecycle_inspector':{'read','files_read','registry_export','lifecycle_confirm'},
    'liquidation_manager':{'read','files_read','registry_export','lifecycle_disposition'},
}

@contextmanager
def authority_read_snapshot(c):
    """Share raw authority queries within one freshly opened, read-only connection."""
    c.execute('PRAGMA query_only=ON')
    c.execute('BEGIN')
    c.authority_read_facts={}
    try:
        yield
    finally:
        del c.authority_read_facts


def _authority_read(c,sql,params=(),*,rows=False):
    facts=getattr(c,'authority_read_facts',None)
    if facts is None or not c.in_transaction:
        cursor=c.execute(sql,params)
        return cursor if rows else cursor.fetchone()
    key=(sql,params,rows)
    if key not in facts:
        cursor=c.execute(sql,params)
        facts[key]=cursor.fetchall() if rows else cursor.fetchone()
    return facts[key]


def _runtime_state(c):
    # Read both flags atomically, with reuse only in an explicit read snapshot.
    try:
        return _authority_read(c,"""SELECT
            (SELECT value FROM main.registry_meta WHERE key='runtime_mode'),
            EXISTS(SELECT 1 FROM main.registry_meta WHERE key='repair_demo_only')""")
    except sqlite3.OperationalError as error:
        if getattr(error,'sqlite_errorcode',None)==sqlite3.SQLITE_ERROR and str(error)=='no such table: main.registry_meta':
            return None
        raise

def operational(c):
    state=_runtime_state(c)
    return bool(state and state[0]==MODE)

def guard(c):
    state=_runtime_state(c)
    if not state or state[0]!=MODE:raise Error('Operational account schema required',403)
    if state[1]:raise Error('Synthetic and operational contexts cannot be combined',403)
    if not _authority_read(c,"SELECT 1 FROM sqlite_master WHERE name='auth_users'"):raise Error('Authentication schema unavailable',503)
    if _authority_read(c,'SELECT 1 FROM actors WHERE simulation<>0'):raise Error('Simulated actors refused in operational database',403)

def validate_username(value):
    if not isinstance(value,str) or not re.fullmatch(r'[a-z0-9][a-z0-9._-]{2,63}',value):raise Error('Username: 3–64 lowercase letters, digits, dot, underscore or dash')
    return value

def password_bytes(value):
    if not isinstance(value,str) or not 15<=len(value)<=256:raise Error('Password must contain 15–256 characters')
    raw=value.encode('utf-8')
    if len(raw)>1024:raise Error('Password exceeds UTF-8 size limit')
    return raw

def derive(raw,salt):
    if not HASH_SLOTS.acquire(blocking=False):raise Error('Authentication busy; try again shortly',429)
    try:return hashlib.scrypt(raw,salt=salt,n=PASSWORD_N,r=PASSWORD_R,p=PASSWORD_P,dklen=32,maxmem=256*1024*1024)
    finally:HASH_SLOTS.release()

def hash_password(value):
    salt=secrets.token_bytes(16)
    digest=derive(password_bytes(value),salt)
    return f'scrypt${PASSWORD_N}${PASSWORD_R}${PASSWORD_P}${salt.hex()}${digest.hex()}'

def verify_password(value,encoded):
    raw=value.encode('utf8') if isinstance(value,str) and len(value)<=256 else b''
    try:
        algorithm,n,r,p,salt,digest=encoded.split('$')
        if (algorithm,int(n),int(r),int(p))!=('scrypt',PASSWORD_N,PASSWORD_R,PASSWORD_P):return False
        salt=bytes.fromhex(salt);expected=bytes.fromhex(digest)
        if len(salt)!=16 or len(expected)!=32:return False
    except (ValueError,TypeError,AttributeError):return False
    return hmac.compare_digest(derive(raw,salt),expected)

def clear_login_attempts(c,username):
    # Only after a successful password proof/recovery, in its existing transaction.
    # Peer and activation limits remain intact; this does not prevent re-locking.
    subject=hashlib.sha256(username.encode()).hexdigest()
    c.execute('DELETE FROM auth_attempts WHERE bucket IN (?,?)',
              ('user:'+subject,'reauth:user:'+subject))

def permissions_for(role):
    if role in LIFECYCLE_ROLES:return sorted(LIFECYCLE_ROLES[role])
    if role=='owner_admin':
        from .owner import OWNER_PERMISSIONS
        return sorted(OWNER_PERMISSIONS)
    if role=='policy_approver':return ['read','files_read','registry_export','policy_approve']
    if role=='admin':return sorted(SYSTEM_PERMISSIONS)
    if role not in ROLE_PERMISSIONS:raise Error('Unknown application role')
    return sorted(set(ROLE_PERMISSIONS[role])|EXTRA_PERMISSIONS.get(role,set()))

BASIC_RECORD_PERMISSIONS={'report','triage','assign','accept','start','wait','resume','finish','check','handover','reopen','supplement','correct','repair_files_write','department_update','department_receive','department_resolve','cert_write','cert_confirm','cert_manage','pm_write','pm_start','pm_complete','pm_readings'}

def basic_record_authorized(c,actor_id):
    row=_authority_read(c,"SELECT value FROM registry_meta WHERE key='basic_record_accounts'")
    if not row:return False
    value=json.loads(row[0])
    if value.get('mode')!='USER_AUTHORIZED_BASIC_RECORDS' or not value.get('source_ref') or actor_id not in value.get('actor_ids',[]):return False
    return not _authority_read(c,"SELECT 1 FROM registry_meta WHERE key IN ('repair_policy','certification_policy','maintenance_policy')")

def active_grants(c,actor_id,instant=None):
    rows=_authority_read(c,'''SELECT g.*,d.role,d.site,d.authority_ref FROM department_grants g
        JOIN auth_grant_details d ON d.grant_id=g.id WHERE g.actor_id=? AND g.revoked=0''',(actor_id,),rows=True)
    # Expiry, effective permissions and owner validity are evaluated at every call.
    return _effective_grants(c,rows,instant)

def roster_grants(c):
    rows=c.execute('''SELECT g.*,d.role,d.site,d.authority_ref FROM department_grants g
        JOIN auth_grant_details d ON d.grant_id=g.id JOIN actors a ON a.id=g.actor_id
        WHERE g.revoked=0 AND a.active=1 AND a.simulation=0''')
    result={}
    for grant in _effective_grants(c,rows):result.setdefault(grant['actor_id'],[]).append(grant)
    return result

def _effective_grants(c,rows,instant=None):
    instant=datetime.fromisoformat(instant or now())
    result=[]
    for row in rows:
        if row['role']=='owner_admin' or row['id'].startswith('OWNER-GRANT-') or (row['authority_ref'] or '').startswith('OWNER-ATTEST-'):
            from .owner import owner_grant_valid
            if not owner_grant_valid(c,row):continue
        if datetime.fromisoformat(row['valid_from'])<=instant and (not row['valid_to'] or instant<datetime.fromisoformat(row['valid_to'])):
            item=dict(row);item['permissions']=json.loads(item.pop('permissions_json'))
            if item['role'] in ('admin','owner_admin') and basic_record_authorized(c,item['actor_id']):
                item['permissions']=sorted(set(item['permissions'])|BASIC_RECORD_PERMISSIONS)
                item['authority_ref']=item['authority_ref'] or 'USER_AUTHORIZED_BASIC_RECORDS'
            result.append(item)
    return result

def _authorize_device(actor,data,permission,grants):
    eligible=[g for g in grants if permission in g['permissions'] and g['department_id'] in ('*',data.get('using_department_id')) and (not g['site'] or g['site']==data.get('site'))]
    if not eligible:
        raise Error('Current department/site grant does not permit '+permission,403)
    if permission!='read':actor['authority_ref']=next((g['authority_ref'] for g in eligible if g['authority_ref']),None)

def authorize_device(c,actor,data,permission='read'):
    return _authorize_device(actor,data,permission,active_grants(c,actor['id']))

def authorize_devices(c,actor,records,permission='read'):
    grants=active_grants(c,actor['id'])
    for data in records:_authorize_device(actor,data,permission,grants)

def has_global_permission(c,actor_id,permission):
    """Use an effective grant, never the presentation role or actor.site=None."""
    try:actor(c,actor_id,permission)
    except Error:return False
    return any(g['department_id']=='*' and g['site'] is None and permission in g['permissions']
               for g in active_grants(c,actor_id))

def actor(c,actor_id,permission='read'):
    guard(c)
    from .account_activation import is_pending
    if is_pending(c,actor_id):raise Error('Account activation is pending',403)
    row=_authority_read(c,'''SELECT a.*,u.valid_until account_expires FROM actors a JOIN auth_users u ON u.actor_id=a.id
        WHERE a.id=? AND a.active=1 AND a.simulation=0 AND u.active=1
        ''',(actor_id,))
    if not row or (row['account_expires'] and datetime.fromisoformat(row['account_expires'])<=datetime.now(timezone.utc)):raise Error('Account is inactive or expired',403)
    result=dict(row);grants=active_grants(c,actor_id)
    eligible=[g for g in grants if permission in g['permissions']]
    if not eligible:raise Error('Current grants do not permit '+permission,403)
    result['permissions']=sorted({p for g in grants for p in g['permissions']})
    result['roles']=sorted({g['role'] for g in grants})
    result['role']=eligible[0]['role']
    result['department_ids']=sorted({g['department_id'] for g in grants})
    result['authority_ref']=next((g['authority_ref'] for g in eligible if g['authority_ref']),None)
    result['site']=None  # Per-grant site is checked together with department, never unioned.
    result['operational']=True
    return result

def require_policy(c,key):
    row=c.execute('SELECT value FROM registry_meta WHERE key=?',(key,)).fetchone()
    if not row:raise Error('Policy not configured: '+key,409)
    value=json.loads(row[0])
    if reconciliation_issues(c,'policies').get(key):raise Error('Policy source requires reconciliation after restore: '+key,409)
    if not value.get('approved') or not value.get('source_ref') or value.get('mode')!='OPERATIONAL':raise Error('Approved operational policy required: '+key,409)
    return value

def workflow_settings(c,key):
    """Built-in record management; an existing policy still controls its workflow."""
    if c.execute('SELECT 1 FROM registry_meta WHERE key=?',(key,)).fetchone():return require_policy(c,key)
    if reconciliation_issues(c,'policies').get(key):raise Error('Workflow requires reconciliation after restore: '+key,409)
    basic={
        'department_policy':{'timezone':'Asia/Bangkok','ordinary_report_approval':False,'correction_approval':False},
        'repair_policy':{'checklist':[],
            'release_authority_source':'CURRENT_ACCOUNT_AUTHORITY',
            'return_to_service_rule':'TECHNICAL_CONFIRMATION_AND_DEPARTMENT_RECEIPT'},
        'certification_policy':{'thresholds':[],'expiry_inclusive':True},
        'maintenance_policy':{'procedure_source':'PER_RECORD_PROCEDURE'},
    }
    if key not in basic:raise Error('Unknown workflow: '+key,409)
    return {'mode':'BASIC_MANAGEMENT','approved':False,'source_ref':'APPLICATION_BASIC_RECORD',**basic[key]}

def reconciliation_issues(c,category):
    row=c.execute("SELECT value FROM registry_meta WHERE key='restore_reconciliation'").fetchone()
    return json.loads(row[0]).get(category,{}) if row else {}

def clear_reconciliation(c,category,item):
    row=c.execute("SELECT value FROM registry_meta WHERE key='restore_reconciliation'").fetchone()
    if row:
        value=json.loads(row[0]);value.get(category,{}).pop(item,None)
        c.execute("UPDATE registry_meta SET value=? WHERE key='restore_reconciliation'",(js(value),))

def check_write(c,payload):
    if not isinstance(payload,dict):raise Error('Request must be a JSON object')
    if operational(c):
        guard(c)
        if payload.get('operational_ack') is not True or payload.get('simulation_ack') is True:raise Error('Explicit operational acknowledgement required',422)
    elif payload.get('simulation_ack') is not True:raise Error('Explicit synthetic acknowledgement required',422)

def checklist(c):
    if operational(c):return workflow_settings(c,'repair_policy')['checklist']
    from .service import CHECKLIST
    return CHECKLIST

RENDER_PLATFORM_SERVICE_ID=os.environ.get('CMMS_APPROVED_SERVICE_ID','')
RENDER_PLATFORM_ORIGIN=os.environ.get('CMMS_PLATFORM_ORIGIN','')
RENDER_CUSTOM_ORIGIN=os.environ.get('CMMS_CUSTOM_ORIGIN','')

class SecurityConfig:
    def __init__(self,origin=None,proxy_cidrs=(),*,mode='verified_proxy',expected_service_id=None,render_env=None,render_legacy_redirect=False):
        if mode not in ('verified_proxy','render_platform'):raise ValueError('Unknown security mode; no automatic fallback')
        self.mode=mode
        if type(render_legacy_redirect) is not bool:raise ValueError('Render legacy redirect requires an explicit boolean')
        if render_legacy_redirect and (mode!='render_platform' or origin!=RENDER_CUSTOM_ORIGIN):
            raise ValueError('Render legacy redirect requires the exact custom HTTPS origin in render_platform mode')
        self.render_legacy_redirect=render_legacy_redirect
        if mode=='render_platform':
            if not origin or not RENDER_PLATFORM_SERVICE_ID or not re.fullmatch(r'https://[a-z0-9-]+[.]onrender[.]com',RENDER_PLATFORM_ORIGIN) or origin not in (RENDER_PLATFORM_ORIGIN,RENDER_CUSTOM_ORIGIN) or expected_service_id!=RENDER_PLATFORM_SERVICE_ID:
                raise ValueError('Render platform mode requires the explicitly approved service and exact HTTPS origin')
            if proxy_cidrs:raise ValueError('Render platform mode cannot mix trusted-proxy configuration')
            env=os.environ if render_env is None else render_env
            expected={'RENDER':'true','RENDER_SERVICE_ID':expected_service_id,'RENDER_SERVICE_TYPE':'web',
                      'RENDER_EXTERNAL_HOSTNAME':urlsplit(RENDER_PLATFORM_ORIGIN).hostname,'RENDER_EXTERNAL_URL':RENDER_PLATFORM_ORIGIN}
            if any(env.get(key)!=value for key,value in expected.items()):
                raise ValueError('Render platform metadata does not match the approved deployment')
        elif expected_service_id is not None:
            raise ValueError('Render service binding requires explicit render_platform mode')
        self.origin=origin;self.proxy_networks=tuple(ipaddress.ip_network(x,strict=True) for x in proxy_cidrs)
        self.public=False
        if origin:
            parsed=urlsplit(origin)
            if parsed.path or parsed.query or parsed.fragment or parsed.username or parsed.password or not parsed.hostname or origin.endswith('/'):
                raise ValueError('Origin must be an exact scheme and host, without path or credentials')
            self.public=parsed.hostname not in ('127.0.0.1','localhost')
            if parsed.scheme!=('https' if self.public else 'http'):raise ValueError('Public origin requires HTTPS; loopback origin requires HTTP')
            if '*' in origin:raise ValueError('Wildcard origin refused')
            if self.public and mode=='verified_proxy' and not self.proxy_networks:raise ValueError('Public TLS ingress requires explicit verified proxy networks')

    def base(self,port):return self.origin or f'http://127.0.0.1:{port}'

    def check(self,headers,peer,port,*,method=None,target=None):
        origins={self.base(port)} if self.origin else {f'http://127.0.0.1:{port}',f'http://localhost:{port}'}
        if self.render_legacy_redirect:origins.add(RENDER_PLATFORM_ORIGIN)
        hosts={urlsplit(x).netloc for x in origins}
        host=headers.get('Host')
        if len(headers.get_all('Host',[]))!=1 or host not in hosts:raise Error('Host not configured',403)
        paired={x for x in origins if urlsplit(x).netloc==host} if self.public else origins
        if len(headers.get_all('Origin',[]))>1 or (headers.get_all('Origin',[]) and headers.get('Origin') not in paired):raise Error('Origin not configured for Host',403)
        fetch_sites=headers.get_all('Sec-Fetch-Site',[])
        if len(fetch_sites)>1 or fetch_sites and fetch_sites[0] not in ('same-origin','same-site','none','cross-site'):
            raise Error('Ambiguous request origin',403)
        if fetch_sites==['cross-site']:
            # A link from another site may open only the public, static app shell.
            # All API, file, embedded and state-changing requests still fail closed.
            app_navigation=(isinstance(target,str) and (
                target in ('/','/kho-cho-thanh-ly/','/ban-chuan/','/bao-tri/','/tai-khoa/','/kiem-dinh/') or
                re.fullmatch(r'/(?:ban-chuan|so-ly-lich|sua-chua)/[A-Za-z0-9_-]{1,128}',target) or
                re.fullmatch(r'/(?:bao-tri|tai-khoa|kiem-dinh)/\?device=[A-Za-z0-9_-]{1,128}',target)))
            lengths=headers.get_all('Content-Length',[])
            fetch_user=headers.get_all('Sec-Fetch-User',[])
            navigation_host=(self.public and (host==urlsplit(self.origin).netloc or
                             self.render_legacy_redirect and host==urlsplit(RENDER_PLATFORM_ORIGIN).netloc))
            if not (navigation_host and method=='GET' and
                    app_navigation and not headers.get_all('Origin',[]) and
                    headers.get_all('Sec-Fetch-Mode',[])==['navigate'] and
                    headers.get_all('Sec-Fetch-Dest',[])==['document'] and
                    fetch_user in ([],['?1']) and lengths in ([],['0']) and
                    not headers.get_all('Transfer-Encoding',[]) and not headers.get_all('Expect',[]) and
                    not getattr(headers,'defects',())):
                raise Error('Cross-site request refused',403)
        # render_platform trusts the explicitly approved Render edge boundary.
        # Internal peers may use HTTP. Forwarded headers are never TLS proof or
        # client identity in that mode; Host/Origin/auth/CSRF remain mandatory.
        if self.public and self.mode=='verified_proxy':
            if not any(ipaddress.ip_address(peer) in n for n in self.proxy_networks):raise Error('Untrusted TLS ingress peer',403)
            if len(headers.get_all('X-Forwarded-Proto',[]))!=1 or headers.get('X-Forwarded-Proto')!='https':raise Error('Verified HTTPS ingress required',403)
        if self.render_legacy_redirect and host==urlsplit(RENDER_PLATFORM_ORIGIN).netloc:
            # email.parser may silently discard later fields after a malformed
            # line. Do not treat a truncated header set as proof of no body.
            if (getattr(headers,'defects',()) or len(headers.get_all('Sec-Fetch-Site',[]))>1 or
                    any(not re.fullmatch(r"[!#$%&'*+\-.^_`|~0-9A-Za-z]+",name) or
                        any(ord(char)<32 or ord(char)==127 for char in value)
                        for name,value in headers.items())):
                raise Error('Malformed legacy request headers',403)
            # This host never serves application/API traffic or consumes a body.
            # Match the original wire target; parsing/normalizing first can turn
            # //evil, encoded separators or fragments into a different target.
            safe_navigation=(isinstance(target,str) and (
                target in ('/','/ban-chuan/','/bao-tri/','/tai-khoa/','/kiem-dinh/') or
                re.fullmatch(r'/(?:ban-chuan|so-ly-lich|sua-chua)/[A-Za-z0-9_-]{1,128}',target) or
                re.fullmatch(r'/(?:bao-tri|tai-khoa|kiem-dinh)/\?device=[A-Za-z0-9_-]{1,128}',target)))
            lengths=headers.get_all('Content-Length',[])
            if (method!='GET' or not safe_navigation or len(lengths)>1 or
                    (lengths and lengths!=['0']) or headers.get_all('Transfer-Encoding',[]) or
                    headers.get_all('Expect',[])):
                raise Error('Legacy host permits only body-free safe navigation redirects',403)
            return self.origin+target+'#'  # Empty fragment prevents inheriting old URL fragments.
        return None

class Auth:
    def __init__(self,db_path,clock=time.time,storage=None):self.db_path=db_path;self.clock=clock;self.storage=storage

    def configured(self):
        with connect(self.db_path) as c:
            guard(c);return bool(c.execute("SELECT 1 FROM registry_meta WHERE key='auth_setup_complete' AND value='1'").fetchone())

    def bootstrap_admin(self,username,name,password):
        # Called only from an interactive operator CLI, never exposed by HTTP.
        username=validate_username(username);required({'name':name},'name');encoded=hash_password(password)
        with connect(self.db_path) as c:
            c.execute('BEGIN IMMEDIATE');guard(c)
            if c.execute('SELECT 1 FROM auth_users').fetchone() or c.execute("SELECT 1 FROM registry_meta WHERE key='auth_setup_complete'").fetchone():raise Error('Bootstrap already consumed',409)
            aid=new_id('USR');gid=new_id('GRANT')
            c.execute('INSERT INTO actors VALUES(?,?,?,?,?,1,0)',(aid,name,'admin',None,None))
            c.execute('INSERT INTO auth_users(actor_id,username,password_hash) VALUES(?,?,?)',(aid,username,encoded))
            c.execute('INSERT INTO department_grants VALUES(?,?,?,?,?,?,0)',(gid,aid,'*',js(permissions_for('admin')),now(),None))
            c.execute('INSERT INTO auth_grant_details VALUES(?,?,?,?)',(gid,'admin',None,None))
            c.execute("INSERT INTO registry_meta VALUES('auth_setup_complete','1')")
            audit(c,aid,'AUTH_BOOTSTRAP',aid,None,{'username':username,'role':'admin','clinical_permissions':False})
            return {'actor_id':aid,'configured':True}

    @staticmethod
    def token_hash(token):return hashlib.sha256(token.encode('ascii')).hexdigest()

    def issue(self,c,actor_id=None,user_revision=None):
        if actor_id is None:
            guard(c)
            return anonymous_challenge.issue(c,self.clock())
        t=self.clock()
        # Expired legacy/session rows are cleaned during authenticated writes,
        # never by untrusted anonymous bootstrap traffic.
        c.execute('DELETE FROM auth_sessions WHERE expires<=?',(t,))
        token=secrets.token_urlsafe(32);csrf=secrets.token_urlsafe(32)
        expires=t+(12*3600 if actor_id else 600)
        c.execute('INSERT INTO auth_sessions VALUES(?,?,?,?,?,?,?)',(self.token_hash(token),actor_id,csrf,t,t,expires,user_revision))
        return token,{'actor_id':actor_id,'csrf':csrf,'expires':expires}

    def session(self,token,required=True,*,read_projection=False,read_connection=None):
        if isinstance(token,str) and token.startswith(anonymous_challenge.PREFIX):
            with connect(self.db_path) as c:
                guard(c);current=anonymous_challenge.verify(c,token,self.clock())
            if current and not required:return current
            if required:raise Error('Authentication required',401)
            return None
        if not isinstance(token,str) or not re.fullmatch(r'[A-Za-z0-9_-]{43}',token):
            if required:raise Error('Authentication required',401)
            return None
        touch=None
        reader=read_connection() if read_projection and read_connection is not None else connect(self.db_path)
        with reader as c, (authority_read_snapshot(c) if read_projection else nullcontext()):
            guard(c)
            token_hash=self.token_hash(token)
            if read_projection:
                r=c.execute('''SELECT s.*,u.active AS account_active,u.revision AS account_revision,
                        u.valid_until AS account_valid_until FROM auth_sessions s
                        LEFT JOIN auth_users u ON u.actor_id=s.actor_id WHERE s.token_hash=?''',(token_hash,)).fetchone()
            else:
                r=c.execute('SELECT * FROM auth_sessions WHERE token_hash=?',(token_hash,)).fetchone()
            t=self.clock()
            if not r or r['expires']<=t or (r['actor_id'] and r['last_seen']+1800<=t):
                if required:raise Error('Session expired',401)
                return None
            if r['actor_id']:
                if read_projection:
                    active,revision,valid_until=r['account_active'],r['account_revision'],r['account_valid_until']
                else:
                    u=c.execute('SELECT * FROM auth_users WHERE actor_id=?',(r['actor_id'],)).fetchone()
                    active,revision,valid_until=(u['active'],u['revision'],u['valid_until']) if u else (None,None,None)
                invalid=not active or revision!=r['user_revision'] or (valid_until and datetime.fromisoformat(valid_until)<=datetime.now(timezone.utc))
                if invalid:
                    if not required:return None
                    raise Error('Account session revoked',401)
                try:actor(c,r['actor_id'])
                except Error:
                    if not required:return None
                    raise Error('Current account grants no longer permit access',401)
            elif required:raise Error('Authentication required',401)
            # Coalesce activity writes; idle expiry may be earlier by less than one second, never later.
            if r['actor_id'] and t-r['last_seen']>=1:
                touch=(t,r['token_hash'],t-1)
            current=dict(r)
            if read_projection:
                for key in ('account_active','account_revision','account_valid_until'):
                    del current[key]
        if touch:
            # This write does not authorize the request: account revision and current grants
            # were rechecked above.  Use a separate best-effort transaction so SQLite's
            # single writer cannot turn a validated read into a slow 500.  Skipping the
            # touch can only make idle expiry earlier; it cannot extend or revive a session.
            writer=connect(self.db_path)
            try:
                writer.execute('PRAGMA busy_timeout=0')
                writer.execute('UPDATE auth_sessions SET last_seen=? WHERE token_hash=? AND last_seen<=?',touch)
                writer.commit()
            except sqlite3.OperationalError as error:
                writer.rollback()
                if getattr(error,'sqlite_errorcode',0)&255 not in (sqlite3.SQLITE_BUSY,sqlite3.SQLITE_LOCKED):raise
            finally:
                writer.close()
        return current

    def challenge(self,token):
        current=self.session(token,False)
        if current:return None,current
        with connect(self.db_path) as c:
            return self.issue(c)

    def _reauth_proof(self,c,token,csrf,user):
        # Use the caller's write transaction, never a separate session read.
        # Recheck before charging protected budgets and again before rotation.
        row=c.execute('SELECT * FROM auth_sessions WHERE token_hash=?',(self.token_hash(token),)).fetchone()
        t=self.clock()
        if (not row or row['actor_id']!=user['actor_id'] or
                not secrets.compare_digest(str(csrf),row['csrf']) or row['expires']<=t or
                row['last_seen']+1800<=t or row['user_revision']!=user['revision'] or
                not user['active'] or (user['valid_until'] and
                datetime.fromisoformat(user['valid_until'])<=datetime.now(timezone.utc))):
            raise Error('Session CSRF check failed',403)
        actor(c,user['actor_id'])

    def login(self,token,csrf,username,password,peer):
        current=self.session(token,False)
        if not current or not secrets.compare_digest(str(csrf),current['csrf']):raise Error('Session CSRF check failed',403)
        if not self.configured():raise Error('Operator setup required',503)
        if not isinstance(username,str) or len(username)>64 or not isinstance(password,str) or len(password)>256:raise Error('Invalid username or password',401)
        buckets=['user:'+hashlib.sha256(username.encode()).hexdigest(),'peer:'+hashlib.sha256(peer.encode()).hexdigest()]
        with connect(self.db_path) as c:
            c.execute('BEGIN IMMEDIATE');t=self.clock()
            u=c.execute('SELECT * FROM auth_users WHERE username=?',(username,)).fetchone()
            protected=bool(u and current['actor_id'] and current['actor_id']==u['actor_id'])
            if protected:
                self._reauth_proof(c,token,csrf,u)
                buckets=['reauth:'+bucket for bucket in buckets]
            elif current['actor_id'] is None:
                anonymous_challenge.require(c,token,csrf,t)
            for bucket,limit in zip(buckets,(5,30)):
                r=c.execute('SELECT * FROM auth_attempts WHERE bucket=?',(bucket,)).fetchone()
                if r and r['window_start']+900>t:
                    if r['attempts']>=limit:raise Error('Too many login attempts; try later',429)
                    c.execute('UPDATE auth_attempts SET attempts=attempts+1 WHERE bucket=?',(bucket,))
                else:c.execute('INSERT OR REPLACE INTO auth_attempts VALUES(?,?,1)',(bucket,t))
            from .account_activation import is_pending,UNUSABLE_PASSWORD_HASH
            pending=bool(u and (is_pending(c,u['actor_id']) or u['password_hash']==UNUSABLE_PASSWORD_HASH))
        # Unknown names perform the same expensive derivation; no account enumeration.
        dummy=f'scrypt${PASSWORD_N}${PASSWORD_R}${PASSWORD_P}$'+('00'*16)+'$'+('00'*32)
        valid=verify_password(password,u['password_hash'] if u and not pending else dummy)
        with connect(self.db_path) as c:
            c.execute('BEGIN IMMEDIATE')
            live=c.execute('SELECT * FROM auth_users WHERE username=?',(username,)).fetchone()
            if not valid or not live or not live['active'] or live['password_hash']!=u['password_hash'] or (live['valid_until'] and datetime.fromisoformat(live['valid_until'])<=datetime.now(timezone.utc)):raise Error('Invalid username or password',401)
            if protected:
                if live['actor_id']!=u['actor_id']:raise Error('Session CSRF check failed',403)
                self._reauth_proof(c,token,csrf,live)
            else:actor(c,live['actor_id'])
            if current['actor_id'] is None:
                anonymous_challenge.consume(c,token,csrf,self.clock())
            else:c.execute('DELETE FROM auth_sessions WHERE token_hash=?',(self.token_hash(token),))
            clear_login_attempts(c,username)
            new_token,session=self.issue(c,live['actor_id'],live['revision'])
            audit(c,live['actor_id'],'AUTH_LOGIN',live['actor_id'],None,{'authenticated':True})
            return new_token,session

    def logout(self,token):
        current=self.session(token)
        with connect(self.db_path) as c:
            c.execute('DELETE FROM auth_sessions WHERE token_hash=?',(self.token_hash(token),))
            audit(c,current['actor_id'],'AUTH_LOGOUT',current['actor_id'],None,{'logged_out':True})

    def accounts(self,actor_id):
        with connect(self.db_path) as c:
            actor(c,actor_id,'auth_manage')
            from .owner import binding_summary
            from .account_metadata import account_presentation,selection_metadata,ROLE_METADATA
            issues=reconciliation_issues(c,'identities')
            return {'users':[account_presentation(c,{**dict(r),'identity_reconciliation':issues.get(r['id'])}) for r in c.execute('SELECT a.id,a.name,u.username,u.active,u.valid_until,u.revision FROM actors a JOIN auth_users u ON u.actor_id=a.id')],
                    'grants':[dict(r) for r in c.execute('SELECT g.id,g.actor_id,g.department_id,g.valid_from,g.valid_to,g.revoked,d.role,d.site,d.authority_ref FROM department_grants g JOIN auth_grant_details d ON d.grant_id=g.id')],
                    'roles':['admin','viewer','reporter','dispatcher','technician','inspector','releaser','policy_approver',*LIFECYCLE_ROLES],
                    'owner_admin':binding_summary(c),'role_metadata':ROLE_METADATA,
                    'metadata':selection_metadata(c,actor_id,self.db_path,self.storage)}

    def manage(self,operator,action,payload):
        def owner_protection(c):
            from .owner import protect_owner_account
            if not isinstance(payload,dict):return
            if action=='grant' and payload.get('role')=='owner_admin':
                raise Error('Owner enrollment is available only through the explicitly authorized trusted console',403)
            target=payload.get('actor_id')
            if action=='revoke':
                gid=identifier(payload.get('grant_id'),'grant_id')
                g=c.execute('SELECT actor_id FROM department_grants WHERE id=?',(gid,)).fetchone()
                target=g[0] if g else None
            if action in ('password','disable','enable','expiry','identity','grant','revoke'):
                protect_owner_account(c,operator,target)
        with connect(self.db_path) as c:
            actor(c,operator,'auth_manage');owner_protection(c)
            from .account_activation import is_pending
            if action=='password' and isinstance(payload,dict) and is_pending(c,payload.get('actor_id')):
                raise Error('Pending accounts must set their own password through activation',409)
        if not isinstance(payload,dict):raise Error('Account payload required')
        if action=='display_name' and set(payload)!={'actor_id','expected_username','expected_revision','expected_name','display_name','reason','request_key','operational_ack'}:raise Error('Display-name update requires only the account, expected state, name and reason')
        key=identifier(payload.get('request_key'),'request_key')
        from .registry_schema import fingerprint
        digest=fingerprint(['AUTH_'+action,{k:v for k,v in payload.items() if k!='password'}])
        encoded=hash_password(payload.get('password')) if action in ('create','password') else None
        with connect(self.db_path) as c:
            c.execute('BEGIN IMMEDIATE');actor(c,operator,'auth_manage');check_write(c,payload)
            owner_protection(c)
            old=c.execute('SELECT * FROM mutation_receipts WHERE actor_id=? AND request_key=?',(operator,key)).fetchone()
            if old:
                # Password-containing receipts use the same salted, expensive verifier
                # as the account. Never retain plaintext or a fast password digest.
                saved_digest,_,verifier=old['request_hash'].partition(':')
                if saved_digest!=digest or bool(verifier)!=bool(encoded) or (verifier and not verify_password(payload.get('password'),verifier)):
                    raise Error('Request key already used for different account payload',409)
                return json.loads(old['result_json'])
            audit_before=None
            if action=='display_name':
                aid=identifier(payload['actor_id'],'actor_id');username=validate_username(payload['expected_username'])
                name=payload['display_name']
                if not isinstance(name,str) or not name.strip() or len(name)>200 or any(ord(ch)<32 or ord(ch)==127 or ch in '<>' for ch in name):raise Error('Tên hiển thị cần 1–200 ký tự văn bản, không chứa thẻ hoặc ký tự điều khiển')
                required(payload,'reason')
                if len(payload['reason'])>1000:raise Error('Lý do tối đa 1000 ký tự')
                if type(payload['expected_revision']) is not int or payload['expected_revision']<1 or not isinstance(payload['expected_name'],str):raise Error('Exact current account revision and name required')
                target=c.execute('SELECT a.name,u.username,u.revision FROM actors a JOIN auth_users u ON u.actor_id=a.id WHERE a.id=?',(aid,)).fetchone()
                if not target:raise Error('Account not found',404)
                if username!=target['username'] or payload['expected_revision']!=target['revision'] or payload['expected_name']!=target['name']:raise Error('Account changed; reload before writing',409)
                audit_before={'username':username,'display_name':target['name'],'revision':target['revision']}
                # Compare the old name under the write lock; keep credential revision and sessions intact.
                c.execute('UPDATE actors SET name=? WHERE id=?',(name.strip(),aid))
                details={'username':username,'display_name':name.strip(),'revision':target['revision'],'reason':payload['reason']}
            elif action=='create':
                username=validate_username(payload.get('username'));required(payload,'name')
                if c.execute('SELECT 1 FROM auth_users WHERE username=?',(username,)).fetchone():raise Error('Username already exists',409)
                aid=new_id('USR')
                c.execute('INSERT INTO actors VALUES(?,?,?,?,?,1,0)',(aid,payload['name'],'viewer',None,None))
                c.execute('INSERT INTO auth_users(actor_id,username,password_hash) VALUES(?,?,?)',(aid,username,encoded))
                details={'username':username,'created_without_grants':True}
            elif action in ('password','disable','enable','expiry'):
                aid=identifier(payload.get('actor_id'),'actor_id')
                target=c.execute('SELECT * FROM auth_users WHERE actor_id=?',(aid,)).fetchone()
                if not target:raise Error('Account not found',404)
                if payload.get('expected_revision')!=target['revision']:raise Error('Account changed; reload before writing',409)
                if action=='disable' and aid==operator:raise Error('Cannot disable own active administrator session',409)
                if action=='password' and is_pending(c,aid):raise Error('Pending accounts must set their own password through activation',409)
                if action=='password':
                    c.execute('UPDATE auth_users SET password_hash=?,revision=revision+1 WHERE actor_id=?',(encoded,aid))
                    clear_login_attempts(c,target['username'])
                if action=='disable':c.execute('UPDATE auth_users SET active=0,revision=revision+1 WHERE actor_id=?',(aid,))
                if action=='enable':c.execute('UPDATE auth_users SET active=1,revision=revision+1 WHERE actor_id=?',(aid,))
                if action=='expiry':
                    from .service import timestamp
                    expires=timestamp(payload.get('valid_until'),future=True)
                    c.execute('UPDATE auth_users SET valid_until=?,revision=revision+1 WHERE actor_id=?',(expires,aid))
                from .account_activation import revoke_tokens
                revoke_tokens(c,aid,'account_'+action,self.clock())
                c.execute('DELETE FROM auth_sessions WHERE actor_id=?',(aid,));details={'action':action}
            elif action=='grant':
                aid=identifier(payload.get('actor_id'),'actor_id');role=payload.get('role');perms=permissions_for(role)
                if not c.execute('SELECT 1 FROM auth_users WHERE actor_id=?',(aid,)).fetchone():raise Error('Account not found',404)
                dep=identifier(payload.get('department_id'),'department_id');site=payload.get('site');authority=payload.get('authority_ref')
                if site is not None and (not isinstance(site,str) or len(site)>10000):raise Error('Site must be text')
                if authority is not None and (not isinstance(authority,str) or len(authority)>10000):raise Error('Authority reference must be text')
                if role=='admin' and (dep!='*' or site is not None):raise Error('Technical account administration must be explicitly global')
                if dep!='*' and not c.execute("SELECT 1 FROM catalog_records WHERE id=? AND kind='department'",(dep,)).fetchone():raise Error('Department must be selected from the existing catalog')
                if role not in ('admin','viewer'):
                    required(payload,'authority_ref','authority_document_id','authority_version_id')
                    from .repair_workflow import Workflow
                    from .service import Service
                    source={'document_id':payload['authority_document_id'],'version_id':payload['authority_version_id']}
                    Workflow(Service(self.db_path,self.storage)).file_ready(c,actor(c,operator,'auth_manage'),source,'AUTHORITY-'+source['version_id'])
                    if role=='policy_approver':
                        if dep!='*' or site is not None:raise Error('Policy authority must be explicitly global')
                    else:
                        required(payload,'site')
                        if dep=='*':raise Error('Clinical/workflow grants require an explicit department')
                from .service import timestamp
                start=timestamp(payload.get('valid_from'));end=timestamp(payload['valid_to']) if payload.get('valid_to') else None
                if end and datetime.fromisoformat(end)<=datetime.fromisoformat(start):raise Error('Grant end must follow its start')
                gid=new_id('GRANT')
                c.execute('INSERT INTO department_grants VALUES(?,?,?,?,?,?,0)',(gid,aid,dep,js(perms),start,end))
                c.execute('INSERT INTO auth_grant_details VALUES(?,?,?,?)',(gid,role,site,authority))
                details={'grant_id':gid,'role':role,'department_id':dep,'site':site,'authority_ref':authority,'authority_document_id':payload.get('authority_document_id'),'authority_version_id':payload.get('authority_version_id')}
            elif action=='identity':
                aid=identifier(payload.get('actor_id'),'actor_id');pid=identifier(payload.get('person_id'),'person_id')
                required(payload,'organization','source_ref','document_id','version_id')
                if not c.execute('SELECT 1 FROM auth_users WHERE actor_id=?',(aid,)).fetchone():raise Error('Account not found',404)
                person=c.execute("SELECT selectable FROM catalog_records WHERE id=? AND kind='person'",(pid,)).fetchone()
                if not person:raise Error('Person must be selected from the existing master catalog')
                from .account_activation import _has_table
                if _has_table(c,'auth_account_provisioning'):
                    reserved=c.execute('SELECT actor_id FROM auth_account_provisioning WHERE person_id=?',(pid,)).fetchone()
                    if reserved and reserved['actor_id']!=aid:raise Error('Person is reserved for a different account; reconcile before linking',409)
                    proposed=c.execute('SELECT person_id FROM auth_account_provisioning WHERE actor_id=?',(aid,)).fetchone()
                    if proposed and proposed['person_id']!=pid:raise Error('Person differs from the account proposal; reconcile before linking',409)
                conflict=c.execute('SELECT 1 FROM actor_identities WHERE person_id=? AND actor_id<>?',(pid,aid)).fetchone()
                if conflict:raise Error('Person is already linked to a different account',409)
                previous=c.execute('SELECT person_id FROM actor_identities WHERE actor_id=?',(aid,)).fetchone()
                if not person['selectable'] and (not previous or previous['person_id']!=pid):raise Error('Person is no longer available for new identity links',409)
                dep=identifier(payload.get('department_id'),'department_id')
                if not c.execute("SELECT 1 FROM catalog_records WHERE id=? AND kind='department'",(dep,)).fetchone():raise Error('Department must be selected from the existing catalog')
                if payload.get('identity_verified') is not True:raise Error('Explicit identity-source verification required')
                from .repair_workflow import Workflow
                from .service import Service
                Workflow(Service(self.db_path,self.storage)).file_ready(c,actor(c,operator,'auth_manage'),{'document_id':payload['document_id'],'version_id':payload['version_id']},'IDENTITY-'+payload['version_id'])
                c.execute('INSERT OR REPLACE INTO actor_identities VALUES(?,?,1)',(aid,pid))
                profiles=c.execute("SELECT value FROM registry_meta WHERE key='forms_person_profiles'").fetchone()
                profiles=json.loads(profiles[0]) if profiles else {}
                profiles[pid]={'organization':payload['organization'],'department_id':dep,'source':payload['source_ref'],'contact':payload.get('contact'),'identity_source':{'document_id':payload['document_id'],'version_id':payload['version_id']}}
                c.execute("INSERT OR REPLACE INTO registry_meta VALUES('forms_person_profiles',?)",(js(profiles),))
                clear_reconciliation(c,'identities',aid)
                details={'person_id':pid,'department_id':dep,'identity_verified':True,'source_ref':payload['source_ref'],'document_id':payload['document_id'],'version_id':payload['version_id']}
            elif action=='revoke':
                gid=identifier(payload.get('grant_id'),'grant_id');g=c.execute('SELECT * FROM department_grants WHERE id=?',(gid,)).fetchone()
                if not g:raise Error('Grant not found',404)
                aid=g['actor_id']
                owner_extra=c.execute("SELECT 1 FROM auth_grant_details WHERE grant_id=? AND role='owner_admin'",(gid,)).fetchone()
                if aid==operator and not owner_extra:raise Error('Use another administrator to revoke your own grant',409)
                c.execute('UPDATE department_grants SET revoked=1 WHERE id=?',(gid,));details={'grant_id':gid,'revoked':True}
            else:raise Error('Unknown account operation',404)
            audit(c,operator,'AUTH_'+action.upper(),aid,audit_before,details)
            result={'actor_id':aid,**details}
            c.execute('INSERT INTO mutation_receipts VALUES(?,?,?,?,?)',(operator,key,digest+(':'+encoded if encoded else ''),js(result),now()))
            return result
