"""Explicit proposed certification authority and person mapping, synthetic DB only."""
import json
from cmms.db import connect,js,audit,ACTORS
from cmms.certification import initialize_certification
from tests.department_fixtures import configure as configure_department

def configure(db):
    configure_department(db);initialize_certification(db)
    with connect(db) as c:
        c.execute('BEGIN IMMEDIATE')
        if c.execute("SELECT 1 FROM registry_meta WHERE key='integration_fixture_version'").fetchone():return
        for actor in c.execute('SELECT id FROM actors').fetchall():
            if actor['id'] in {a[0] for a in ACTORS}:
                c.execute('INSERT OR IGNORE INTO actor_identities VALUES(?,?,1)',(actor['id'],'QA-PERSON-'+actor['id']))
        for actor,extra in (('SIM-QUAN-TRI',{'cert_manage'}),('SIM-KIEM-TRA',{'cert_write','cert_confirm','files_write'})):
            for grant in c.execute('SELECT * FROM department_grants WHERE actor_id=?',(actor,)).fetchall():
                c.execute('UPDATE department_grants SET permissions_json=? WHERE id=?',(js(sorted(set(json.loads(grant['permissions_json']))|extra)),grant['id']))
        c.execute("UPDATE actors SET authority_ref='QA-CERT-AUTHORITY-v1' WHERE id='SIM-KIEM-TRA' AND authority_ref IS NULL")
        c.execute("INSERT INTO registry_meta VALUES('integration_fixture_version','INTEGRATION_TEST_V1')")
        audit(c,'SIM-QUAN-TRI','INTEGRATION_FIXTURE_MIGRATION','QA',None,{'mode':'KIỂM THỬ','person_mapping':'SYNTHETIC_UNIQUE_IDENTITIES','thresholds':'30/7 PROPOSED','real_authority':False})
