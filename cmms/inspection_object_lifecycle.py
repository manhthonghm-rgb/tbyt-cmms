"""Explicit, append-only endings and replacements; original evidence never changes."""
import sqlite3
from functools import lru_cache

from .contracts_migration import normalized
from .service import Error

KEY='inspection_object_lifecycle_schema_version'
VERSION='1'
SCHEMA='''
CREATE TABLE inspection_object_lifecycle (
 id TEXT PRIMARY KEY, object_id TEXT NOT NULL REFERENCES inspection_objects(id),
 revision INTEGER NOT NULL CHECK(revision>0),
 kind TEXT NOT NULL CHECK(kind IN ('END_LINK','REPLACE_DOCUMENT')),
 event_id TEXT NOT NULL UNIQUE REFERENCES inspection_object_events(id),
 replacement_event_id TEXT UNIQUE REFERENCES inspection_object_events(id),
 reason TEXT NOT NULL CHECK(length(trim(reason))>0), ended_on TEXT,
 actor_id TEXT NOT NULL, at TEXT NOT NULL,
 UNIQUE(object_id,revision),
 CHECK((kind='END_LINK' AND replacement_event_id IS NULL AND ended_on IS NOT NULL)
    OR (kind='REPLACE_DOCUMENT' AND replacement_event_id IS NOT NULL AND ended_on IS NULL))
);
CREATE TRIGGER inspection_object_lifecycle_no_update BEFORE UPDATE ON inspection_object_lifecycle BEGIN SELECT RAISE(ABORT,'inspection object lifecycle is append only'); END;
CREATE TRIGGER inspection_object_lifecycle_no_delete BEFORE DELETE ON inspection_object_lifecycle BEGIN SELECT RAISE(ABORT,'inspection object lifecycle is append only'); END;
'''


@lru_cache(maxsize=1)
def expected():
    with sqlite3.connect(':memory:') as c:
        c.executescript(SCHEMA)
        return {r[0]:normalized(r[1]) for r in c.execute("SELECT name,sql FROM sqlite_master WHERE sql IS NOT NULL")}


def available(c):
    present=c.execute("SELECT 1 FROM sqlite_master WHERE name='inspection_object_lifecycle'").fetchone()
    version=c.execute('SELECT value FROM registry_meta WHERE key=?',(KEY,)).fetchone()
    if not present and not version:return False
    if not present or not version or version[0]!=VERSION:raise Error('Cấu trúc thay thế / kết thúc liên kết chưa được đối soát',409)
    actual={r[0]:normalized(r[1]) for r in c.execute("SELECT name,sql FROM sqlite_master WHERE tbl_name='inspection_object_lifecycle' AND sql IS NOT NULL")}
    if actual!=expected():raise Error('Cấu trúc lịch sử thay thế / kết thúc thiếu hoặc khác dự kiến',409)
    return True


def install(c):
    if available(c):return {'status':'ALREADY_APPLIED','schema_version':VERSION}
    statement=''
    for line in SCHEMA.splitlines():
        statement+=line+'\n'
        if sqlite3.complete_statement(statement):c.execute(statement);statement=''
    c.execute('INSERT INTO registry_meta VALUES(?,?)',(KEY,VERSION))
    available(c)
    return {'status':'APPLIED','schema_version':VERSION}


def history(c,object_id):
    if not available(c):return []
    return [dict(row) for row in c.execute('''SELECT l.*,a.name AS actor_name FROM inspection_object_lifecycle l
        LEFT JOIN actors a ON a.id=l.actor_id WHERE l.object_id=? ORDER BY l.revision''',(object_id,))]


def revision(c,object_id):
    if not available(c):return 0
    return c.execute('SELECT COALESCE(MAX(revision),0) FROM inspection_object_lifecycle WHERE object_id=?',(object_id,)).fetchone()[0]


def ended(c):
    if not available(c):return set()
    return {row[0] for row in c.execute("SELECT event_id FROM inspection_object_lifecycle WHERE kind='END_LINK'")}
