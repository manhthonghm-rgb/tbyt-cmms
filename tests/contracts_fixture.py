"""Invented operational-context records; nothing is copied from production."""
import io
from pathlib import Path

from cmms.auth import permissions_for
from cmms.contracts import Contracts, initialize_fixture
from cmms.db import connect, js, now
from cmms.logbook import Logbook
from cmms.registry_schema import fingerprint
from cmms.registry import Registry
from cmms.service import Service
from cmms.storage import Storage, StorageConfig
from tests.operational_fixtures import build, body, IDS


def fixture(root, many=0, with_file=True, content_only=False):
    root = Path(root)
    f = build(root, mock=True)
    if content_only:
        f['storage'] = Storage(f['db'], StorageConfig(tenant='clean-candidate', scanner_mode='content-only', compression_enabled=False))
        f['registry'] = Registry(f['db'], f['storage']); f['service'] = Service(f['db'], f['storage'])
    initialize_fixture(f['db'])
    f['contracts'] = Contracts(f['registry'])
    with connect(f['db']) as c:
        c.execute('INSERT INTO catalog_records VALUES(?,?,?,?,?,?,1,1)', ('QA-DEP-B', 'department', 'QA-B', 'QA Khoa B', None, '{}'))
        encoded = c.execute('SELECT password_hash FROM auth_users LIMIT 1').fetchone()[0]
        c.execute('INSERT INTO actors VALUES(?,?,?,?,?,1,0)', ('QA-VIEW-B', 'QA Khoa B chỉ tra cứu', 'reporter', None, None))
        c.execute('INSERT INTO auth_users VALUES(?,?,?,1,NULL,1)', ('QA-VIEW-B', 'qa-view-b', encoded))
        c.execute('INSERT INTO department_grants VALUES(?,?,?,?,?,?,0)', ('QA-GRANT-B', 'QA-VIEW-B', 'QA-DEP-B', js(['read', 'files_read', 'registry_export']), now(), None))
        c.execute('INSERT INTO auth_grant_details VALUES(?,?,?,?)', ('QA-GRANT-B', 'reporter', 'QA-SITE', 'QA ONLY'))
        c.execute("UPDATE actors SET name='QA VT-TBYT · dữ liệu giả' WHERE id=?", (f['admin'],))
    f['device_a'] = f['device_id']
    def add(name, dep, site, code=None):
        saved = f['registry'].save(f['admin'], body(data={'device_name': name, 'asset_code': code, 'using_department_id': dep, 'site': site, 'source_ref': 'QA invented only', 'serial_number': name + ' SN'}, reason='QA fixture'))
        return saved['device_id']
    f['device_b'] = add('QA Máy khoa B', 'QA-DEP-B', 'QA-SITE')
    f['device_c'] = add('QA Máy cơ sở 2', 'QA-DEP', 'QA-SITE-2','QA-PICKER-CS2-CODE')
    f['extra_devices'] = [add('QA Máy bổ sung ' + str(i).zfill(2), 'QA-DEP', 'QA-SITE') for i in range(many)]
    book = Logbook(f['db'], Path(__file__).resolve().parents[1], f['registry'])
    for did, value in ((f['device_a'], '2028-12-31'), (f['device_c'], 'Bảo hành theo hồ sơ cũ, chưa rõ mốc')):
        book.save(f['admin'], body(device_id=did, expected_device_revision=f['registry'].detail(f['admin'], did)['revision'], expected_revision=0,
                                  fields={'warranty_expires_at': value}, source_ref='QA nguồn Sổ cũ', reason='QA legacy'))
    if with_file:
        raw = b'QA SIGNED CONTRACT EXAMPLE; INVENTED ONLY; PRICE 123 VND\n' * 20
        f['document'] = f['registry'].upload_stream(f['admin'], body(file_name='qa-contract.txt', title='QA Hợp đồng giả', classification='FINANCIAL',
            metadata={'source_ref': 'QA only'}, devices=[{'device_id': f['device_a'], 'expected_revision': f['registry'].detail(f['admin'], f['device_a'])['revision']}]), io.BytesIO(raw), len(raw))
        f['storage'].drain()
    return f


def contract_payload(f, **changes):
    values = body(expected_revision=0, number='QA-HĐ-01/2026', signed_on='2026-10-01', supplier='QA Nhà cung cấp A', contact='QA liên hệ mẫu',
        common={'starts_on': '2026-10-10', 'expires_on': '2027-10-09', 'scope': 'Toàn máy theo điều khoản QA'},
        devices=[{'device_id': did, 'expected_revision': f['registry'].detail(f['admin'], did)['revision']} for did in (f['device_a'], f['device_b'], f['device_c'])],
        overrides={f['device_b']: {'expires_on': '2028-10-09', 'scope': 'QA ngoại lệ riêng máy B'}})
    values.update(changes)
    return values
