"""Inspection QA with real account authentication; all identities and records are synthetic."""
import json
from cmms.db import connect,js
from cmms.inspection_objects import InspectionObjects,initialize_inspection_objects
from cmms.registry import Registry
from cmms.storage import Storage,StorageConfig
from tests.operational_fixtures import build,policies,body,IDS,PASSWORD

def build_inspection(root,*,mock=False,scanner=None):
    f=build(root,mock=mock);policies(f)
    if scanner is not None:
        f['storage']=Storage(f['db'],StorageConfig(tenant='clean-candidate'),scanner)
        f['registry']=Registry(f['db'],f['storage'])
    initialize_inspection_objects(f['db'],operational_trial=True)
    with connect(f['db']) as c:
        c.execute("UPDATE auth_grant_details SET site='CS1' WHERE role<>'policy_approver'")
        c.execute("UPDATE auth_grant_details SET site='CS2' WHERE role='reporter'")
        c.execute("UPDATE catalog_records SET data_json=? WHERE id='QA-DEP'",(js({'name':'QA TEMP DEPARTMENT','site':'CS1'}),))
        c.execute("INSERT INTO department_grants SELECT 'QA-ADMIN-INSPECTOR',?,department_id,permissions_json,valid_from,valid_to,0 FROM department_grants WHERE actor_id=?",(f['admin'],IDS['inspector']))
        c.execute("INSERT INTO auth_grant_details VALUES('QA-ADMIN-INSPECTOR','inspector','CS1','QA TEMP AUTHORITY')")
    f['devices']={}
    for name,group in [('Máy X quang di động','radiation'),('Máy thở','medical'),('Máy điện tim','measuring'),('Nồi hấp','safety')]:
        value=f['registry'].save(f['admin'],body(data={'device_name':name,'site':'CS1','using_department_id':'QA-DEP','asset_code':'QA-'+group,'model':'QA ONLY','serial_number':'QA-'+group},reason='QA ONLY',inspection_type=name,inspection_basis='QA explicit catalogue choice only'))
        f['devices'][group]=value['device_id']
    f['objects']=InspectionObjects(f['registry'])
    return f

def room_payload(**extra):
    return body(kind='ROOM',group_id='rooms',name='QA ONLY mobile area',code='QA-AREA',site='CS1',department_id='QA-DEP',**extra)
