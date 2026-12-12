"""Explicit additive metadata revisions; baseline objects and evidence stay immutable."""
import json
import sqlite3
from functools import lru_cache

from .contracts_migration import normalized
from .service import Error

KEY='inspection_object_profile_schema_version'
VERSION='1'
FIELDS=('name','code','site','department_id','group_id','model','serial','inspection_type')
SCHEMA='''
CREATE TABLE inspection_object_revisions (
 object_id TEXT NOT NULL REFERENCES inspection_objects(id),
 revision INTEGER NOT NULL CHECK(revision>0),
 data_json TEXT NOT NULL CHECK(json_valid(data_json)),
 reason TEXT NOT NULL CHECK(length(trim(reason))>0),
 actor_id TEXT NOT NULL, at TEXT NOT NULL,
 PRIMARY KEY(object_id,revision)
);
CREATE TRIGGER inspection_object_revisions_no_update BEFORE UPDATE ON inspection_object_revisions BEGIN SELECT RAISE(ABORT,'inspection object profiles are append only'); END;
CREATE TRIGGER inspection_object_revisions_no_delete BEFORE DELETE ON inspection_object_revisions BEGIN SELECT RAISE(ABORT,'inspection object profiles are append only'); END;
'''


@lru_cache(maxsize=1)
def expected():
    with sqlite3.connect(':memory:') as c:
        c.executescript(SCHEMA)
        return {r[0]:normalized(r[1]) for r in c.execute("SELECT name,sql FROM sqlite_master WHERE sql IS NOT NULL")}


def available(c):
    present=c.execute("SELECT 1 FROM sqlite_master WHERE name='inspection_object_revisions'").fetchone()
    version=c.execute('SELECT value FROM registry_meta WHERE key=?',(KEY,)).fetchone()
    if not present and not version:return False
    if not present or not version or version[0]!=VERSION:raise Error('Cấu trúc đính chính hồ sơ chưa được đối soát',409)
    actual={r[0]:normalized(r[1]) for r in c.execute("SELECT name,sql FROM sqlite_master WHERE tbl_name='inspection_object_revisions' AND sql IS NOT NULL")}
    if actual!=expected():raise Error('Cấu trúc lịch sử đính chính thiếu hoặc khác dự kiến',409)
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


def data(obj):
    return {field:obj.get(field) for field in FIELDS}


def project(c, obj):
    result={**dict(obj),'profile_revision':0,'profile_edit_available':available(c)}
    if result['profile_edit_available']:
        row=c.execute('SELECT revision,data_json FROM inspection_object_revisions WHERE object_id=? ORDER BY revision DESC LIMIT 1',(obj['id'],)).fetchone()
        if row:result.update(json.loads(row['data_json']),profile_revision=row['revision'])
    result['code_key']=result['code'].casefold() if result.get('code') else None
    return result


def history(c, obj):
    actor=c.execute('SELECT name FROM actors WHERE id=?',(obj['actor_id'],)).fetchone()
    result=[{'revision':0,'data':data(obj),'reason':'Thông tin khi tạo hồ sơ','actor_id':obj['actor_id'],'actor_name':(actor[0] if actor else None) or obj['actor_id'],'at':obj['at']}]
    if available(c):
        for row in c.execute('SELECT r.*,a.name AS actor_name FROM inspection_object_revisions r LEFT JOIN actors a ON a.id=r.actor_id WHERE r.object_id=? ORDER BY r.revision',(obj['id'],)):
            result.append({'revision':row['revision'],'data':json.loads(row['data_json']),'reason':row['reason'],'actor_id':row['actor_id'],'actor_name':row['actor_name'] or row['actor_id'],'at':row['at']})
    return result
