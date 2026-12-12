"""Read all source bytes and worksheets; only source asset code identifies an asset."""
import csv
import hashlib
import io
import json
import re
import uuid
from collections import Counter, defaultdict
from pathlib import Path

import openpyxl
from openpyxl.worksheet.formula import ArrayFormula
from .db import audit, connect, js, now

NAMESPACE = uuid.UUID('83691063-c654-4c90-aa95-9da6f925139d')

def text(value):
    return '' if value is None else str(value).strip()

def historical_identity_reviews(conn):
    reviews=[]
    for row in conn.execute('SELECT id,source_code,raw_json,batch_id,source_row FROM assets'):
        code=json.loads(row['raw_json']).get('Mã tài sản')
        if not isinstance(code,str) or code!=row['source_code']:
            reviews.append({'sheet':'Nhap_thiet_bi','row':row['source_row'],'batch_id':row['batch_id'],
                'device_id':row['id'],'raw_source_code':code,'historical_source_code':row['source_code'],
                'reason':'HISTORICAL_KEY_REQUIRES_REVIEW; current legacy keys inspected read-only; no rekey/migration'})
    return reviews

def provenance_value(value):
    # ArrayFormula is an object, so default=str would discard its expression.
    if isinstance(value, ArrayFormula):
        return {'kind':'array','text':value.text,'ref':value.ref}
    return value

def load_final(path):
    if not path or not Path(path).exists():
        return None
    # Exact connector-readable FINAL snapshot. Never join people by name.
    blocks = Path(path).read_text(encoding='utf-8').split('\f')
    if len(blocks) != 2:
        raise ValueError('FINAL không đủ hai danh sách')
    tables = [list(csv.reader(io.StringIO(b))) for b in blocks]
    units = [r[1:6] for r in tables[0] if len(r)>=6 and (r[1].isdigit() or r[3]=='Ban giám đốc')]
    people = [r[1:6] for r in tables[1] if len(r)>=6 and r[1].isdigit()]
    if len(units)!=49 or len(people)!=140:
        raise ValueError('FINAL không khớp 49 nhóm/đơn vị và 140 người')
    return {'units':units,'people':people,'sha256_readable_snapshot':hashlib.sha256(Path(path).read_bytes()).hexdigest()}

def snapshot(path):
    raw_bytes = Path(path).read_bytes()
    cache = openpyxl.load_workbook(io.BytesIO(raw_bytes), data_only=True, read_only=False)
    formula = openpyxl.load_workbook(io.BytesIO(raw_bytes), data_only=False, read_only=False)
    if 'Nhap_thiet_bi' not in cache.sheetnames:
        raise ValueError('Thiếu sheet Nhap_thiet_bi')
    raw_rows, sheets, missing_cache = [], [], []
    for sheet in cache:
        fs = formula[sheet.title]
        cached_rows = 0
        formula_cells = 0
        error_cells = []
        for idx, values in enumerate(sheet.iter_rows(values_only=True),1):
            cells = {}
            for cell in fs[idx]:
                if cell.value is not None or cell.comment or cell.hyperlink:
                    info = {'value':provenance_value(cell.value),'type':cell.data_type,'number_format':cell.number_format}
                    if cell.comment:
                        info['comment']={'author':cell.comment.author,'text':cell.comment.text}
                    if cell.hyperlink:
                        info['hyperlink']=cell.hyperlink.target or cell.hyperlink.location
                    cells[cell.column_letter]=info
                    if cell.data_type=='f':
                        formula_cells += 1
                        if values[cell.column-1] is None:
                            missing_cache.append(f'{sheet.title}!{cell.coordinate}')
                    if cell.data_type=='e':
                        error_cells.append(cell.coordinate)
            nonempty = any(v is not None for v in values)
            if nonempty:
                cached_rows += 1
            if nonempty or cells:
                raw_rows.append((sheet.title,idx,list(values),cells))
        sheets.append({'sheet':sheet.title,'max_row':sheet.max_row,'max_column':sheet.max_column,
                       'nonempty_cached_rows':cached_rows,'formula_cells':formula_cells,'error_cells':error_cells})
    header = [text(x) for x in next(cache['Nhap_thiet_bi'].iter_rows(min_row=7,max_row=7,values_only=True))]
    required = {2:'Mã tài sản',3:'Tên thiết bị',7:'Model',8:'Serial',28:'Nguồn đối chiếu dữ liệu',29:'Ghi chú thiếu hoặc sai khác'}
    if any(header[i]!=name for i,name in required.items()):
        raise ValueError('Cấu trúc cột khác bản đã kiểm tra; cần đối soát trước khi nhập')
    candidates = []
    for sheet,idx,values,cells in raw_rows:
        if sheet=='Nhap_thiet_bi' and idx>=8 and any(x not in (None,'') for x in values[1:]):
            candidates.append((idx,values,cells))
    return raw_bytes, raw_rows, sheets, missing_cache, header, candidates, cache

def choose_pilot(conn, size=24):
    if conn.execute('SELECT COUNT(*) FROM assets WHERE pilot=1').fetchone()[0]:
        return
    # 12 per site with varied device names; then fill distinct source rows.
    selected=[]
    for site in ['CS1','CS2']:
        rows = conn.execute('SELECT id,name FROM assets WHERE site=? ORDER BY source_row',(site,)).fetchall()
        seen=set()
        site_ids=[]
        for r in rows:
            key=r['name'].casefold()
            if key not in seen:
                site_ids.append(r['id'])
                seen.add(key)
            if len(site_ids)==size//2:
                break
        for r in rows:
            if len(site_ids)>=size//2:
                break
            if r['id'] not in site_ids:
                site_ids.append(r['id'])
        selected.extend(site_ids)
    conn.executemany('UPDATE assets SET pilot=1 WHERE id=?',[(x,) for x in selected])

def import_workbook(db_path, path, final_path=None, actor='SIM-QUAN-TRI'):
    path=Path(path)
    sha=hashlib.sha256(path.read_bytes()).hexdigest()
    with connect(db_path) as conn:
        found=conn.execute('SELECT * FROM import_batches WHERE sha256=?',(sha,)).fetchone()
        if found:
            return {**json.loads(found['report_json']),'duplicate_import':True,'new_assets':0,'updated_assets':0,'identity_reviews':historical_identity_reviews(conn)}
    raw_bytes,raw_rows,sheets,missing_cache,header,candidates,book=snapshot(path)
    batch_id='IMP-'+sha[:16]
    codes=Counter(v[2] for _,v,_ in candidates if isinstance(v[2],str) and v[2].strip())
    duplicate_codes={c:n for c,n in codes.items() if n>1}
    final=load_final(final_path)
    unit_values=[list(r) for r in book['DM_don_vi'].iter_rows(min_row=6,values_only=True) if r[2] not in (None,'')]
    person_values=[list(r) for r in book['DM_nhan_su'].iter_rows(min_row=6,values_only=True) if isinstance(r[0],(int,float)) and r[1]]
    canonical_units={tuple(text(x) for x in r[1:]) for r in final['units']} if final else set()
    canonical_people={tuple(text(x) for x in r[1:]) for r in final['people']} if final else set()
    added_people=[{'row':int(r[0])+5,'name':r[1],'title':r[2],'unit_code':r[3],'unit':r[4]} for r in person_values if tuple(text(x) for x in r[1:5]) not in canonical_people] if final else []
    unit_differences=[r[:5] for r in unit_values if tuple(text(x) for x in r[1:5]) not in canonical_units] if final else []
    report={'batch_id':batch_id,'file_name':path.name,'sha256':sha,'bytes':len(raw_bytes),'sheets':sheets,
            'source_rows_preserved':len(raw_rows),'asset_rows':len(candidates),'duplicate_codes':duplicate_codes,
            'missing_formula_cache_count':len(missing_cache),'missing_formula_cache_cells':missing_cache,
            'source_person_rows':len(person_values),'source_unit_group_count':len(unit_values),
            'person_comparison_basis':'So sánh dòng theo họ tên, chức danh, mã và tên đơn vị; không suy số cá nhân duy nhất.',
            'source_duplicate_name_groups':{k:v for k,v in Counter(text(r[1]) for r in person_values).items() if v>1},
            'final_duplicate_name_groups':{k:v for k,v in Counter(text(r[1]) for r in final['people']).items() if v>1} if final else None,
            'final_reference':{'units_and_group':len(final['units']),'people':len(final['people']),'sha256_readable_snapshot':final['sha256_readable_snapshot']} if final else None,
            'people_not_matching_final':added_people,'units_not_matching_final':unit_differences,
            'exceptions':[],'identity_reviews':[],'identity_policy':'EXACT_RAW_STRING; existing IDs/keys retained; historical normalized keys require review',
            'flag_counts':{},'site_counts':{},'source_validation_counts':{},
            'serial_verification':'Chưa xác minh độc lập nhãn máy; giữ nguyên giá trị và ghi chú nguồn.',
            'master_policy':'Danh mục người/đơn vị chỉ đối chiếu; không cấp quyền, không gộp người, không tự áp dụng mapping gợi ý.',
            'imported_at':now(),'duplicate_import':False,'new_assets':0,'updated_assets':0}
    flags_count=Counter()
    sites_count=Counter()
    source_states=Counter()
    with connect(db_path) as conn:
        conn.execute('BEGIN IMMEDIATE')
        # Recheck under writer lock, so concurrent imports are idempotent.
        found=conn.execute('SELECT report_json FROM import_batches WHERE sha256=?',(sha,)).fetchone()
        if found:
            return {**json.loads(found[0]),'duplicate_import':True,'new_assets':0,'updated_assets':0,'identity_reviews':historical_identity_reviews(conn)}
        conn.execute('INSERT INTO import_batches VALUES(?,?,?,?,?)',(batch_id,path.name,sha,now(),js(report)))
        conn.executemany('INSERT INTO source_rows VALUES(?,?,?,?,?)',[(batch_id,s,r,js(v),js(c)) for s,r,v,c in raw_rows])
        # Exact raw source evidence can identify an existing legacy record. Trim is
        # used only to detect unresolved historical collisions, never as identity.
        by_raw=defaultdict(list);historical_keys=defaultdict(list)
        for existing in conn.execute('SELECT * FROM assets').fetchall():
            original=json.loads(existing['raw_json']).get('Mã tài sản')
            if isinstance(original,str):by_raw[original].append(existing)
            if not isinstance(original,str) or original!=existing['source_code']:
                historical_keys[text(existing['source_code'])].append(existing)
        for idx,values,cells in candidates:
            code=values[2]
            site='CS2' if 'cơ sở 2' in text(values[1]).casefold() else ('CS1' if 'cơ sở 1' in text(values[1]).casefold() else None)
            flags=['CHUA_XAC_MINH_DOC_LAP','TRACH_NHIEM_NGUON_CHUA_CAP_QUYEN']
            notes=text(values[29])
            if not text(values[7]):flags.append('THIEU_MODEL')
            if not text(values[8]):flags.append('THIEU_SERIAL')
            if 'serial' in notes.casefold() and any(s in notes.casefold() for s in ['công thức','bhxh','suy']):flags.append('SERIAL_SUY_DIEN')
            if '<CHỜ QUYẾT ĐỊNH>' in notes or not text(values[16]):flags.append('ANH_XA_CHO_QUYET_DINH')
            if not text(values[31]):flags.append('THIEU_KHOA_NGUON')
            if text(values[6]).casefold()=='test/giờ':flags.append('DVT_CONG_SUAT_KHONG_PHAI_SO_MAY')
            source_states[text(values[0])] += 1
            raw=dict(zip(header,values))
            if not isinstance(code,str) or not code.strip() or not text(values[3]) or not site or code in duplicate_codes:
                code_reason=('CODE_NOT_TEXT' if code is not None and not isinstance(code,str) else
                             'MISSING_CODE' if not isinstance(code,str) or not code.strip() else
                             'DUPLICATE_RAW_CODE' if code in duplicate_codes else 'MISSING_NAME_OR_SITE')
                report['exceptions'].append({'sheet':'Nhap_thiet_bi','row':idx,'code':code,'code_reason':code_reason,'reason':'Thiếu mã/tên/cơ sở, mã không phải chuỗi hoặc mã trùng; giữ staging, không đoán/tạo/gộp thiết bị.'})
                continue
            matches=by_raw.get(code,[])
            exact_key=conn.execute('SELECT * FROM assets WHERE source_code=?',(code,)).fetchone()
            prior=matches[0] if len(matches)==1 else None
            reason=None
            if len(matches)>1:reason='AMBIGUOUS_RAW_CODE_REQUIRES_REVIEW'
            elif exact_key and (not prior or exact_key['id']!=prior['id']):reason='LEGACY_SOURCE_KEY_COLLISION_REQUIRES_REVIEW'
            elif not prior and historical_keys.get(text(code)):reason='LEGACY_NORMALIZED_CODE_REQUIRES_REVIEW'
            asset_id=prior['id'] if prior else 'AST-'+str(uuid.uuid5(NAMESPACE,code))
            if not prior and conn.execute('SELECT 1 FROM assets WHERE id=?',(asset_id,)).fetchone():reason='DERIVED_ID_COLLISION_REQUIRES_REVIEW'
            if reason:
                report['exceptions'].append({'sheet':'Nhap_thiet_bi','row':idx,'code':code,'code_reason':reason,'reason':'Định danh legacy cần đối soát; giữ staging, không ghép bằng mã đã chuẩn hóa hoặc cấp lại ID.'})
                continue
            if prior and prior['source_code']!=code:
                report['identity_reviews'].append({'sheet':'Nhap_thiet_bi','row':idx,'device_id':prior['id'],'raw_source_code':code,'historical_source_code':prior['source_code'],
                    'reason':'HISTORICAL_NORMALIZED_KEY_RETAINED; matched exact stored raw evidence; no rekey/migration'})
                flags.append('KHOA_LEGACY_CHUAN_HOA_CAN_DOI_SOAT')
            if prior and prior['site']!=site:
                report['exceptions'].append({'sheet':'Nhap_thiet_bi','row':idx,'code':code,'reason':'Mã đổi cơ sở; chờ đối soát định danh, không ghi đè.'})
                continue
            values_db=(asset_id,code,site,text(values[3]),values[7],values[8],values[31],values[24],values[28],notes,js(flags),js(raw),batch_id,idx)
            if prior:
                conn.execute('UPDATE assets SET name=?,model=?,serial=?,source_department=?,source_status=?,source_ref=?,notes=?,flags_json=?,raw_json=?,batch_id=?,source_row=?,revision=revision+1 WHERE id=?',
                             (*values_db[3:],asset_id))
                report['updated_assets']+=1
                audit(conn,actor,'CAP_NHAT_NGUON',asset_id,dict(prior),raw)
            else:
                conn.execute('INSERT INTO assets(id,source_code,site,name,model,serial,source_department,source_status,source_ref,notes,flags_json,raw_json,batch_id,source_row) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)',values_db)
                report['new_assets']+=1
            conn.execute('INSERT INTO asset_versions VALUES(?,?,?,?)',(asset_id,batch_id,js(raw),now()))
            flags_count.update(flags)
            sites_count[site]+=1
        choose_pilot(conn)
        report['flag_counts']=dict(flags_count)
        report['site_counts']=dict(sites_count)
        report['source_validation_counts']=dict(source_states)
        report['catalog_count']=conn.execute('SELECT COUNT(*) FROM assets').fetchone()[0]
        report['pilot_count']=conn.execute('SELECT COUNT(*) FROM assets WHERE pilot=1').fetchone()[0]
        report['pilot_manifest']=[dict(r) for r in conn.execute('SELECT id,source_code,site,name,source_row FROM assets WHERE pilot=1 ORDER BY site,source_row')]
        conn.execute('UPDATE import_batches SET report_json=? WHERE id=?',(js(report),batch_id))
        audit(conn,actor,'NHAP_NGUON',batch_id,None,{k:report[k] for k in ['sha256','bytes','asset_rows','new_assets','updated_assets','pilot_count']})
    return report
