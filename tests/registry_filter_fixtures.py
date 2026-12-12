"""Invented catalog/source records for registry filter tests; never real assignments."""
from pathlib import Path
import openpyxl
from cmms.db import initialize
from cmms.importer import import_workbook
from cmms.registry_schema import initialize_registry
from cmms.logbook import initialize_logbook
from cmms.storage import initialize_storage
from cmms.registry import Registry
from tests.code_fixtures import legacy,payload,device,ADMIN

SPECS=[
 ('SOURCE-A','CS1','UNIT_A','UNIT_X','PERSON_A <&>','COND_GOOD'),
 ('SOURCE-B','CS1','UNIT_A','UNIT_Y','PERSON_B','COND_WAIT'),
 ('SOURCE-C','CS1','UNIT_B','UNIT_X','PERSON_A <&>','COND_GOOD'),
 ('MISSING','CS1',None,None,None,None),
 ('CS2-ONLY','CS2','CS2_ONLY_UNIT','CS2_ONLY_USE','CS2_ONLY_PERSON','COND_CS2'),
 ('SPACE','CS1',' UNIT_A ','UNIT_X','PERSON_A <&>','COND_GOOD'),
 ('LITERAL','CS1',None,None,None,'__MISSING__'),
]
def seed(folder):
 folder=Path(folder);folder.mkdir(parents=True,exist_ok=True);db=folder/'synthetic-registry-filters.sqlite3'
 source=legacy(folder,[x[0] for x in SPECS],'filters');book=openpyxl.load_workbook(source);sheet=book['Nhap_thiet_bi']
 sheet.cell(7,34,'Tên đơn vị quản lý');sheet.cell(7,35,'Họ tên người phụ trách')
 for i,(code,site,managing,using,person,condition) in enumerate(SPECS,8):
  sheet.cell(i,25).value=condition;sheet.cell(i,2).value='Cơ sở 1' if site=='CS1' else 'Cơ sở 2'
  sheet.cell(i,17).value=using;sheet.cell(i,34).value=managing;sheet.cell(i,35).value=person
 book.save(source);book.close();initialize(db);import_workbook(db,source);initialize_registry(db,None);initialize_logbook(db);initialize_storage(db);reg=Registry(db)
 def catalog(kind,data,**more):return reg.save_catalog(ADMIN,payload(kind=kind,data=data,reason='SYNTHETIC FILTER QA',**more))['id']
 dep_a=catalog('department',{'name':'UNIT_A','code':'QA-DEP-A'});dep_b=catalog('department',{'name':'UNIT_B','code':'QA-DEP-B'})
 per_a=catalog('person',{'name':'DUPLICATE SYNTHETIC PERSON','title':'QA ONLY'});per_b=catalog('person',{'name':'DUPLICATE SYNTHETIC PERSON','title':'QA ONLY'},different_person_ack=True)
 for code,person,condition in [('LINKED-A',per_a,'COND_GOOD'),('LINKED-B',per_b,'COND_WAIT')]:
  reg.save(ADMIN,payload(data=device(code,managing_department_id=dep_a,using_department_id=dep_b,responsible_person_id=person,operating_condition=condition),reason='SYNTHETIC FILTER QA'))
 ids={x['data']['asset_code']:x['device_id'] for x in reg.list(ADMIN)}
 return db,{'ids':ids,'dep_a':dep_a,'dep_b':dep_b,'per_a':per_a,'per_b':per_b,'scope':'SYNTHETIC_ONLY_NOT_REAL_ASSIGNMENTS'}
