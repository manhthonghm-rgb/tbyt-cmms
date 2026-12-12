"""Repair legacy ArrayFormula provenance against the exact imported source bytes."""
import hashlib
import json
import re

from .backup import backup_database
from .db import audit, connect, js
from .importer import snapshot

LEGACY_ARRAY = re.compile(r'^<openpyxl\.worksheet\.formula\.ArrayFormula object at 0x[0-9a-fA-F]+>$')

def repair_array_formula_provenance(db_path, source_path, backup_dir, actor='SIM-QUAN-TRI'):
    raw, expected_rows, *_ = snapshot(source_path)
    sha = hashlib.sha256(raw).hexdigest()
    expected = {(s,r):(json.loads(js(v)),json.loads(js(c))) for s,r,v,c in expected_rows}
    with connect(db_path) as conn:
        account = conn.execute('SELECT * FROM actors WHERE id=?',(actor,)).fetchone()
        if not account or not account['active'] or not account['simulation'] or account['role']!='admin':
            raise ValueError('Cần quản trị dữ liệu mô phỏng đang hoạt động')
        batch = conn.execute('SELECT id FROM import_batches WHERE sha256=?',(sha,)).fetchone()
        if not batch:
            raise ValueError('Nguồn không trùng SHA-256 của batch đã nhập')
        batch_id = batch['id']
        rows = [dict(r) for r in conn.execute('SELECT * FROM source_rows WHERE batch_id=? ORDER BY sheet,row_number',(batch_id,))]
    if {(r['sheet'],r['row_number']) for r in rows}!=set(expected):
        raise ValueError('Số dòng staging khác nguồn; dừng sửa công thức')
    updates, cells_changed = [], []
    for row in rows:
        key = (row['sheet'],row['row_number'])
        values, cells = expected[key]
        if json.loads(row['values_json'])!=values:
            raise ValueError('Giá trị cache khác nguồn; dừng sửa công thức')
        current = json.loads(row['cells_json'])
        if set(current)!=set(cells):
            raise ValueError('Danh sách ô staging khác nguồn')
        repaired = dict(current)
        for column, info in cells.items():
            previous = current[column]
            if previous==info:
                continue
            formula = info['value']
            old_value = previous.get('value')
            if not (isinstance(formula,dict) and formula.get('kind')=='array'
                    and isinstance(old_value,str) and LEGACY_ARRAY.fullmatch(old_value)
                    and {**previous,'value':formula}==info):
                raise ValueError('Sai khác ngoài ArrayFormula cũ; dừng sửa công thức')
            repaired[column] = info
            cells_changed.append({'cell':f'{key[0]}!{column}{key[1]}','before':previous,'after':info})
        if repaired!=current:
            updates.append((js(repaired),batch_id,*key,row['cells_json']))
    if not updates:
        return {'status':'NO_OP','source_sha256':sha,'rows_verified':len(rows),'cells_repaired':0}
    backup = backup_database(db_path,backup_dir,actor)
    with connect(db_path) as conn:
        conn.execute('BEGIN IMMEDIATE')
        locked = [dict(r) for r in conn.execute('SELECT * FROM source_rows WHERE batch_id=? ORDER BY sheet,row_number',(batch_id,))]
        if locked!=rows:
            raise ValueError('Staging thay đổi sau sao lưu; dừng sửa công thức')
        for update in updates:
            changed = conn.execute('UPDATE source_rows SET cells_json=? WHERE batch_id=? AND sheet=? AND row_number=? AND cells_json=?',update)
            if changed.rowcount!=1:
                raise ValueError('Dòng staging không còn khớp bản kiểm tra')
        audit(conn,actor,'SUA_PROVENANCE_ARRAY_FORMULA',batch_id,
              {'cells':[{'cell':c['cell'],'info':c['before']} for c in cells_changed]},
              {'source_sha256':sha,'backup':backup['file'],'rows_verified':len(rows),
               'cells':[{'cell':c['cell'],'info':c['after']} for c in cells_changed]})
    return {'status':'REPAIRED','source_sha256':sha,'rows_verified':len(rows),
            'rows_repaired':len(updates),'cells_repaired':len(cells_changed),
            'coordinates':[c['cell'] for c in cells_changed],'backup':backup}
