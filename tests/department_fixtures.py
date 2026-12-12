"""Explicit test policy and grants. Never operational hospital authority."""
import json
from cmms.db import connect, js, now
from cmms.department import initialize_department
from cmms.service import PERMISSIONS
from cmms.registry_schema import fingerprint

def configure(db):
    initialize_department(db)
    with connect(db) as c:
        c.execute('BEGIN IMMEDIATE')
        if c.execute("SELECT 1 FROM registry_meta WHERE key='department_policy'").fetchone():return
        c.execute("INSERT INTO registry_meta VALUES('department_policy',?)",(js({'mode':'KIỂM THỬ','timezone':'UTC','correction_approval':False,'ordinary_report_approval':False,'specialized_policy':'UNCONFIRMED'}),))
        for site in ('CS1','CS2'):
            dep='DEP-QA-'+site
            c.execute('INSERT INTO catalog_records VALUES(?,?,?,?,?,?,1,1)',(dep,'department','QA-'+site,'Khoa giả lập '+site+' · KIỂM THỬ',None,js({'source':'QA:repair'})))
            c.execute('INSERT INTO catalog_versions VALUES(?,?,?,?)',(dep,1,js({'source':'QA:repair'}),now()))
        for row in c.execute('SELECT * FROM registry_devices').fetchall():
            data=json.loads(row['data_json'])
            if not data.get('using_department_id'):data['using_department_id']='DEP-QA-'+data['site']
            if not data.get('device_location'):data['device_location']='Phòng giả lập '+data['site']
            if js(data)!=row['data_json']:
                revision=row['revision']+1
                c.execute('UPDATE registry_devices SET data_json=?,revision=?,recorded_at=? WHERE device_id=?',(js(data),revision,now(),row['device_id']))
                c.execute('INSERT INTO registry_versions VALUES(?,?,?,?,?,?,?,?)',(row['device_id'],revision,row['state'],js(data),fingerprint(data),'SIM-QUAN-TRI','Gắn khoa/vị trí fixture KIỂM THỬ; không sửa bản nguồn',now()))
        for actor in c.execute('SELECT * FROM actors').fetchall():
            permissions=set(PERMISSIONS[actor['role']])
            if actor['role']=='reporter':permissions.update({'department_update','department_receive','department_export'})
            if actor['role']=='dispatcher':permissions.update({'department_resolve','department_export'})
            if actor['role']=='admin':permissions.add('department_export')
            dep='DEP-QA-'+actor['site'] if actor['site'] else '*'
            c.execute('INSERT INTO department_grants VALUES(?,?,?,?,?,?,0)',('GRANT-QA-'+actor['id'],actor['id'],dep,js(sorted(permissions)),'2000-01-01T00:00:00+00:00',None))
