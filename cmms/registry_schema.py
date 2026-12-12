"""Additive asset registry. Legacy CMMS rows and source snapshots stay intact."""
import json
import uuid
from pathlib import Path
from .db import audit, connect, js, now
from .importer import load_final

SCHEMA='''
CREATE TABLE IF NOT EXISTS registry_meta(key TEXT PRIMARY KEY,value TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS catalog_records(
 id TEXT PRIMARY KEY,kind TEXT NOT NULL,code TEXT,name TEXT NOT NULL,
 department_id TEXT REFERENCES catalog_records(id),data_json TEXT NOT NULL,
 revision INTEGER NOT NULL DEFAULT 1,selectable INTEGER NOT NULL DEFAULT 1);
CREATE UNIQUE INDEX IF NOT EXISTS unique_department_code ON catalog_records(code) WHERE kind='department' AND code IS NOT NULL;
CREATE TABLE IF NOT EXISTS catalog_sources(batch_sha TEXT,kind TEXT,source_row INTEGER,record_id TEXT REFERENCES catalog_records(id),source_json TEXT NOT NULL,PRIMARY KEY(batch_sha,kind,source_row));
CREATE TABLE IF NOT EXISTS catalog_versions(record_id TEXT REFERENCES catalog_records(id),revision INTEGER,data_json TEXT NOT NULL,at TEXT NOT NULL,PRIMARY KEY(record_id,revision));
CREATE TABLE IF NOT EXISTS registry_devices(
 device_id TEXT PRIMARY KEY,legacy_asset_id TEXT UNIQUE REFERENCES assets(id),
 qr_token TEXT UNIQUE NOT NULL,revision INTEGER NOT NULL,state TEXT NOT NULL,
 data_json TEXT NOT NULL,source_json TEXT NOT NULL,recorded_at TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS registry_versions(
 device_id TEXT REFERENCES registry_devices(device_id),revision INTEGER,
 state TEXT NOT NULL,data_json TEXT NOT NULL,data_hash TEXT NOT NULL,actor_id TEXT NOT NULL,
 reason TEXT NOT NULL,recorded_at TEXT NOT NULL,PRIMARY KEY(device_id,revision));
CREATE TABLE IF NOT EXISTS registry_links(
 id TEXT PRIMARY KEY,device_id TEXT REFERENCES registry_devices(device_id),device_revision INTEGER,
 kind TEXT NOT NULL,reference_json TEXT NOT NULL,snapshot_json TEXT NOT NULL,actor_id TEXT NOT NULL,at TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS registry_finance_sources(
 id TEXT PRIMARY KEY,device_id TEXT REFERENCES registry_devices(device_id),batch_id TEXT,
 source_row INTEGER,values_json TEXT NOT NULL,cells_json TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS file_contents(sha256 TEXT PRIMARY KEY,mime TEXT NOT NULL,size_bytes INTEGER NOT NULL,content BLOB NOT NULL);
CREATE TABLE IF NOT EXISTS asset_documents(
 id TEXT PRIMARY KEY,title TEXT NOT NULL,classification TEXT NOT NULL,revision INTEGER NOT NULL,created_at TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS document_asset_links(document_id TEXT REFERENCES asset_documents(id),device_id TEXT REFERENCES registry_devices(device_id),device_revision INTEGER NOT NULL,snapshot_json TEXT NOT NULL,PRIMARY KEY(document_id,device_id));
CREATE TABLE IF NOT EXISTS document_versions(
 id TEXT PRIMARY KEY,document_id TEXT REFERENCES asset_documents(id),revision INTEGER NOT NULL,
 file_sha256 TEXT REFERENCES file_contents(sha256),file_name TEXT NOT NULL,metadata_json TEXT NOT NULL,
 actor_id TEXT NOT NULL,uploaded_at TEXT NOT NULL,UNIQUE(document_id,revision));
CREATE TABLE IF NOT EXISTS registry_imports(
 id TEXT PRIMARY KEY,sha256 TEXT UNIQUE NOT NULL,file_name TEXT NOT NULL,content BLOB NOT NULL,
 preview_json TEXT NOT NULL,state TEXT NOT NULL,committed_json TEXT,actor_id TEXT NOT NULL,at TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS mutation_receipts(actor_id TEXT,request_key TEXT,request_hash TEXT NOT NULL,result_json TEXT NOT NULL,at TEXT NOT NULL,PRIMARY KEY(actor_id,request_key));
CREATE TRIGGER IF NOT EXISTS registry_version_no_update BEFORE UPDATE ON registry_versions BEGIN SELECT RAISE(ABORT,'registry versions immutable'); END;
CREATE TRIGGER IF NOT EXISTS registry_version_no_delete BEFORE DELETE ON registry_versions BEGIN SELECT RAISE(ABORT,'registry versions immutable'); END;
CREATE TRIGGER IF NOT EXISTS catalog_version_no_update BEFORE UPDATE ON catalog_versions BEGIN SELECT RAISE(ABORT,'catalog versions immutable'); END;
CREATE TRIGGER IF NOT EXISTS catalog_version_no_delete BEFORE DELETE ON catalog_versions BEGIN SELECT RAISE(ABORT,'catalog versions immutable'); END;
CREATE TRIGGER IF NOT EXISTS document_version_no_update BEFORE UPDATE ON document_versions BEGIN SELECT RAISE(ABORT,'document versions immutable'); END;
CREATE TRIGGER IF NOT EXISTS document_version_no_delete BEFORE DELETE ON document_versions BEGIN SELECT RAISE(ABORT,'document versions immutable'); END;
CREATE TRIGGER IF NOT EXISTS content_no_update BEFORE UPDATE ON file_contents BEGIN SELECT RAISE(ABORT,'file bytes immutable'); END;
CREATE TRIGGER IF NOT EXISTS content_no_delete BEFORE DELETE ON file_contents BEGIN SELECT RAISE(ABORT,'file bytes immutable'); END;
CREATE TRIGGER IF NOT EXISTS registry_link_no_update BEFORE UPDATE ON registry_links BEGIN SELECT RAISE(ABORT,'registry links immutable; append amendment'); END;
CREATE TRIGGER IF NOT EXISTS registry_link_no_delete BEFORE DELETE ON registry_links BEGIN SELECT RAISE(ABORT,'registry links immutable; append amendment'); END;
'''

def internal_id(prefix):return prefix+'-'+str(uuid.uuid4())

def fingerprint(value):
    return __import__('hashlib').sha256(js(value).encode()).hexdigest()


def repair_data_matches(left,right):
    """Only the top-level administrative note is outside the repair device basis."""
    return (isinstance(left,dict) and isinstance(right,dict)
            and {k:v for k,v in left.items() if k!='notes'}=={k:v for k,v in right.items() if k!='notes'})


def repair_snapshot_current(c,device,snapshot):
    """Match the same device through a verified, notes-only version chain.

    A change to any other field, even later reverted/reconfirmed, invalidates the
    old technical confirmation. Does not decide clinical use or authorize a user.
    """
    try:
        if not isinstance(snapshot,dict) or device['device_id']!=snapshot.get('device_id'):return False
        revision=device['revision'];prior=snapshot.get('revision');recorded=snapshot.get('data')
        current=json.loads(device['data_json'])
        if type(revision) is not int or type(prior) is not int or not 1<=prior<=revision:return False
        if not isinstance(recorded,dict) or snapshot.get('state')!=device['state']:return False
        if revision==prior:return current==recorded
        if device['state']!='CONFIRMED' or not repair_data_matches(current,recorded):return False
        expected=prior
        for version in c.execute('SELECT revision,state,data_json,data_hash FROM registry_versions WHERE device_id=? AND revision BETWEEN ? AND ? ORDER BY revision',
                                 (device['device_id'],prior,revision)):
            data=json.loads(version['data_json'])
            if (version['revision']!=expected or version['state']!='CONFIRMED'
                    or version['data_hash']!=fingerprint(data) or not repair_data_matches(data,recorded)
                    or expected==prior and data!=recorded):return False
            if expected==revision and data!=current:return False
            expected+=1
        return expected==revision+1
    except (KeyError,IndexError,TypeError,ValueError):return False

def initialize_registry(db_path,final_path):
    from .parts_schema import install as install_parts
    with connect(db_path) as conn:conn.executescript(SCHEMA)
    with connect(db_path) as conn:
        conn.execute('BEGIN IMMEDIATE')
        install_parts(conn)
        if not conn.execute("SELECT 1 FROM registry_meta WHERE key='final_seed'").fetchone():
            final=load_final(final_path)
            if final:
                sha=final['sha256_readable_snapshot'];by_code={};by_reference={}
                for position,row in enumerate(final['units'],1):
                    rid=internal_id('DEP');code=row[1] or None
                    data={'code':code,'name':row[2],'group_type':row[3],'notes':row[4],'effective_at':None,'source':'FINAL','operational_status':None}
                    conn.execute('INSERT INTO catalog_records VALUES(?,?,?,?,?,?,1,1)',(rid,'department',code,row[2],None,js(data)))
                    conn.execute('INSERT INTO catalog_sources VALUES(?,?,?,?,?)',(sha,'department',position,rid,js(row)))
                    conn.execute('INSERT INTO catalog_versions VALUES(?,?,?,?)',(rid,1,js(data),now()))
                    if code is not None:by_code[code]=rid
                    by_reference[(code,row[2])]=rid
                for position,row in enumerate(final['people'],1):
                    rid=internal_id('PER');department=by_reference.get((row[3] or None,row[4]))
                    data={'name':row[1],'title':row[2],'department_id':department,'source_department_code':row[3] or None,'source_department_name':row[4],'effective_at':None,'employment_status':None,'source':'FINAL'}
                    conn.execute('INSERT INTO catalog_records VALUES(?,?,?,?,?,?,1,1)',(rid,'person',None,row[1],department,js(data)))
                    conn.execute('INSERT INTO catalog_sources VALUES(?,?,?,?,?)',(sha,'person',position,rid,js(row)))
                    conn.execute('INSERT INTO catalog_versions VALUES(?,?,?,?)',(rid,1,js(data),now()))
                conn.execute('INSERT INTO registry_meta VALUES(?,?)',('final_seed',sha))
        existing={r[0] for r in conn.execute('SELECT device_id FROM registry_devices')}
        added=0
        for row in conn.execute('SELECT * FROM assets ORDER BY rowid').fetchall():
            if row['id'] in existing:continue
            raw=json.loads(row['raw_json'])
            code=raw.get('Mã tài sản');bhxh=raw.get('Mã BHXH')
            data={'asset_code':code if isinstance(code,str) else None,'bhxh_code':bhxh if isinstance(bhxh,str) else None,
                  'asset_code_verified':False,'bhxh_code_verified':False,'verification_ref':None,
                  'device_name':row['name'],'site':row['site'],'model':row['model'],'serial_number':row['serial'],
                  'manufacturer':raw.get('Hãng sản xuất'),'device_unit':raw.get('Đơn vị tính'),'device_quantity':1,
                  'commissioned_year':raw.get('Năm đưa vào sử dụng'),'managing_department_id':None,'using_department_id':None,
                  'source_managing_department':raw.get('Tên đơn vị quản lý'),'source_using_department':raw.get('Chọn đơn vị sử dụng'),
                  'device_location':raw.get('Vị trí thiết bị'),'responsible_person_id':None,
                  'source_responsible_person':raw.get('Họ tên người phụ trách'),'operating_condition':row['source_status'],
                  'notes':row['notes'],'source_ref':row['source_ref'],'formation_source':raw.get('Nguồn hình thành')}
            source={'batch_id':row['batch_id'],'sheet':'Nhap_thiet_bi','row':row['source_row'],'original_source_code':row['source_code'],'raw':raw,'flags':json.loads(row['flags_json'])}
            conn.execute('INSERT INTO registry_devices VALUES(?,?,?,?,?,?,?,?)',(row['id'],row['id'],internal_id('QR-LOCAL'),1,'DRAFT',js(data),js(source),now()))
            conn.execute('INSERT INTO registry_versions VALUES(?,?,?,?,?,?,?,?)',(row['id'],1,'DRAFT',js(data),fingerprint(data),'SIM-QUAN-TRI','Nhập dữ liệu nguồn; hai mã chưa xác minh độc lập',now()))
            if conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='registry_quantity_sources'").fetchone():
                # Later legacy imports also keep quantity evidence after the initial policy migration.
                from .quantity import assess_quantity,record_quantity
                quantity_key=next((k for k in ['device_quantity','Số lượng','quantity'] if k in raw),None)
                assessment=assess_quantity(raw.get(quantity_key) if quantity_key else None,quantity_key is not None,
                    {'origin':'LEGACY_SOURCE_AFTER_POLICY','batch_id':row['batch_id'],'sheet':'Nhap_thiet_bi','row':row['source_row'],'field':quantity_key})
                record_quantity(conn,row['id'],1,'LEGACY_SOURCE:'+row['batch_id']+':'+str(row['source_row']),assessment)
            added+=1
        # Financial values stay source references, including cached formulas and NULL.
        if not conn.execute("SELECT 1 FROM registry_meta WHERE key='finance_seed'").fetchone():
            by_code={json.loads(r['data_json']).get('asset_code'):r['device_id'] for r in conn.execute('SELECT * FROM registry_devices') if r['legacy_asset_id']}
            for row in conn.execute("SELECT * FROM source_rows WHERE sheet='Tai_chinh' AND row_number>=8 ORDER BY row_number"):
                values=json.loads(row['values_json'])
                if len(values)>1 and values[1] in by_code:
                    conn.execute('INSERT INTO registry_finance_sources VALUES(?,?,?,?,?,?)',(internal_id('FIN-SRC'),by_code[values[1]],row['batch_id'],row['row_number'],row['values_json'],row['cells_json']))
            conn.execute('INSERT INTO registry_meta VALUES(?,?)',('finance_seed','Source references only; no depreciation calculation or verified accounting values'))
        if added:
            audit(conn,'SIM-QUAN-TRI','REGISTRY_MIGRATION','REGISTRY',None,{'devices_added':added,'legacy_ids_preserved':True,'source_codes_independent':True,'all_initial_state':'DRAFT','real_authority':False})
        if conn.execute('PRAGMA user_version').fetchone()[0]<2:conn.execute('PRAGMA user_version=2')
    from .quantity import migrate_quantity
    quantity=migrate_quantity(db_path)
    return {'devices_added':added,'schema_version':3,'quantity_migration':quantity}


def current_using_department(c,data):
    """Resolve the current shared link; snapshots and free text are not assignments."""
    from .presentation import department_name
    return department_name(c,data.get('using_department_id'))
