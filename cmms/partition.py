"""Derive a source-only proposal. Never edit the source or grant an account."""
import hashlib
import json
import os
import sqlite3
import uuid
from pathlib import Path
from .db import connect, audit, js, verify_audit
from .registry_schema import fingerprint
from .service import Error

BASE_TABLES={'import_batches','source_rows','assets','asset_versions','catalog_records',
             'catalog_sources','catalog_versions','registry_meta','logbook_meta','storage_meta'}
DEVICE_TABLES={'registry_devices','registry_versions','registry_links','registry_finance_sources',
               'registry_quantity_sources','logbook_supplements','logbook_versions','logbook_entries',
               'reconciliation_items','source_confirmation_devices','certification_group_assignments'}
ARCHIVED_ONLY={'actors','audit','mutation_receipts','registry_imports'}

def derive_source_database(source,destination,source_sha,expected_count,archive):
    """This version rejects nonempty clinical/file tables rather than guessing ACLs.

    The archive is a verified complete SQLite snapshot, including the old audit
    chain and every excluded row. Linked logbook history is selected by device,
    never by whether the historical author was a simulation actor.
    """
    source=Path(source).resolve();destination=Path(destination).resolve();archive=Path(archive).resolve()
    if destination.exists() or destination in (source,archive):raise Error('Đích phải là tệp mới',409)
    if type(expected_count) is not int or expected_count<1:raise Error('Thiếu số hồ sơ nguồn')
    destination.parent.mkdir(parents=True,exist_ok=True)
    temporary=destination.with_name(destination.name+'.building-'+uuid.uuid4().hex)
    try:
        with connect(source) as c, connect(archive) as a:
            c.execute('PRAGMA query_only=ON');c.execute('BEGIN')
            a.execute('PRAGMA query_only=ON');a.execute('BEGIN')
            tables=[r[0] for r in c.execute("SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%' ORDER BY name")]
            # Verify row and schema identity; a filename or a prior receipt is insufficient.
            original={t:[tuple(r) for r in c.execute('SELECT * FROM "'+t+'" ORDER BY rowid')] for t in tables}
            archived={t:[tuple(r) for r in a.execute('SELECT * FROM "'+t+'" ORDER BY rowid')] for t in tables}
            if original!=archived:raise Error('Kho lưu trữ không khớp snapshot nguồn',409)
            original_audit=verify_audit(c)
            if not original_audit['valid'] or c.execute('PRAGMA foreign_key_check').fetchall():raise Error('Snapshot nguồn không hợp lệ',409)
            batch=c.execute('SELECT id FROM import_batches WHERE sha256=?',(source_sha,)).fetchone()
            if not batch:raise Error('Không có nguồn đã chỉ định',409)
            asset_ids={r[0] for r in c.execute('SELECT id FROM assets WHERE batch_id=?',(batch[0],))}
            selected={r['device_id'] for r in c.execute('SELECT * FROM registry_devices') if r['legacy_asset_id'] in asset_ids}
            if len(asset_ids)!=expected_count or len(selected)!=expected_count:raise Error('Số lượng hoặc ánh xạ nguồn không khớp',409)
            allowed=BASE_TABLES|DEVICE_TABLES|ARCHIVED_ONLY|{'reconciliation_runs','source_confirmations'}
            for table in tables:
                if table not in allowed and original[table]:
                    raise Error('Cần quyết định phân vùng hồ sơ hoặc tệp dùng chung: '+table,409)
            with connect(temporary) as out:
                # Create the existing schema without running initializers or simulation seeds.
                out.execute('PRAGMA foreign_keys=OFF')
                definitions=c.execute("SELECT type,name,sql FROM sqlite_master WHERE sql IS NOT NULL AND name NOT LIKE 'sqlite_%' ORDER BY CASE type WHEN 'table' THEN 0 WHEN 'index' THEN 1 ELSE 2 END,name").fetchall()
                for definition in definitions:
                    if definition['type']!='trigger':out.execute(definition['sql'])
                out.execute('BEGIN IMMEDIATE')
                counts={};preserved={}
                for table in tables:
                    if table in ARCHIVED_ONLY:rows=[]
                    else:
                        records=[dict(r) for r in c.execute('SELECT * FROM "'+table+'" ORDER BY rowid')]
                        rows=[]
                        for row in records:
                            keep=table in BASE_TABLES or table in ('reconciliation_runs','source_confirmations')
                            if table in DEVICE_TABLES:keep=row.get('device_id') in selected
                            if table in ('assets','asset_versions'):keep=row.get('id',row.get('asset_id')) in asset_ids
                            if table in ('source_rows','import_batches'):keep=row.get('batch_id',row.get('id'))==batch[0]
                            if table=='registry_meta' and ('demo' in row['key'] or 'SYNTHETIC' in row['value']):keep=False
                            if keep:rows.append(tuple(row.values()))
                    counts[table]=len(rows)
                    if rows:
                        out.executemany('INSERT INTO "'+table+'" VALUES('+','.join('?' for _ in rows[0])+')',rows)
                        preserved[table]=fingerprint(rows)
                manifest={'mode':'SOURCE_ONLY_PROPOSAL_NOT_ACTIVATED','source_sha256':source_sha,
                    'archive_sha256':hashlib.sha256(archive.read_bytes()).hexdigest(),
                    'archive_audit':original_audit,'source_row_digest':fingerprint(original),
                    'source_records':expected_count,'excluded_registry_records':len(original['registry_devices'])-len(selected),
                    'accounts_created':0,'clinical_rights_granted':0,'row_counts':counts,'preserved_table_digests':preserved,
                    'history_policy':'LINKED_DEVICE_ROWS_PRESERVED; COMPLETE_OLD_AUDIT_AND_EXCLUSIONS_IN_ARCHIVE'}
                out.execute('INSERT OR REPLACE INTO registry_meta VALUES(?,?)',('source_partition_manifest',js(manifest)))
                audit(out,'SYSTEM:PARTITION','SOURCE_PARTITION','REGISTRY',None,manifest)
                # Historical snapshots predate the quantity rule. Restore them verbatim,
                # then reinstall every original trigger for all subsequent writes.
                for definition in definitions:
                    if definition['type']=='trigger':out.execute(definition['sql'])
                if out.execute("SELECT 1 FROM registry_devices WHERE json_type(data_json,'$.device_quantity') IS NOT 'integer' OR json_extract(data_json,'$.device_quantity') IS NOT 1 LIMIT 1").fetchone():
                    raise Error('Số lượng hồ sơ hiện tại không hợp lệ',409)
                out.commit();out.execute('PRAGMA foreign_keys=ON')
                if out.execute('PRAGMA integrity_check').fetchone()[0]!='ok' or out.execute('PRAGMA foreign_key_check').fetchall():raise Error('Phân vùng không giữ được liên kết',409)
                for table,digest in preserved.items():
                    rows=[tuple(r) for r in out.execute('SELECT * FROM "'+table+'" ORDER BY rowid')]
                    if table=='registry_meta':rows=[r for r in rows if r[0]!='source_partition_manifest']
                    if fingerprint(rows)!=digest:raise Error('Không giữ nguyên lịch sử: '+table,409)
                if not verify_audit(out)['valid']:raise Error('Nhật ký DB mới không hợp lệ',409)
            os.replace(temporary,destination)
            return manifest
    except Exception:
        if temporary.exists():temporary.unlink()
        raise
