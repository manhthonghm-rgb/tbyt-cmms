import hashlib
import json
import sqlite3
from datetime import datetime, timezone
from pathlib import Path

SCHEMA = '''
PRAGMA foreign_keys=ON;
CREATE TABLE IF NOT EXISTS import_batches (
 id TEXT PRIMARY KEY, file_name TEXT NOT NULL, sha256 TEXT UNIQUE NOT NULL,
 imported_at TEXT NOT NULL, report_json TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS source_rows (
 batch_id TEXT REFERENCES import_batches(id), sheet TEXT, row_number INTEGER,
 values_json TEXT NOT NULL, cells_json TEXT NOT NULL,
 PRIMARY KEY(batch_id,sheet,row_number)
);
CREATE TABLE IF NOT EXISTS assets (
 id TEXT PRIMARY KEY, source_code TEXT UNIQUE NOT NULL, site TEXT NOT NULL,
 name TEXT NOT NULL, model TEXT, serial TEXT, source_department TEXT,
 source_status TEXT, source_ref TEXT, notes TEXT, flags_json TEXT NOT NULL,
 raw_json TEXT NOT NULL, batch_id TEXT REFERENCES import_batches(id), source_row INTEGER,
 pilot INTEGER NOT NULL DEFAULT 0, sim_state TEXT NOT NULL DEFAULT 'CHUA_DANH_GIA',
 revision INTEGER NOT NULL DEFAULT 1
);
CREATE TABLE IF NOT EXISTS asset_versions (
 asset_id TEXT REFERENCES assets(id), batch_id TEXT REFERENCES import_batches(id),
 snapshot_json TEXT NOT NULL, recorded_at TEXT NOT NULL, PRIMARY KEY(asset_id,batch_id)
);
CREATE TABLE IF NOT EXISTS requests (
 id TEXT PRIMARY KEY, asset_id TEXT REFERENCES assets(id), status TEXT NOT NULL,
 reporter_id TEXT NOT NULL, unit_label TEXT NOT NULL, symptom TEXT NOT NULL,
 impact TEXT NOT NULL, occurred_at TEXT NOT NULL, created_at TEXT NOT NULL,
 triage_json TEXT, initial_check_id TEXT, revision INTEGER NOT NULL DEFAULT 1
);
CREATE UNIQUE INDEX IF NOT EXISTS one_open_request ON requests(asset_id) WHERE status <> 'DONG';
CREATE TABLE IF NOT EXISTS work_orders (
 id TEXT PRIMARY KEY, request_id TEXT UNIQUE REFERENCES requests(id), asset_id TEXT REFERENCES assets(id),
 status TEXT NOT NULL, assigned_to TEXT NOT NULL, created_at TEXT NOT NULL,
 repair_json TEXT, repair_actor TEXT, repair_revision INTEGER NOT NULL DEFAULT 0,
 wait_json TEXT, previous_status TEXT, revision INTEGER NOT NULL DEFAULT 1
);
CREATE TABLE IF NOT EXISTS inspections (
 id TEXT PRIMARY KEY, wo_id TEXT REFERENCES work_orders(id), request_id TEXT REFERENCES requests(id),
 purpose TEXT NOT NULL, repair_revision INTEGER, result TEXT NOT NULL,
 checker_id TEXT NOT NULL, checklist_json TEXT NOT NULL, evidence TEXT NOT NULL,
 recorded_at TEXT NOT NULL, simulation INTEGER NOT NULL DEFAULT 1
);
CREATE TABLE IF NOT EXISTS releases (
 id TEXT PRIMARY KEY, wo_id TEXT REFERENCES work_orders(id), inspection_id TEXT REFERENCES inspections(id),
 decision TEXT NOT NULL, actor_id TEXT NOT NULL, authority_ref TEXT NOT NULL,
 rationale TEXT NOT NULL, recorded_at TEXT NOT NULL, simulation INTEGER NOT NULL DEFAULT 1
);
CREATE TABLE IF NOT EXISTS handovers (
 id TEXT PRIMARY KEY, wo_id TEXT REFERENCES work_orders(id), release_id TEXT REFERENCES releases(id),
 receiver_id TEXT NOT NULL, unit_label TEXT NOT NULL, notes TEXT NOT NULL, recorded_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS actors (
 id TEXT PRIMARY KEY, name TEXT NOT NULL, role TEXT NOT NULL, site TEXT,
 authority_ref TEXT, active INTEGER NOT NULL DEFAULT 1, simulation INTEGER NOT NULL DEFAULT 1
);
CREATE TABLE IF NOT EXISTS audit (
 seq INTEGER PRIMARY KEY AUTOINCREMENT, at TEXT NOT NULL, actor_id TEXT NOT NULL,
 action TEXT NOT NULL, entity_id TEXT NOT NULL, before_json TEXT, after_json TEXT,
 previous_hash TEXT NOT NULL, event_hash TEXT NOT NULL
);
CREATE TRIGGER IF NOT EXISTS audit_no_update BEFORE UPDATE ON audit BEGIN SELECT RAISE(ABORT,'audit is append only'); END;
CREATE TRIGGER IF NOT EXISTS audit_no_delete BEFORE DELETE ON audit BEGIN SELECT RAISE(ABORT,'audit is append only'); END;
'''

ACTORS = [
 ('SIM-BAO-CS1', 'Người báo hỏng CS1 · mô phỏng', 'reporter', 'CS1', None),
 ('SIM-BAO-CS2', 'Người báo hỏng CS2 · mô phỏng', 'reporter', 'CS2', None),
 ('SIM-DIEU-PHOI', 'Điều phối · mô phỏng', 'dispatcher', None, None),
 ('SIM-KTV-01', 'Kỹ thuật viên 01 · mô phỏng', 'technician', None, None),
 ('SIM-KTV-02', 'Kỹ thuật viên 02 · mô phỏng', 'technician', None, None),
 ('SIM-KIEM-TRA', 'Người kiểm tra · mô phỏng', 'inspector', None, None),
 ('SIM-DUYET', 'Người quyết định sử dụng · mô phỏng', 'releaser', None, 'PILOT-QUYEN-MO-PHONG-v1'),
 ('SIM-QUAN-TRI', 'Quản trị dữ liệu · mô phỏng', 'admin', None, None),
 ('SIM-XEM', 'Chỉ xem · mô phỏng', 'viewer', None, None),
]

def now():
    return datetime.now(timezone.utc).isoformat(timespec='seconds')

def js(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, default=str)

class Connection(sqlite3.Connection):
    def __exit__(self, exc_type, exc, tb):
        try:
            return super().__exit__(exc_type, exc, tb)
        finally:
            self.close()

def connect(path, *, check_same_thread=True):
    conn = sqlite3.connect(str(path), timeout=15, factory=Connection, check_same_thread=check_same_thread)
    conn.row_factory = sqlite3.Row
    conn.create_function('system_asset_writer',0,lambda:1)
    conn.execute('PRAGMA foreign_keys=ON')
    conn.execute('PRAGMA busy_timeout=15000')
    return conn

def initialize(path):
    Path(path).parent.mkdir(parents=True, exist_ok=True)
    with connect(path) as conn:
        conn.executescript(SCHEMA)
        conn.executemany('INSERT OR IGNORE INTO actors(id,name,role,site,authority_ref) VALUES(?,?,?,?,?)', ACTORS)

def audit(conn, actor, action, entity, before=None, after=None):
    # Reserve the writer before reading the head; standalone exports can audit concurrently.
    if not conn.in_transaction:conn.execute('BEGIN IMMEDIATE')
    row = conn.execute('SELECT event_hash FROM audit ORDER BY seq DESC LIMIT 1').fetchone()
    previous = row[0] if row else '0'*64
    at = now()
    before_json = js(before) if before is not None else None
    after_json = js(after) if after is not None else None
    payload = js([at, actor, action, entity, before_json, after_json, previous])
    digest = hashlib.sha256(payload.encode()).hexdigest()
    conn.execute('INSERT INTO audit(at,actor_id,action,entity_id,before_json,after_json,previous_hash,event_hash) VALUES(?,?,?,?,?,?,?,?)',
                 (at,actor,action,entity,before_json,after_json,previous,digest))

def verify_audit(conn):
    previous = '0'*64
    count = 0
    for row in conn.execute('SELECT * FROM audit ORDER BY seq'):
        digest = hashlib.sha256(js([row['at'],row['actor_id'],row['action'],row['entity_id'],row['before_json'],row['after_json'],previous]).encode()).hexdigest()
        if row['previous_hash'] != previous or row['event_hash'] != digest:
            raise ValueError('Chuỗi nhật ký bị thay đổi')
        previous = digest
        count += 1
    return {'events': count, 'head': previous, 'valid': True}
