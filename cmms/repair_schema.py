"""Four-stage schema installed only in a marked synthetic test database."""
from .db import connect

SCHEMA = '''
CREATE TABLE IF NOT EXISTS repair_drafts (
 id TEXT PRIMARY KEY, actor_id TEXT NOT NULL, action TEXT NOT NULL, entity_id TEXT NOT NULL,
 asset_id TEXT REFERENCES assets(id), payload_json TEXT NOT NULL,
 revision INTEGER NOT NULL, event_seq INTEGER, confirmed INTEGER NOT NULL DEFAULT 0
);
CREATE UNIQUE INDEX IF NOT EXISTS one_open_repair_draft ON repair_drafts(actor_id,action,entity_id) WHERE confirmed=0;
CREATE TABLE IF NOT EXISTS repair_forms (
 id TEXT PRIMARY KEY, request_id TEXT REFERENCES requests(id), wo_id TEXT REFERENCES work_orders(id),
 stage TEXT NOT NULL, repair_revision INTEGER, actor_id TEXT NOT NULL, at TEXT NOT NULL,
 payload_json TEXT NOT NULL, event_seq INTEGER NOT NULL REFERENCES audit(seq),
 predecessor_id TEXT REFERENCES repair_forms(id), correction_reason TEXT
);
CREATE TABLE IF NOT EXISTS repair_form_files (
 form_id TEXT REFERENCES repair_forms(id), link_id TEXT REFERENCES registry_links(id),
 document_id TEXT REFERENCES asset_documents(id), version_id TEXT REFERENCES document_versions(id),
 PRIMARY KEY(form_id,version_id)
);
CREATE TABLE IF NOT EXISTS release_invalidations (
 release_id TEXT PRIMARY KEY REFERENCES releases(id), actor_id TEXT NOT NULL,
 reason TEXT NOT NULL, at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS repair_actor_roles (
 actor_id TEXT REFERENCES actors(id), role TEXT NOT NULL,
 PRIMARY KEY(actor_id,role)
);
'''

def initialize_repair(path):
    with connect(path) as conn:
        marker = conn.execute("SELECT value FROM registry_meta WHERE key='repair_demo_only'").fetchone()
        if not marker or marker[0] != 'SYNTHETIC_REPAIR_V1':
            raise ValueError('Four-stage schema requires a synthetic repair database; real database refused')
        conn.executescript(SCHEMA)
        for table in ('repair_forms', 'repair_form_files', 'release_invalidations'):
            for operation in ('UPDATE', 'DELETE'):
                conn.execute(f"CREATE TRIGGER IF NOT EXISTS {table}_no_{operation.lower()} BEFORE {operation} ON {table} BEGIN SELECT RAISE(ABORT,'confirmed repair records are append only'); END")
        for table in ('inspections','releases','handovers'):
            for operation in ('UPDATE','DELETE'):
                conn.execute(f"CREATE TRIGGER IF NOT EXISTS {table}_no_{operation.lower()} BEFORE {operation} ON {table} BEGIN SELECT RAISE(ABORT,'signed confirmations are append only'); END")
        columns = {r[1] for r in conn.execute('PRAGMA table_info(work_orders)')}
        if 'requirements_json' not in columns:
            conn.execute("ALTER TABLE work_orders ADD COLUMN requirements_json TEXT NOT NULL DEFAULT '[]'")
        if 'started_at' not in columns:conn.execute('ALTER TABLE work_orders ADD COLUMN started_at TEXT')
        conn.execute("INSERT OR REPLACE INTO registry_meta VALUES('repair_workflow_version','FOUR_STAGES_TEST_V1')")

def enabled(conn):
    return bool(conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='repair_forms'").fetchone())
