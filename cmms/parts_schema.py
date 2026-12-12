"""Additive storage for confirmed positions and replacement history."""
import os
import re
import sqlite3

from .contracts_migration import normalized
from .service import Error


VERSION = '3'
KEY = 'parts_schema_version'

SCHEMA_V1 = '''
CREATE TABLE parts_catalog (
    id TEXT PRIMARY KEY, code TEXT NOT NULL COLLATE NOCASE UNIQUE,
    name TEXT NOT NULL, kind TEXT NOT NULL CHECK(kind IN ('LINH_KIEN','PHU_KIEN')),
    unit TEXT NOT NULL, manufacturer TEXT, part_number TEXT,
    code_key TEXT NOT NULL UNIQUE, product_key TEXT UNIQUE
);
CREATE TABLE part_positions (
    id TEXT PRIMARY KEY, device_id TEXT NOT NULL REFERENCES registry_devices(device_id),
    part_id TEXT NOT NULL REFERENCES parts_catalog(id),
    position TEXT NOT NULL, position_key TEXT NOT NULL,
    cycle_months INTEGER NOT NULL CHECK(cycle_months>0),
    installed_on TEXT NOT NULL, equipment_json TEXT NOT NULL,
    document_id TEXT NOT NULL REFERENCES asset_documents(id),
    version_id TEXT NOT NULL REFERENCES document_versions(id),
    source_location TEXT NOT NULL, actor_id TEXT NOT NULL REFERENCES actors(id),
    created_at TEXT NOT NULL, basis_revision INTEGER NOT NULL DEFAULT 1 CHECK(basis_revision>0),
    UNIQUE(device_id,position_key)
);
CREATE INDEX part_positions_part ON part_positions(part_id,device_id);
CREATE TABLE part_replacements (
    position_id TEXT NOT NULL REFERENCES part_positions(id),
    revision INTEGER NOT NULL CHECK(revision>0),
    event_revision INTEGER NOT NULL CHECK(event_revision>0 AND event_revision<=revision),
    action TEXT NOT NULL CHECK(action IN ('REPLACED','CORRECTED','VOIDED')),
    replaced_on TEXT NOT NULL,
    source_ref TEXT NOT NULL, source_key TEXT NOT NULL,
    reason TEXT,
    actor_id TEXT NOT NULL REFERENCES actors(id), recorded_at TEXT NOT NULL,
    PRIMARY KEY(position_id,revision),
    CHECK((action='REPLACED' AND event_revision=revision AND reason IS NULL) OR
          (action IN ('CORRECTED','VOIDED') AND event_revision<revision AND reason IS NOT NULL))
);
CREATE UNIQUE INDEX part_replacements_source ON part_replacements(position_id,source_key)
WHERE action='REPLACED';
CREATE INDEX part_replacements_event ON part_replacements(position_id,event_revision,revision);
CREATE TRIGGER part_replacements_no_update BEFORE UPDATE ON part_replacements
BEGIN SELECT RAISE(ABORT,'replacement history is append only'); END;
CREATE TRIGGER part_replacements_no_delete BEFORE DELETE ON part_replacements
BEGIN SELECT RAISE(ABORT,'replacement history is append only'); END;
'''


CYCLE_COLUMN = ("cycle_months INTEGER CHECK(cycle_months IS NULL OR "
                "(typeof(cycle_months)='integer' AND cycle_months BETWEEN 1 AND 1200))")
APPLICATION_SCHEMA = '''
CREATE TABLE part_applications (
    part_id TEXT NOT NULL REFERENCES parts_catalog(id),
    manufacturer_key TEXT NOT NULL, model_key TEXT NOT NULL,
    manufacturer TEXT NOT NULL, model TEXT NOT NULL,
    PRIMARY KEY(part_id,manufacturer_key,model_key)
);
CREATE INDEX part_applications_equipment ON part_applications(manufacturer_key,model_key,part_id);
'''
# Use SQLite's stored form of an added column for both fresh and upgraded databases.
SCHEMA_V2 = SCHEMA_V1.replace('product_key TEXT UNIQUE\n);', 'product_key TEXT UNIQUE\n, '+CYCLE_COLUMN+');') + APPLICATION_SCHEMA
SCHEMA = SCHEMA_V2.replace(CYCLE_COLUMN+');', CYCLE_COLUMN+', deleted_at TEXT);',1)


def definitions(schema=SCHEMA):
    pending = ''
    found = {}
    for line in schema.splitlines():
        pending += line + '\n'
        if sqlite3.complete_statement(pending):
            statement = pending.strip()
            name = re.match(r'CREATE (?:UNIQUE )?(?:TABLE|INDEX|TRIGGER) (\w+)',statement)[1]
            found[name] = statement
            pending = ''
    return found


def enabled(conn):
    row = conn.execute('SELECT value FROM registry_meta WHERE key=?',(KEY,)).fetchone()
    return bool(row and row[0]==VERSION)


def available(conn):
    return os.environ.get('CMMS_PARTS_RELEASE_HOLD') != '1' and enabled(conn)


def require_available(conn):
    if not available(conn):
        raise Error('Phân hệ linh kiện chưa sẵn sàng',409)


def install(conn):
    """Verify or install exactly this schema inside the caller's write transaction."""
    if not conn.in_transaction:
        raise RuntimeError('A transaction is required for parts schema installation')
    expected = definitions()
    names = ','.join('?' for _ in expected)
    actual = {r['name']:r['sql'] for r in conn.execute(
        'SELECT name,sql FROM sqlite_master WHERE name IN ('+names+')',list(expected))}
    version = conn.execute('SELECT value FROM registry_meta WHERE key=?',(KEY,)).fetchone()
    if not actual and not version:
        for statement in expected.values():
            conn.execute(statement)
        conn.execute('INSERT INTO registry_meta VALUES(?,?)',(KEY,VERSION))
        return True
    installed = version[0] if version else None
    recorded = {'1':definitions(SCHEMA_V1),'2':definitions(SCHEMA_V2),VERSION:expected}.get(installed)
    if (recorded is None or actual.keys()!=recorded.keys()
            or any(normalized(actual[name])!=normalized(statement) for name,statement in recorded.items())):
        raise Error('Schema linh kiện thiếu hoặc khác phiên bản đã xác nhận',409)
    if installed==VERSION:
        return False
    if installed=='1':
        conn.execute('ALTER TABLE parts_catalog ADD COLUMN '+CYCLE_COLUMN)
        for statement in definitions(APPLICATION_SCHEMA).values():
            conn.execute(statement)
    conn.execute('ALTER TABLE parts_catalog ADD COLUMN deleted_at TEXT')
    conn.execute('UPDATE registry_meta SET value=? WHERE key=?',(VERSION,KEY))
    return True
