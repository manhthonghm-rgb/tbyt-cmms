"""One dossier represents one device; source amounts remain reconciliation evidence."""
import json
from collections import Counter
from decimal import Decimal, InvalidOperation
from pathlib import Path

from .db import audit, connect, js, now

POLICY='ONE_DEVICE_PER_DOSSIER_V1'
TABLE='''CREATE TABLE IF NOT EXISTS registry_quantity_sources(
 id TEXT PRIMARY KEY,device_id TEXT NOT NULL REFERENCES registry_devices(device_id),
 device_revision INTEGER NOT NULL,source_key TEXT NOT NULL,assessment_json TEXT NOT NULL,
 recorded_at TEXT NOT NULL,UNIQUE(device_id,source_key))'''
TRIGGERS=[
    '''CREATE TRIGGER IF NOT EXISTS quantity_source_no_update BEFORE UPDATE ON registry_quantity_sources
       BEGIN SELECT RAISE(ABORT,'quantity source evidence immutable'); END''',
    '''CREATE TRIGGER IF NOT EXISTS quantity_source_no_delete BEFORE DELETE ON registry_quantity_sources
       BEGIN SELECT RAISE(ABORT,'quantity source evidence immutable'); END''',
]
for table,operation in [('registry_devices','INSERT'),('registry_devices','UPDATE'),('registry_versions','INSERT')]:
    TRIGGERS.append(f'''CREATE TRIGGER IF NOT EXISTS quantity_one_{table}_{operation.lower()}
        BEFORE {operation} ON {table}
        WHEN json_type(NEW.data_json,'$.device_quantity') IS NOT 'integer'
          OR json_extract(NEW.data_json,'$.device_quantity') IS NOT 1
        BEGIN SELECT RAISE(ABORT,'device_quantity must be integer 1'); END''')

def canonical_quantity(value):
    # Missing fields may default to the explicit policy; explicit NULL/empty is invalid.
    if (type(value) is int and value==1) or (type(value) is str and value=='1'):
        return 1
    from .service import Error
    raise Error('Mỗi hồ sơ thiết bị phải có số lượng 1; không nhận NULL, 0, âm, số khác 1 hoặc chữ. Số lượng nguồn khác 1 chỉ nhập qua đối soát Excel.',422)

def assess_quantity(value,present,provenance=None):
    status='SOURCE_QUANTITY_MISSING'
    if present and value not in (None,''):
        try:
            if isinstance(value,bool):raise InvalidOperation()
            number=Decimal(str(value))
            if not number.is_finite() or number<=0:raise InvalidOperation()
            status='SOURCE_QUANTITY_ONE' if number==1 else 'SOURCE_QUANTITY_DIFFERENT'
        except (InvalidOperation,ValueError,TypeError):status='SOURCE_QUANTITY_INVALID'
    return {'policy':POLICY,'effective_quantity':1,'raw_present':bool(present),'raw_value':value,
            'status':status,'requires_reconciliation':status!='SOURCE_QUANTITY_ONE',
            'requires_ack':bool(present) and status!='SOURCE_QUANTITY_ONE',
            'provenance':provenance or {},'physical_verified':False,
            'split_devices':False,'financial_recalculation':False}

def quantity_records(conn,device_id):
    return [{'id':r['id'],'device_revision':r['device_revision'],'source_key':r['source_key'],
             'recorded_at':r['recorded_at'],**json.loads(r['assessment_json'])}
            for r in conn.execute('SELECT * FROM registry_quantity_sources WHERE device_id=? ORDER BY rowid DESC',(device_id,))]

def quantity_review(records):
    if records:return records[0]
    return {'policy':POLICY,'effective_quantity':1,'raw_present':False,'raw_value':None,
            'status':'MANUAL_POLICY_ONE','requires_reconciliation':False,'requires_ack':False,
            'physical_verified':False,'provenance':{'origin':'LOCAL_MANUAL_POLICY'},
            'split_devices':False,'financial_recalculation':False}


def record_quantity(conn,device_id,revision,key,assessment):
    from .registry_schema import internal_id
    conn.execute('INSERT OR IGNORE INTO registry_quantity_sources VALUES(?,?,?,?,?,?)',
                 (internal_id('QTY-SRC'),device_id,revision,key,js(assessment),now()))

def migrate_quantity(db_path):
    from .registry_schema import fingerprint
    with connect(db_path) as conn:
        marker=conn.execute("SELECT value FROM registry_meta WHERE key='quantity_policy'").fetchone()
        if marker:
            # Never hide corruption by normalizing on reads.
            bad=conn.execute("SELECT COUNT(*) FROM registry_devices WHERE json_type(data_json,'$.device_quantity') IS NOT 'integer' OR json_extract(data_json,'$.device_quantity') IS NOT 1").fetchone()[0]
            if bad:raise ValueError('Quantity policy invariant failed; restore/reconcile before starting')
            conn.execute('PRAGMA user_version=3')
            return {'policy':POLICY,'updated':0,'idempotent':True,'schema_version':3}
        count=conn.execute('SELECT COUNT(*) FROM registry_devices').fetchone()[0]
    backup=None
    if count:
        from .backup import backup_database
        backup=backup_database(db_path,Path(db_path).resolve().parent/'backups')
    with connect(db_path) as conn:
        conn.execute('BEGIN IMMEDIATE')
        conn.execute(TABLE)
        updated=0;statuses=Counter()
        for row in conn.execute('SELECT * FROM registry_devices ORDER BY rowid').fetchall():
            data=json.loads(row['data_json']);source=json.loads(row['source_json'])
            raw=source.get('raw') or {};keys=[k for k in ['device_quantity','Số lượng','quantity'] if k in raw]
            key=keys[0] if keys else None
            assessment=assess_quantity(raw.get(key) if key else None,bool(key),
                {k:source.get(k) for k in ['batch_id','sha256','file_name','sheet','row'] if source.get(k) is not None})
            assessment['provenance'].update({'origin':'MIGRATION_PRIMARY_SOURCE','field':key})
            previous=data.get('device_quantity');assessment['previous_record_quantity']=previous
            if previous not in (None,'',1,'1'):
                assessment['previous_quantity_requires_reconciliation']=True
            revision=row['revision']
            if type(previous) is not int or previous!=1:
                revision+=1;data['device_quantity']=1
                conn.execute('UPDATE registry_devices SET revision=?,data_json=? WHERE device_id=?',(revision,js(data),row['device_id']))
                conn.execute('INSERT INTO registry_versions VALUES(?,?,?,?,?,?,?,?)',
                    (row['device_id'],revision,row['state'],js(data),fingerprint(data),'SIM-QUAN-TRI','Áp dụng quyết định 02/10: mỗi hồ sơ số lượng 1; chưa xác minh hiện vật, không tính lại tài chính',now()))
                audit(conn,'SIM-QUAN-TRI','REGISTRY_QUANTITY_POLICY','REG-'+row['device_id'],
                      {'revision':row['revision'],'device_quantity':previous},
                      {'revision':revision,'device_quantity':1,'state':row['state'],'policy':POLICY,'physical_verified':False,'financial_recalculation':False})
                updated+=1
            record_quantity(conn,row['device_id'],revision,'MIGRATION:'+POLICY,assessment)
            statuses[assessment['status']]+=1
        for statement in TRIGGERS:conn.execute(statement)
        summary={'policy':POLICY,'effective_quantity':1,'updated':updated,'records':count,
                 'source_status_counts':dict(statuses),'physical_verified':False,'devices_split':0,
                 'financial_recalculation':False,'schema_version':3,'backup':backup}
        conn.execute('INSERT INTO registry_meta VALUES(?,?)',('quantity_policy',js(summary)))
        conn.execute('PRAGMA user_version=3')
        audit(conn,'SIM-QUAN-TRI','REGISTRY_QUANTITY_POLICY_COMPLETE','REGISTRY',None,summary)
    return summary
