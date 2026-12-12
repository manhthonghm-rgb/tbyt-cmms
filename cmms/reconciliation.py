"""Read source evidence; append review results without changing assets or approval."""
import hashlib
import json
from collections import Counter, defaultdict
from pathlib import Path

from .db import connect, js, now
from .importer import snapshot
from .registry import Registry, HEADERS, FIELDS
from .registry_schema import fingerprint
from .service import Error

SCHEMA = '''
CREATE TABLE IF NOT EXISTS reconciliation_runs(
 id TEXT PRIMARY KEY, input_hash TEXT NOT NULL UNIQUE, source_sha TEXT NOT NULL,
 manifest_json TEXT NOT NULL, summary_json TEXT NOT NULL, at TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS reconciliation_items(
 run_id TEXT NOT NULL REFERENCES reconciliation_runs(id), source_key TEXT NOT NULL,
 device_id TEXT REFERENCES registry_devices(device_id), device_revision INTEGER,
 device_hash TEXT, status TEXT NOT NULL CHECK(status IN ('RECONCILED','WAIT_CONFIRMATION')),
 result_json TEXT NOT NULL, PRIMARY KEY(run_id,source_key));
CREATE INDEX IF NOT EXISTS reconciliation_device ON reconciliation_items(device_id,run_id);
CREATE TABLE IF NOT EXISTS source_confirmations(
 id TEXT PRIMARY KEY,input_hash TEXT NOT NULL UNIQUE,source_sha TEXT NOT NULL,
 scope_count INTEGER NOT NULL,statements_json TEXT NOT NULL,scope_digest TEXT NOT NULL,at TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS source_confirmation_devices(
 confirmation_id TEXT NOT NULL REFERENCES source_confirmations(id),
 device_id TEXT NOT NULL REFERENCES registry_devices(device_id),revision INTEGER NOT NULL,
 device_hash TEXT NOT NULL,source_hash TEXT NOT NULL,PRIMARY KEY(confirmation_id,device_id));
'''

def initialize_reconciliation(path):
    with connect(path) as c:
        c.executescript('BEGIN IMMEDIATE;\n'+SCHEMA+'\n'+''.join(
            f"CREATE TRIGGER IF NOT EXISTS {table}_no_{op.lower()} BEFORE {op} ON {table} BEGIN SELECT RAISE(ABORT,'reconciliation history immutable'); END;\n"
            for table in ('reconciliation_runs','reconciliation_items','source_confirmations','source_confirmation_devices') for op in ('UPDATE','DELETE'))+'COMMIT;')

def confirmation_basis(c,device):
    if not c.execute("SELECT 1 FROM sqlite_master WHERE name='source_confirmations'").fetchone():return None
    row=c.execute('''SELECT f.* FROM source_confirmations f JOIN source_confirmation_devices d ON d.confirmation_id=f.id
      WHERE d.device_id=? AND d.revision=? AND d.device_hash=? AND d.source_hash=? ORDER BY f.at DESC,f.rowid DESC LIMIT 1''',
      (device['device_id'],device['revision'],fingerprint(json.loads(device['data_json'])),fingerprint(json.loads(device['source_json'])))).fetchone()
    return {'confirmation_id':row['id'],'source_sha256':row['source_sha'],'basis':'USER_BUSINESS_CONFIRMATION',
            'statements':json.loads(row['statements_json']),'independent_evidence_artifact_created':False} if row else None

def record_business_confirmation(db,report,statements):
    """Administrative CLI only. Exact authorized statements, no fabricated minutes."""
    if len(statements)!=2 or any(set(x)!= {'message_id','source_thread_id','at','verbatim','meaning'} for x in statements):
        raise Error('Cần đủ hai xác nhận có nguồn và nguyên văn')
    if {x['meaning'] for x in statements}!={'SOURCE_SCOPE_RECONCILED','INDEPENDENT_CODES_VERIFIED'}:raise Error('Sai phạm vi xác nhận')
    for x in statements:
        if any(not isinstance(v,str) or not v.strip() for v in x.values()):raise Error('Thiếu nguồn xác nhận')
    digest=fingerprint([report['manifest']['sha256'],report['registry_digest'],report['source_digest'],report['items'],statements])
    with connect(db) as c:
        c.execute('BEGIN IMMEDIATE')
        if registry_digest(c)!=report['registry_digest'] or source_digest(c)!=report['source_digest']:raise Error('Baseline đã đổi',409)
        if report['summary']['source_candidate_rows']!=report['summary']['expected_source_records'] or report['summary']['linked_target_records']!=report['summary']['expected_source_records']:
            raise Error('Phạm vi không khớp nguồn',409)
        for item in report['items']:
            if item['device_id']:
                device=c.execute('SELECT state FROM registry_devices WHERE device_id=?',(item['device_id'],)).fetchone()
                if not device:raise Error('Thiết bị đối soát không còn tồn tại',409)
                Registry._require_active(device)
        old=c.execute('SELECT id FROM source_confirmations WHERE input_hash=?',(digest,)).fetchone()
        if old:return {'confirmation_id':old[0],'replay':True}
        rid='CONFIRM-'+digest
        c.execute('INSERT INTO source_confirmations VALUES(?,?,?,?,?,?,?)',(rid,digest,report['manifest']['sha256'],len(report['items']),js(statements),report['registry_digest'],now()))
        for item in report['items']:
            if item['device_id']:
                row=c.execute('SELECT * FROM registry_devices WHERE device_id=?',(item['device_id'],)).fetchone()
                c.execute('INSERT INTO source_confirmation_devices VALUES(?,?,?,?,?)',(rid,row['device_id'],row['revision'],fingerprint(json.loads(row['data_json'])),fingerprint(json.loads(row['source_json']))))
        from .db import audit
        audit(c,'USER:CONFIRMATION_REFERENCE','SOURCE_BUSINESS_CONFIRMATION',rid,None,{'scope_count':len(report['items']),
             'source_sha256':report['manifest']['sha256'],'statements':statements,'independent_artifact_created':False,'clinical_authority_granted':False})
        return {'confirmation_id':rid,'replay':False}

def registry_digest(c):
    return fingerprint([tuple(x) for x in c.execute(
        'SELECT device_id,legacy_asset_id,revision,state,data_json,source_json,qr_token FROM registry_devices ORDER BY device_id')])

def source_digest(c):
    return fingerprint({table:[tuple(x) for x in c.execute(sql)] for table,sql in {
        'imports':'SELECT * FROM import_batches ORDER BY id',
        'rows':'SELECT * FROM source_rows ORDER BY batch_id,sheet,row_number',
        'assets':'SELECT id,batch_id,source_row,source_code,site,raw_json FROM assets ORDER BY id'
    }.items()})

def compare_cells(stored,current):
    """Old imports omitted number_format. Absence is a provenance gap, not tampering."""
    gaps=0
    if set(stored)!=set(current):return False,gaps
    for column,value in current.items():
        old=stored[column];value=dict(value)
        if 'number_format' not in old:
            value.pop('number_format',None);gaps+=1
        if old!=value:return False,gaps
    return True,gaps

def issue(code,field=None,severity='BLOCKER'):
    return {'code':code,'field':field,'severity':severity}

def reconcile_source(db, workbook, expected_count):
    if type(expected_count) is not int or expected_count<1:raise Error('Cần số hồ sơ mục tiêu đã chỉ định')
    raw_bytes,raw_rows,sheets,missing_cache,header,candidates,book=snapshot(workbook)
    try:
        source_sha=hashlib.sha256(raw_bytes).hexdigest()
        with connect(db) as c:
            c.execute('PRAGMA query_only=ON');c.execute('BEGIN')
            batch=c.execute('SELECT * FROM import_batches WHERE sha256=?',(source_sha,)).fetchone()
            source_assets=[dict(x) for x in c.execute('SELECT * FROM assets WHERE batch_id=? ORDER BY source_row',(batch['id'] if batch else '',))]
            devices=[dict(x) for x in c.execute('SELECT * FROM registry_devices ORDER BY device_id')]
            digest=registry_digest(c);evidence_digest=source_digest(c)
            by_row=defaultdict(list);by_asset=defaultdict(list)
            for a in source_assets:by_row[a['source_row']].append(a)
            for d in devices:by_asset[d['legacy_asset_id']].append(d)
            data_by_id={d['device_id']:json.loads(d['data_json']) for d in devices}
            codes=Counter(d.get('asset_code') for d in data_by_id.values() if isinstance(d.get('asset_code'),str) and d['asset_code'].strip())
            global_issues=[]
            if not batch:global_issues.append(issue('SOURCE_HASH_NOT_IN_IMPORT_MANIFEST'))
            if len(candidates)!=expected_count or len(source_assets)!=expected_count:global_issues.append(issue('SOURCE_COUNT_MISMATCH'))
            if c.execute('PRAGMA foreign_key_check').fetchall():global_issues.append(issue('BROKEN_FOREIGN_KEYS'))
            stored_rows={(x['sheet'],x['row_number']):x for x in c.execute('SELECT * FROM source_rows WHERE batch_id=?',(batch['id'] if batch else '',))}
            changed_evidence=[];format_gaps=0
            for sheet,row,values,cells in raw_rows:
                old=stored_rows.get((sheet,row))
                same,gaps=compare_cells(json.loads(old['cells_json']),json.loads(js(cells))) if old else (False,0)
                format_gaps+=gaps
                if old is None or json.loads(old['values_json'])!=json.loads(js(values)) or not same:
                    changed_evidence.append({'sheet':sheet,'row':row})
            if changed_evidence:global_issues.append(issue('SOURCE_SNAPSHOT_MISMATCH'))
            reg=Registry(db);items=[];linked_ids=set();matches=Counter();presentation=Counter()
            for row_number,values,cells in candidates:
                findings=list(global_issues);source_key='Nhap_thiet_bi!'+str(row_number)
                raw=json.loads(js(dict(zip(header,values))));assets=by_row[row_number]
                asset=assets[0] if len(assets)==1 else None
                if not asset:findings.append(issue('SOURCE_ROW_ASSET_MAPPING_MISSING_OR_AMBIGUOUS'))
                candidates_d=by_asset[asset['id']] if asset else []
                device=candidates_d[0] if len(candidates_d)==1 else None
                if not device:findings.append(issue('ASSET_DEVICE_MAPPING_MISSING_OR_AMBIGUOUS'))
                data=data_by_id[device['device_id']] if device else {}
                if device:
                    confirmed=confirmation_basis(c,device)
                    linked_ids.add(device['device_id']);origin=json.loads(device['source_json'])
                    if origin.get('batch_id')!=(batch['id'] if batch else None) or origin.get('sheet')!='Nhap_thiet_bi' or origin.get('row')!=row_number:
                        findings.append(issue('DEVICE_SOURCE_LOCATOR_MISMATCH'))
                    if asset and json.loads(asset['raw_json'])!=raw:findings.append(issue('LEGACY_RAW_SOURCE_MISMATCH'))
                    for label,field in HEADERS.items():
                        if label not in raw or field not in FIELDS or field in ('site','device_quantity'):continue
                        if field=='notes' and raw[label] is None and data.get(field)=='':
                            presentation[field]+=1
                            findings.append(issue('LEGACY_NULL_DISPLAYED_EMPTY',field,'INFO'))
                        elif data.get(field)!=raw[label]:findings.append(issue('SOURCE_FIELD_MISMATCH',field))
                        else:matches[field]+=1
                    if asset and data.get('site')!=asset['site']:findings.append(issue('SITE_MAPPING_MISMATCH','site'))
                    if codes[data.get('asset_code')]>1:findings.append(issue('DUPLICATE_ASSET_CODE','asset_code'))
                    for field in ('device_name','site','asset_code','bhxh_code'):
                        if not isinstance(data.get(field),str) or not data[field].strip():findings.append(issue('REQUIRED_FIELD_MISSING',field))
                    for field in ('asset_code','bhxh_code'):
                        if data.get(field+'_verified') is not True and not confirmed:findings.append(issue('CODE_VERIFICATION_PENDING',field))
                    if (not isinstance(data.get('verification_ref'),str) or not data['verification_ref'].strip()) and not confirmed:findings.append(issue('CODE_VERIFICATION_EVIDENCE_MISSING','verification_ref'))
                    try:reg._validate_data(c,{k:v for k,v in data.items() if k in FIELDS},current=data)
                    except Error:findings.append(issue('REGISTRY_FIELD_VALIDATION_PENDING'))
                    if origin.get('flags'):findings.append(issue('HISTORICAL_SOURCE_FLAGS_RETAINED' if confirmed else 'SOURCE_QUALITY_FLAGS_PENDING',severity='INFO' if confirmed else 'WARNING'))
                items.append({'source_key':source_key,'source_row':row_number,'device_id':device['device_id'] if device else None,
                    'device_revision':device['revision'] if device else None,'device_hash':fingerprint(data) if device else None,
                    'asset_code':data.get('asset_code'),'bhxh_code':data.get('bhxh_code'),'site':data.get('site'),
                    'business_confirmation':confirmed if device else None,
                    'status':'WAIT_CONFIRMATION' if any(x['severity']=='BLOCKER' for x in findings) else 'RECONCILED','findings':findings})
            extras=[{'device_id':d['device_id'],'revision':d['revision'],'state':d['state'],'reason':'OUTSIDE_DESIGNATED_SOURCE_SCOPE'} for d in devices if d['device_id'] not in linked_ids]
            counts=Counter(x['status'] for x in items);reasons=Counter(f['code'] for x in items for f in x['findings'])
            summary={'expected_source_records':expected_count,'source_candidate_rows':len(candidates),'source_assets':len(source_assets),
                'registry_total':len(devices),'linked_target_records':len(linked_ids),'reconciled':counts['RECONCILED'],
                'waiting_confirmation':counts['WAIT_CONFIRMATION'],'outside_scope_records':len(extras),'source_fields_exact':dict(matches),
                'source_evidence_rows_checked':len(raw_rows),'source_evidence_mismatches':len(changed_evidence),
                'legacy_cell_format_not_recorded':format_gaps,'legacy_presentation_mapping':dict(presentation),'finding_counts':dict(reasons),
                'global_issues':global_issues,'physical_device_count_verified':False,'operational_release':False,'actual_data_updates':0}
            manifest={'file_name':Path(workbook).name,'sha256':source_sha,'bytes':len(raw_bytes),'batch_id':batch['id'] if batch else None,
                'sheets':sheets,'missing_formula_cache_count':len(missing_cache),'source_clock':'UTC_AUDIT_TIMESTAMP_ONLY',
                'code_policy':'RAW_CODES_ASSET_UNIQUE_BHXH_SHARED_V1','required_fields_basis':'CURRENT_REGISTRY_AND_AGENTS; no inferred clinical requirements'}
            return {'schema_version':1,'as_of':now(),'registry_digest':digest,'source_digest':evidence_digest,'manifest':manifest,'summary':summary,'items':items,'outside_scope':extras,
                'changed_source_evidence':changed_evidence,'clinical_permission_unchanged':True}
    finally:book.close()

def record_reconciliation(db, report):
    payload_hash=fingerprint({k:v for k,v in report.items() if k!='as_of'})
    with connect(db) as c:
        c.execute('BEGIN IMMEDIATE')
        if registry_digest(c)!=report['registry_digest']:raise Error('Danh mục đổi sau đối soát; chạy lại trên snapshot mới',409)
        if source_digest(c)!=report['source_digest']:raise Error('Bằng chứng nguồn đã đổi sau đối soát',409)
        if report['summary'].get('operational_release') is not False or report.get('clinical_permission_unchanged') is not True:
            raise Error('Kết quả đối soát không cấp quyền sử dụng',409)
        reg=Registry(db)
        for item in report['items']:
            if item['device_id']:
                row=c.execute('SELECT * FROM registry_devices WHERE device_id=?',(item['device_id'],)).fetchone()
                if not row or row['revision']!=item['device_revision'] or fingerprint(json.loads(row['data_json']))!=item['device_hash']:
                    raise Error('Kết quả đối soát đã cũ',409)
                reg._require_active(row)
                data=json.loads(row['data_json'])
                blockers=(reg._problems(data) if not confirmation_basis(c,row) else type(data.get('device_quantity')) is not int or data['device_quantity']!=1) or any(f['severity']=='BLOCKER' for f in item['findings'])
                if item['status']=='RECONCILED' and (blockers or report['summary']['global_issues']):
                    raise Error('Chưa đủ bằng chứng để ghi đã đối soát',409)
            elif item['status']=='RECONCILED':raise Error('Thiếu định danh thiết bị',409)
        old=c.execute('SELECT id FROM reconciliation_runs WHERE input_hash=?',(payload_hash,)).fetchone()
        if old:return {'run_id':old['id'],'replay':True}
        rid='RECON-'+payload_hash
        c.execute('INSERT INTO reconciliation_runs VALUES(?,?,?,?,?,?)',(rid,payload_hash,report['manifest']['sha256'],js(report['manifest']),js(report['summary']),report['as_of']))
        c.executemany('INSERT INTO reconciliation_items VALUES(?,?,?,?,?,?,?)',[(rid,x['source_key'],x['device_id'],x['device_revision'],x['device_hash'],x['status'],js(x)) for x in report['items']])
        return {'run_id':rid,'replay':False}
