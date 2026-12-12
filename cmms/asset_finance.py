"""Versioned accounting inputs, isolated from public device data and source caches."""
import json
import re
from datetime import datetime, timedelta, timezone
from decimal import Decimal, localcontext
from pathlib import Path

from .db import audit, connect, js, now
from .service import Error

FORMULA = 'STRAIGHT_LINE_12_5_CALENDAR_YEARS_V1'
SCHEMA_OBJECTS = {
    'registry_accounting_versions': ('table', '''CREATE TABLE IF NOT EXISTS registry_accounting_versions(
 device_id TEXT NOT NULL REFERENCES registry_devices(device_id), revision INTEGER NOT NULL,
 device_revision INTEGER NOT NULL, input_json TEXT NOT NULL, actor_id TEXT NOT NULL,
 reason TEXT NOT NULL, recorded_at TEXT NOT NULL, PRIMARY KEY(device_id,revision))'''),
    'accounting_no_update': ('trigger', '''CREATE TRIGGER IF NOT EXISTS accounting_no_update BEFORE UPDATE ON registry_accounting_versions
 BEGIN SELECT RAISE(ABORT,'accounting input history immutable'); END'''),
    'accounting_no_delete': ('trigger', '''CREATE TRIGGER IF NOT EXISTS accounting_no_delete BEFORE DELETE ON registry_accounting_versions
 BEGIN SELECT RAISE(ABORT,'accounting input history immutable'); END'''),
}
SCHEMA = ';\n'.join(ddl for _, ddl in SCHEMA_OBJECTS.values()) + ';\n'
INPUT_FIELDS = {'original_cost', 'currency', 'value_scope', 'source_ref', 'accounting_basis_confirmed'}
EXPORT_FIELDS = ('finance_original_cost','finance_currency','finance_value_scope','finance_source_ref',
                 'finance_input_status','finance_input_revision','finance_start_year','finance_as_of_year',
                 'finance_elapsed_years','finance_rate','finance_method','finance_calculation_status',
                 'finance_accumulated_depreciation','finance_remaining_value')


def _normalized_ddl(sql):
    # SQLite removes IF NOT EXISTS when storing DDL; accept whitespace/case only.
    sql = re.sub(r'\bIF\s+NOT\s+EXISTS\b', '', sql or '', flags=re.I)
    return re.sub(r'\s+', ' ', sql).strip().rstrip(';').casefold()


def schema_status(c):
    objects = {row['name']: row for row in c.execute(
        'SELECT type,name,tbl_name,sql FROM sqlite_master WHERE name IN (?,?,?)', tuple(SCHEMA_OBJECTS))}
    if not objects:
        return 'ABSENT'
    for name, (kind, ddl) in SCHEMA_OBJECTS.items():
        actual = objects.get(name)
        if (actual is None or actual['type'] != kind or actual['tbl_name'] != 'registry_accounting_versions'
                or _normalized_ddl(actual['sql']) != _normalized_ddl(ddl)):
            return 'INVALID'
    return 'READY'


def available(c):
    return schema_status(c) == 'READY'


def current_year(instant=None):
    return (instant or datetime.now(timezone.utc)).astimezone(timezone(timedelta(hours=7))).year


def year(value):
    if type(value) is int and 1000 <= value <= 9999:
        return value
    if type(value) is str and re.fullmatch(r'[1-9][0-9]{3}', value):
        return int(value)
    raise Error('Năm phải là số nguyên bốn chữ số', 422)


def as_of(value=None):
    return current_year() if value is None or value == '' else year(value)


def money(value):
    # Decimal strings preserve cents and large VND values across JSON/Excel.
    if type(value) not in (str, int) or not re.fullmatch(r'[0-9]{1,24}(?:\.[0-9]{1,12})?', str(value)):
        raise Error('Nguyên giá cần số thập phân không âm, không dấu phân cách hoặc số mũ', 422)
    return Decimal(str(value))


def calculate(original_cost, start_year, as_of_year):
    closing = year(as_of_year)
    cost = None if original_cost is None else money(original_cost)
    start = None if start_year is None else year(start_year)
    if start is not None and closing < start:
        raise Error('Năm chốt không được trước năm đưa vào sử dụng', 422)
    result = dict(method=FORMULA, rate='0.125', start_year=start, as_of_year=closing,
                  elapsed_years=None if start is None else closing-start,
                  accumulated_depreciation=None, remaining_value=None,
                  status='INSUFFICIENT_DATA', accounting_approved=False,
                  rounding='EXACT_DECIMAL_NO_ROUNDING', period='ACCUMULATED_CALENDAR_YEARS')
    if cost is None or start is None:
        return result
    with localcontext() as context:
        context.prec = 64
        accumulated = cost * Decimal('0.125') * min(closing-start, 8)
        remaining = cost-accumulated
    result.update(status='CALCULATED', accumulated_depreciation=format(accumulated, 'f'),
                  remaining_value=format(remaining, 'f'))
    return result


def can_read(c, actor, data):
    if 'finance_read' not in actor['permissions']:
        return False
    from .department import scope_device
    try:
        scope_device(c, actor, data, 'finance_read')
        return True
    except Error:
        return False


def require_access(registry, c, actor, device, write=False):
    registry.cmms.actor(c, actor['id'], 'finance_read')
    from .department import scope_device
    scope_device(c, actor, device['data'], 'finance_read')
    if write:
        registry.cmms.actor(c, actor['id'], 'asset_edit')
        scope_device(c, actor, device['data'], 'asset_edit')


def project(c, actor, device, closing=None, history=False):
    if not can_read(c, actor, device['data']):
        return None
    closing = as_of(closing)
    schema = schema_status(c)
    ready = schema == 'READY'
    records = c.execute('SELECT * FROM registry_accounting_versions WHERE device_id=? ORDER BY revision DESC',
                        (device['device_id'],)).fetchall() if ready else []
    values = json.loads(records[0]['input_json']) if records else None
    cost = values.get('original_cost') if values else None
    try:
        calculation = calculate(cost, device['data'].get('commissioned_year'), closing)
    except Error as error:
        calculation = dict(status='INVALID_INPUT', message=str(error), method=FORMULA, rate='0.125',
                           start_year=device['data'].get('commissioned_year'), as_of_year=closing,
                           accumulated_depreciation=None, remaining_value=None, accounting_approved=False)
    from .department import scope_device
    editable = ready and device['state'] != 'CANCELLED' and 'asset_edit' in actor['permissions']
    if editable:
        try: scope_device(c, actor, device['data'], 'asset_edit')
        except Error: editable = False
    out = dict(available=ready, schema_status=schema, can_edit=editable, revision=records[0]['revision'] if records else 0,
               input=values, calculation=calculation, source_cache_used=False)
    if history:
        out['versions'] = [{k: row[k] for k in ('revision','device_revision','actor_id','reason','recorded_at')} |
                           {'input': json.loads(row['input_json'])} for row in records]
    return out


def export_values(projection):
    if projection is None:
        return {}
    p = projection['input'] or {}; calculation = projection['calculation']
    return dict(zip(EXPORT_FIELDS, (p.get('original_cost'),p.get('currency'),p.get('value_scope'),p.get('source_ref'),
        p.get('status','MISSING'),projection['revision'],calculation.get('start_year'),calculation['as_of_year'],
        calculation.get('elapsed_years'),calculation['rate'],calculation['method'],calculation['status'],
        calculation['accumulated_depreciation'],calculation['remaining_value'])))


def save(registry, actor_id, payload):
    def guard(c, actor):
        require_access(registry, c, actor, registry._device(c, actor, payload.get('device_id')), write=True)
    def change(c, actor):
        device = registry._device(c, actor, payload.get('device_id'))
        guard(c, actor)
        if not available(c):
            raise Error('Cấu trúc tài chính chưa đầy đủ hoặc không tương thích; cần kiểm tra migration và sao lưu trước khi nhập nguyên giá', 503)
        if type(payload.get('expected_revision')) is not int or payload['expected_revision'] != device['revision']:
            raise Error('Hồ sơ đã đổi; tải lại trước khi sửa nguyên giá', 409)
        previous = c.execute('SELECT MAX(revision) FROM registry_accounting_versions WHERE device_id=?', (device['device_id'],)).fetchone()[0] or 0
        if type(payload.get('finance_revision')) is not int or payload['finance_revision'] != previous:
            raise Error('Nguyên giá đã đổi; tải lại trước khi lưu', 409)
        values = payload.get('input')
        if not isinstance(values, dict) or set(values) != INPUT_FIELDS:
            raise Error('Trường nguyên giá không hợp lệ', 422)
        values = dict(values)
        if type(values['accounting_basis_confirmed']) is not bool:
            raise Error('Xác nhận căn cứ phải là boolean', 422)
        for key in ('currency','value_scope','source_ref'):
            if values[key] is not None and (not isinstance(values[key], str) or len(values[key]) > 2000):
                raise Error('Thông tin căn cứ nguyên giá không hợp lệ', 422)
        if values['original_cost'] is not None:
            values['original_cost'] = format(money(values['original_cost']), 'f')
            if values['accounting_basis_confirmed'] is not True or not (values['source_ref'] or '').strip():
                raise Error('Cần căn cứ kế toán và xác nhận riêng cho nguyên giá; không dùng cache chưa xác nhận', 422)
            if not re.fullmatch('[A-Z]{3}', values['currency'] or '') or values['value_scope'] not in ('SOURCE_LINE','PER_DEVICE'):
                raise Error('Cần tiền tệ và phạm vi giá trị rõ ràng', 422)
        elif values['accounting_basis_confirmed']:
            raise Error('Không xác nhận nguyên giá đang thiếu', 422)
        reason = payload.get('reason')
        if not isinstance(reason,str) or not reason.strip() or len(reason)>2000:
            raise Error('Cần lý do sửa và căn cứ',422)
        values['status'] = 'USER_CONFIRMED_ACCOUNTING_BASIS' if values['original_cost'] is not None else 'MISSING'
        values['accounting_approval'] = 'NOT_RECORDED'
        values['calculation_convention'] = dict(method=FORMULA,rate='0.125',year_basis='COMMISSIONED_YEAR',
                                               period='ACCUMULATED_CALENDAR_YEARS',rounding='EXACT_DECIMAL_NO_ROUNDING')
        c.execute('INSERT INTO registry_accounting_versions VALUES(?,?,?,?,?,?,?)',
                  (device['device_id'],previous+1,device['revision'],js(values),actor_id,reason,now()))
        # Generic audit and mutation receipts contain identifiers only, never money/source metadata.
        result = dict(device_id=device['device_id'],finance_revision=previous+1)
        audit(c,actor_id,'REGISTRY_ACCOUNTING_INPUT','FINANCE-'+device['device_id'],{'revision':previous},result)
        return result
    return registry._write(actor_id,'asset_edit','ACCOUNTING_INPUT',payload,change,receipt_guard=guard)


def migrate(db_path, backup_dir, actor_id=None):
    """Explicit operator action only; application reads never migrate existing DBs."""
    db_path = Path(db_path).resolve()
    if not db_path.is_file():
        raise ValueError('Existing database required')
    with connect(db_path) as c:
        status = schema_status(c)
        if status == 'READY':
            return {'changed':False}
        if status != 'ABSENT':
            raise ValueError('Accounting schema incomplete or incompatible; reviewed repair migration with fresh backup required')
        if not c.execute("SELECT 1 FROM sqlite_master WHERE name='registry_devices'").fetchone():
            raise ValueError('Registry schema required')
    from .backup import backup_database
    backup = backup_database(db_path,Path(backup_dir).resolve(),actor=actor_id or 'SIM-QUAN-TRI')
    with connect(db_path) as c:
        c.execute('BEGIN IMMEDIATE')
        # Recheck under the write lock after backup; never repair partial DDL silently.
        status = schema_status(c)
        if status == 'READY':
            return {'changed':False, 'backup':backup}
        if status != 'ABSENT':
            raise ValueError('Accounting schema changed during backup; reviewed repair required')
        for _, ddl in SCHEMA_OBJECTS.values():
            c.execute(ddl)
        if not available(c):
            raise ValueError('Accounting schema verification failed; migration rolled back')
    return {'changed':True,'backup':backup,'business_data_changed':False}


if __name__ == '__main__':
    import argparse
    parser=argparse.ArgumentParser(description='Explicit accounting schema migration; fresh backup required')
    parser.add_argument('--db',required=True);parser.add_argument('--backup-dir',required=True)
    parser.add_argument('--actor',help='Existing authorized backup actor required for operational databases')
    args=parser.parse_args()
    print(json.dumps(migrate(args.db,args.backup_dir,args.actor),ensure_ascii=False))
