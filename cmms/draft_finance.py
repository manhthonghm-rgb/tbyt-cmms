"""Private, unconfirmed Excel evidence; never an accounting input."""
import json
import io
import posixpath
import zipfile
from decimal import Decimal, InvalidOperation
from xml.etree import ElementTree as ET

from . import asset_finance
from .db import js
from .importer import provenance_value
from .registry_schema import internal_id
from .service import Error

POLICY = 'DRAFT_EXCEL_FINANCE_V1'
FIELDS = ('original_cost', 'accumulated_depreciation', 'remaining_value', 'as_of_year')
HEADERS = dict(zip(('Nguyên giá', 'Giá trị khấu hao', 'Giá trị còn lại', 'Năm chốt tính'), FIELDS))
HEADERS.update({'Khấu hao': 'accumulated_depreciation'})
HEADERS.update({'Khấu hao lũy kế': 'accumulated_depreciation', 'Năm chốt': 'as_of_year'})


def header(value):
    if not isinstance(value,str):return value
    token=value.strip().casefold()
    aliases={k.casefold():v for k,v in HEADERS.items()} | {k:k for k in FIELDS}
    if token in aliases:return aliases[token]
    if token.startswith(('finance_','accounting_')) or token in ('status','confirmed','source_cache_used'):
        return token
    return value


def metadata(cell):
    out = dict(value=provenance_value(cell.value), type=cell.data_type, number_format=cell.number_format)
    if cell.comment:out['comment'] = dict(author=cell.comment.author, text=cell.comment.text)
    if cell.hyperlink:out['hyperlink'] = cell.hyperlink.target or cell.hyperlink.location
    return out


def workbook_values(content, sheet_name):
    """Read literal numeric XML/cache presence; openpyxl fills empty linked cells
    with the hyperlink URL, including formulas without cached results.
    """
    ns={'s':'http://schemas.openxmlformats.org/spreadsheetml/2006/main'}
    with zipfile.ZipFile(io.BytesIO(content)) as archive:
        book=ET.fromstring(archive.read('xl/workbook.xml'))
        rid=next(s.attrib['{http://schemas.openxmlformats.org/officeDocument/2006/relationships}id']
                 for s in book.findall('s:sheets/s:sheet',ns) if s.attrib['name']==sheet_name)
        links=ET.fromstring(archive.read('xl/_rels/workbook.xml.rels'))
        target=next(r.attrib['Target'] for r in links if r.attrib['Id']==rid)
        path=target.lstrip('/') if target.startswith('/') else posixpath.normpath('xl/'+target)
        tree=ET.fromstring(archive.read(path));values={}
        for cell in tree.findall('.//s:sheetData/s:row/s:c',ns):
            value=cell.find('s:v',ns);formula=cell.find('s:f',ns)
            if formula is not None and (value is None or value.text is None):
                values[cell.attrib['r']]=None
            elif cell.attrib.get('t','n')=='n' and value is not None and value.text is not None:
                values[cell.attrib['r']]=value.text
            elif cell.attrib.get('t','n')=='n' and (value is None or value.text is None):
                values[cell.attrib['r']]=None
        return values


def parse(sheet, cached, row, header, sha, name, xml_values):
    fields = {}
    for key in FIELDS:
        present = key in header
        cell = sheet.cell(row, header.index(key)+1) if present else None
        value = xml_values.get(cell.coordinate,cached.cell(row, cell.column).value) if present else None
        cache_value = value
        source = metadata(cell) if cell else None
        if cell and cell.data_type!='f' and cell.coordinate in xml_values:
            source['value']=xml_values[cell.coordinate]
        state = 'MISSING'
        normalized = None
        if value not in (None, ''):
            try:
                if key == 'as_of_year':
                    # Numeric year cells are represented by their exact XML text.
                    if cell.coordinate in xml_values:
                        number=Decimal(value)
                        if not number.is_finite() or not 1000<=number<=9999 or number!=number.to_integral_value():raise Error('INVALID_YEAR',422)
                        value=int(number)
                    normalized = asset_finance.year(value)
                else:
                    # Excel numeric cells are floats; Decimal consumes their string,
                    # never binary float arithmetic. Exact large values need Text.
                    candidate = str(value) if type(value) in (int, float) else value
                    if cell.coordinate in xml_values:
                        number=Decimal(value)
                        if not number.is_finite() or number<0 or number.adjusted()>23 or number.as_tuple().exponent < -12:
                            raise Error('INVALID_MONEY_RANGE',422)
                        candidate=format(number,'f')
                    normalized = format(asset_finance.money(candidate), 'f')
                state = 'SOURCE_VALUE_UNCONFIRMED'
            except (Error, InvalidOperation, ValueError, OverflowError):
                state = 'INVALID_INPUT'
        fields[key] = dict(present=present, cell=cell.coordinate if cell else None,
                           source=source, cache=provenance_value(cache_value),
                           value=normalized, status=state,
                           missing_formula_cache=bool(cell and cell.data_type == 'f' and value is None))
    return dict(policy=POLICY, status='UNCONFIRMED', accounting_basis_confirmed=False,
                accounting_approved=False, source=dict(sha256=sha, file_name=name, sheet=sheet.title, row=row),
                fields=fields)


def reconcile(source, commissioned_year):
    fields = source['fields']
    if any(fields[k]['status'] == 'INVALID_INPUT' for k in ('original_cost', 'as_of_year')):
        return dict(status='INVALID_INPUT', accumulated_depreciation=None, remaining_value=None,
                    accounting_approved=False)
    if fields['as_of_year']['value'] is None:
        return dict(status='INSUFFICIENT_DATA', accumulated_depreciation=None, remaining_value=None,
                    accounting_approved=False)
    try:
        result = asset_finance.calculate(fields['original_cost']['value'], commissioned_year,
                                         fields['as_of_year']['value'])
    except Error:
        return dict(status='INVALID_INPUT', accumulated_depreciation=None, remaining_value=None,
                    accounting_approved=False)
    result['differences'] = [key for key in ('accumulated_depreciation', 'remaining_value')
                             if fields[key]['value'] is not None and result[key] is not None
                             and Decimal(fields[key]['value']) != Decimal(result[key])]
    return result


def is_draft(values):
    return (isinstance(values, dict) and values.get('policy') == POLICY
            and values.get('status') == 'UNCONFIRMED'
            and values.get('accounting_basis_confirmed') is False
            and values.get('accounting_approved') is False)


def persist(conn, device_id, revision, batch_id, number, source):
    values = dict(source, device_revision=revision)
    conn.execute('INSERT INTO registry_finance_sources VALUES(?,?,?,?,?,?)',
                 (internal_id('FIN-SRC'), device_id, batch_id, number, js(values),
                  js({k: field['source'] for k, field in source['fields'].items()})))


def project(conn, device):
    out = []
    for row in conn.execute('SELECT * FROM registry_finance_sources WHERE device_id=?', (device['device_id'],)):
        values = json.loads(row['values_json'])
        item = dict(id=row['id'], batch_id=row['batch_id'], sheet='Tai_chinh', row=row['source_row'],
                    values=values, cells=json.loads(row['cells_json']), verification='UNCONFIRMED_SOURCE_CACHE')
        if is_draft(values):
            item.update(sheet=values['source']['sheet'], status='UNCONFIRMED',
                        current_reconciliation=reconcile(values, device['data'].get('commissioned_year')),
                        commissioned_year_changed=values.get('commissioned_year') != device['data'].get('commissioned_year'))
        out.append(item)
    return out
