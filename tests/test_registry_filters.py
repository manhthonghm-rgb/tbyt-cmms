import json,http.client,tempfile,threading,unittest,urllib.parse,sqlite3
from contextlib import closing
from pathlib import Path
from cmms.db import js,verify_audit
from cmms.registry import Registry,FILTER_MISSING
from tests.registry_filter_fixtures import seed
from tests.code_fixtures import ADMIN,payload

class Filters(unittest.TestCase):
 def setUp(self):
  self.temp=tempfile.TemporaryDirectory();self.addCleanup(self.temp.cleanup);self.db,self.meta=seed(self.temp.name);self.r=Registry(self.db);self.ids=self.meta['ids']
 def codes(self,filters=None,actor=ADMIN):return {v['data']['asset_code'] for v in self.r.list(actor,filters)}
 def source(self,value):return 'source:'+js(value)
 def cond(self,value):return 'recorded:'+js(value)
 def test_each_source_filter_works_without_inferred_links(self):
  cases=[('managing_department_id','UNIT_A',{'SOURCE-A','SOURCE-B'}),('using_department_id','UNIT_X',{'SOURCE-A','SOURCE-C','SPACE'}),('responsible_person_id','PERSON_A <&>',{'SOURCE-A','SOURCE-C','SPACE'})]
  for key,value,codes in cases:
   with self.subTest(key=key):self.assertEqual(self.codes({key:self.source(value)}),codes)
  for row in self.r.list(ADMIN,{'managing_department_id':self.source('UNIT_A')}):
   self.assertIsNone(row['data']['managing_department_id']);self.assertEqual(row['filter_details']['managing_department_id']['origin'],'source')
 def test_each_linked_filter_uses_id_and_keeps_people_distinct(self):
  self.assertEqual(self.codes({'managing_department_id':self.meta['dep_a']}),{'LINKED-A','LINKED-B'})
  self.assertEqual(self.codes({'using_department_id':self.meta['dep_b']}),{'LINKED-A','LINKED-B'})
  self.assertEqual(self.codes({'responsible_person_id':self.meta['per_a']}),{'LINKED-A'})
  self.assertEqual(self.codes({'responsible_person_id':self.meta['per_b']}),{'LINKED-B'})
 def test_condition_and_legacy_exact_condition_compatibility(self):
  want={'SOURCE-A','SOURCE-C','SPACE','LINKED-A'}
  self.assertEqual(self.codes({'operating_condition_filter':self.cond('COND_GOOD')}),want)
  self.assertEqual(self.codes({'operating_condition':'COND_GOOD'}),want)
 def test_all_four_filters_combine_with_and(self):
  self.assertEqual(self.codes({'managing_department_id':self.source('UNIT_A'),'using_department_id':self.source('UNIT_X'),'responsible_person_id':self.source('PERSON_A <&>'),'operating_condition_filter':self.cond('COND_GOOD')}),{'SOURCE-A'})
 def test_clear_and_no_results_and_summary_same_scope(self):
  filters={'managing_department_id':self.source('UNIT_A'),'operating_condition_filter':self.cond('COND_WAIT')}
  self.assertEqual(self.codes(filters),{'SOURCE-B'});s=self.r.summary(ADMIN,filters);self.assertEqual((s['dossier_count'],s['quantity_total']),(1,1))
  self.assertEqual(self.codes({'managing_department_id':self.source('UNIT_A'),'using_department_id':self.source('CS2_ONLY_USE')}),set())
  self.assertEqual(len(self.codes({})),9)
 def test_missing_fields_and_literal_value_do_not_collide(self):
  for field in ['managing_department_id','using_department_id','responsible_person_id']:
   self.assertEqual(self.codes({field:FILTER_MISSING}),{'MISSING','LITERAL'})
  self.assertEqual(self.codes({'operating_condition_filter':FILTER_MISSING}),{'MISSING'})
  self.assertEqual(self.codes({'operating_condition_filter':self.cond('__MISSING__')}),{'LITERAL'})
 def test_source_spaces_and_case_are_not_normalized(self):
  self.assertEqual(self.codes({'managing_department_id':self.source(' UNIT_A ')}),{'SPACE'})
  self.assertEqual(self.codes({'managing_department_id':self.source('unit_a')}),set())
 def test_options_and_rows_enforce_role_site(self):
  options=self.r.filter_options('SIM-BAO-CS1')
  for field,choice in [('managing_department_id','CS2_ONLY_UNIT'),('using_department_id','CS2_ONLY_USE'),('responsible_person_id','CS2_ONLY_PERSON')]:
   self.assertNotIn(self.source(choice),{x['value'] for x in options[field]})
  self.assertNotIn(self.cond('COND_CS2'),{x['value'] for x in options['operating_condition']})
  self.assertEqual(self.codes({'managing_department_id':self.source('CS2_ONLY_UNIT')},'SIM-BAO-CS1'),set())
  self.assertEqual(self.codes({'site':'CS2'},'SIM-BAO-CS1'),set())
  self.assertEqual(self.codes(actor='SIM-BAO-CS2'),{'CS2-ONLY'})
 def test_listed_choices_have_exact_matching_rows_and_labels(self):
  for field,options in self.r.filter_options(ADMIN).items():
   for option in options:
    key='operating_condition_filter' if field=='operating_condition' else field
    rows=self.r.list(ADMIN,{key:option['value']});self.assertTrue(rows)
    self.assertTrue(all(x['filter_details'][field]==option for x in rows))
 def test_read_filters_do_not_mutate_rows_versions_or_audit(self):
  def dump():
   with closing(sqlite3.connect(self.db)) as c:return '\n'.join(c.iterdump())
  before=dump();self.r.filter_options(ADMIN);self.r.list(ADMIN,{'managing_department_id':self.source('UNIT_A')});self.r.summary(ADMIN,{'operating_condition_filter':self.cond('COND_GOOD')});self.assertEqual(dump(),before)
 def test_inactive_linked_catalog_remains_filterable(self):
  dep=next(x for x in self.r.catalogs(ADMIN) if x['id']==self.meta['dep_a']);self.r.save_catalog(ADMIN,payload(kind='department',id=dep['id'],expected_revision=dep['revision'],selectable=False,data={'name':dep['name'],'code':dep['code']},reason='SYNTHETIC ONLY'))
  self.assertIn(dep['id'],{x['value'] for x in self.r.filter_options(ADMIN)['managing_department_id']});self.assertEqual(self.codes({'managing_department_id':dep['id']}),{'LINKED-A','LINKED-B'})
 def test_database_page_matches_source_linked_missing_unicode_and_combined_filters(self):
  cases=[{}, {'q':'source-a'}, {'q':'Không có'}, {'q':'PERSON_A'},
         {'managing_department_id':self.source(' UNIT_A ')},
         {'managing_department_id':self.source('UNIT_A'),'using_department_id':self.source('UNIT_X'),'responsible_person_id':self.source('PERSON_A <&>'),'operating_condition_filter':self.cond('COND_GOOD')},
         {'quantity_review':'MANUAL_POLICY_ONE'}, {'quantity_review':'not-present'},
         {'site':'CS2'}, {'state':'CANCELLED'}, {'ignored_future_key':'value'}]
  for field,options in self.r.filter_options(ADMIN).items():
   key='operating_condition_filter' if field=='operating_condition' else field
   cases.extend({key:o['value']} for o in options)
  for actor in (ADMIN,'SIM-BAO-CS1','SIM-BAO-CS2'):
   for filters in cases:
    with self.subTest(actor=actor,filters=filters):
     expected=self.r.list(actor,filters,include_finance=True);seen=[]
     for offset in range(0,len(expected)+1,2):
      page=self.r.page(actor,{**filters,'limit':'2','offset':str(offset)},include_finance=True)
      self.assertEqual(page['total'],len(expected));self.assertEqual(page['quantity_total'],sum(r['data']['device_quantity'] for r in expected))
      self.assertEqual(page['reconciliation_total'],sum(bool(r['quantity_review']['requires_reconciliation']) for r in expected));seen.extend(page['rows'])
     self.assertEqual(seen,expected)
 def test_http_anonymous_site_scope_and_summary(self):
  import app
  from http.server import ThreadingHTTPServer
  server=ThreadingHTTPServer(('127.0.0.1',0),app.make_handler(self.db,root=Path.cwd()));thread=threading.Thread(target=server.serve_forever,daemon=True);thread.start();port=server.server_port
  self.addCleanup(server.server_close);self.addCleanup(server.shutdown)
  cookie='';csrf=''
  def req(method,path,body=None):
   headers={'Cookie':cookie,'Origin':f'http://127.0.0.1:{port}','X-CSRF-Token':csrf};raw=None
   if body is not None:raw=json.dumps(body).encode();headers['Content-Type']='application/json'
   c=http.client.HTTPConnection('127.0.0.1',port,timeout=10);c.request(method,path,raw,headers);p=c.getresponse();b=json.loads(p.read());h=dict(p.getheaders());status=p.status;c.close();return status,b,h
  self.assertEqual(req('GET','/api/registry/filter-options')[0],401)
  status,boot,_=req('GET','/api/bootstrap');csrf=boot['csrf'];status,session,h=req('POST','/api/session',{'actor_id':'SIM-BAO-CS1','simulation_ack':True});self.assertEqual(status,200);csrf=session['csrf'];cookie=h['Set-Cookie'].split(';')[0]
  status,options,_=req('GET','/api/registry/filter-options');self.assertEqual(status,200);self.assertNotIn(self.source('CS2_ONLY_UNIT'),{x['value'] for x in options['managing_department_id']})
  query=urllib.parse.urlencode({'managing_department_id':self.source('UNIT_A'),'operating_condition_filter':self.cond('COND_GOOD')})
  status,rows,_=req('GET','/api/registry/devices?'+query);self.assertEqual({x['device_id'] for x in rows},{self.ids['SOURCE-A']})
  status,total,_=req('GET','/api/registry/summary?'+query);self.assertEqual((total['dossier_count'],total['quantity_total']),(1,1))
  self.assertEqual(req('GET','/api/registry/device/'+self.ids['CS2-ONLY'])[0],403)
  self.assertEqual(req('POST','/api/registry/save',payload(data={},reason='DENIED'))[0],403)

if __name__=='__main__':unittest.main()
