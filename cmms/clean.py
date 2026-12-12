"""Create a new schema-only candidate. Never read or reset an existing database."""
import os,uuid
from pathlib import Path
from . import db,registry_schema,quantity,logbook,storage,repair_schema,department,certification,maintenance,reconciliation

METADATA_TABLES={'registry_meta','logbook_meta','storage_meta'}
def empty_report(path):
    with db.connect(path) as c:
        c.execute('PRAGMA query_only=ON')
        tables=[r[0] for r in c.execute("SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%' ORDER BY name")]
        counts={t:c.execute('SELECT COUNT(*) FROM "'+t+'"').fetchone()[0] for t in tables}
        return {'tables':len(tables),'business_rows':sum(n for t,n in counts.items() if t not in METADATA_TABLES),
                'counts':counts,'integrity':c.execute('PRAGMA integrity_check').fetchone()[0],
                'foreign_key_errors':len(c.execute('PRAGMA foreign_key_check').fetchall()),
                'schema_version':c.execute('PRAGMA user_version').fetchone()[0]}

def create_empty(path,tenant='clean-candidate',operational=False):
    path=Path(path).resolve()
    if path.exists():raise ValueError('Existing destination refused; no reset or overwrite')
    config=storage.StorageConfig(tenant=tenant)
    path.parent.mkdir(parents=True,exist_ok=True)
    temporary=path.with_name(path.name+'.building-'+uuid.uuid4().hex)
    modules=(registry_schema,logbook,storage,repair_schema,certification,maintenance,reconciliation)
    append_only=('repair_forms','repair_form_files','release_invalidations','inspections','releases','handovers',
                 'certification_records','certification_confirmations','certification_monitoring',
                 'maintenance_revisions','maintenance_readings','reconciliation_runs','reconciliation_items',
                 'source_confirmations','source_confirmation_devices')
    try:
        with db.connect(temporary) as c:
            # Reuse definitions, without seed/import/audit-producing initializers.
            script=db.SCHEMA.replace('occurred_at TEXT NOT NULL','occurred_at TEXT')
            script+='\n'.join(m.SCHEMA for m in modules)
            script+='\n'+quantity.TABLE+';\n'+';\n'.join(quantity.TRIGGERS)+';\n'
            script+=';\n'.join(department.SCHEMA)+';\n'
            if operational:
                from .auth import SCHEMA as AUTH_SCHEMA
                script+='\n'+AUTH_SCHEMA
                script=script.replace('simulation INTEGER NOT NULL DEFAULT 1','simulation INTEGER NOT NULL DEFAULT 0')
                script=script.replace("state='CONFIRMED_SIM'","state IN ('CONFIRMED_SIM','CONFIRMED')")
            script+=''.join(f"CREATE TRIGGER {table}_no_{op.lower()} BEFORE {op} ON {table} BEGIN SELECT RAISE(ABORT,'history is append only'); END;\n" for table in append_only for op in ('UPDATE','DELETE'))
            c.executescript('BEGIN IMMEDIATE;\n'+script+'\nCOMMIT;')
            if operational:c.execute('DROP INDEX IF EXISTS one_open_request')
            c.execute("ALTER TABLE work_orders ADD COLUMN requirements_json TEXT NOT NULL DEFAULT '[]'")
            c.execute('ALTER TABLE work_orders ADD COLUMN started_at TEXT')
            c.execute("INSERT INTO registry_meta VALUES('clean_candidate_schema','1')")
            if operational:
                from .auth import MODE
                c.execute("INSERT INTO registry_meta VALUES('runtime_mode',?)",(MODE,))
            c.execute("INSERT INTO registry_meta VALUES('quantity_policy',?)",(quantity.POLICY,))
            c.execute("INSERT INTO logbook_meta VALUES('schema','1')")
            c.executemany('INSERT INTO storage_meta VALUES(?,?)',[('tenant',config.tenant),('schema','1')])
            c.execute('PRAGMA user_version=3')
        report=empty_report(temporary)
        if report['business_rows'] or report['integrity']!='ok' or report['foreign_key_errors']:raise ValueError('Empty schema verification failed')
        # Windows rename refuses an existing target; Unix needs link for the same guarantee.
        if os.name=='nt':os.rename(temporary,path)
        else:os.link(temporary,path)
        return report
    finally:
        if temporary.exists():temporary.unlink()
