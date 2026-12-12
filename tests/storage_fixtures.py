import hashlib
import io
import uuid
from pathlib import Path

from PIL import Image, PngImagePlugin
from pypdf import PdfWriter
from pypdf.generic import ArrayObject,DictionaryObject,NameObject,NumberObject,ByteStringObject

from cmms.db import initialize,connect,js,now
from cmms.registry import Registry
from cmms.registry_schema import initialize_registry,internal_id
from cmms.logbook import initialize_logbook
from cmms.storage import initialize_storage,Storage,StorageConfig

ADMIN='SIM-QUAN-TRI'


class FixtureScanner:
    """MOCK ONLY. DI from tests; no app/HTTP/config clean bypass exists."""
    tag='MOCK_SYNTHETIC_FIXTURE_ONLY'
    available=True
    error=False
    infected=False
    def scan(self,path):
        if self.error:raise OSError('Injected scanner failure')
        if self.infected:return {'safety':'INFECTED','reason':'MOCK_INFECTED'}
        return {'safety':'CLEAN','reason':'MOCK_SYNTHETIC_FIXTURE_ONLY'}


def setup(db,config=None,root=None):
    config=config or StorageConfig()
    initialize(db);initialize_registry(db,None);initialize_logbook(db);initialize_storage(db,config)
    scanner=FixtureScanner();storage=Storage(db,config,scanner,root)
    registry=Registry(db,storage)
    devices=[]
    for n,site in enumerate(['CS1','CS2','CS1']):
        result=registry.save(ADMIN,{'simulation_ack':True,'request_key':'SETUP-'+str(n),
                    'data':{'asset_code':f'SYNTH.{n:03}','bhxh_code':f'SYNTH-BHXH.{n:03}',
                            'device_name':'THIẾT BỊ GIẢ LẬP '+str(n),'site':site,'device_quantity':1},
                    'reason':'Synthetic fixture, no real deployment'})
        devices.append(result['device_id'])
    with connect(db) as c:
        c.execute("INSERT INTO actors(id,name,role,site) VALUES('SIM-ADMIN-CS1','Quản trị CS1 giả lập','admin','CS1')")
        c.execute("INSERT INTO actors(id,name,role,site) VALUES('SIM-ADMIN-CS2','Quản trị CS2 giả lập','admin','CS2')")
    return registry,storage,scanner,devices


def payload(device,name='evidence.txt',key=None,classification='DOCUMENT'):
    return {'simulation_ack':True,'request_key':key or str(uuid.uuid4()),'file_name':name,
            'title':'TỆP KIỂM THỬ GIẢ LẬP','classification':classification,
            'metadata':{'source_ref':'SYNTHETIC_TEST_FIXTURE'},
            'devices':[{'device_id':device,'expected_revision':1}]}


def upload(registry,device,content=b'Synthetic evidence\n'*2000,name='evidence.txt',actor=ADMIN,**kwargs):
    p=payload(device,name,**kwargs)
    return registry.upload_stream(actor,p,io.BytesIO(content),len(content))


def picture(fmt='PNG',mode='RGBA',size=(720,360),orientation=False):
    im=Image.new(mode,size,(30,90,140,128) if mode=='RGBA' else (30,90,140))
    from PIL import ImageDraw
    ImageDraw.Draw(im).text((20,20),'SYNTHETIC SERIAL 000042 / MODEL TEST',(255,255,255))
    buf=io.BytesIO()
    if fmt=='PNG':
        meta=PngImagePlugin.PngInfo();meta.add_text('Source','MOCK EVIDENCE DO NOT REPLACE ORIGINAL')
        im.save(buf,format=fmt,pnginfo=meta)
    else:
        exif=Image.Exif();exif[274]=6 if orientation else 1;exif[270]='SYNTHETIC METADATA'
        im.save(buf,format=fmt,exif=exif,icc_profile=b'SYNTHETIC_ICC_BYTES')
    return buf.getvalue()


def pdf(kind='plain',pages=1):
    w=PdfWriter()
    for _ in range(pages):w.add_blank_page(width=300,height=200)
    if kind=='signed_marker':
        # This is a signature-marker fixture, not a trusted certificate/signature validation test.
        signature=DictionaryObject({NameObject('/Type'):NameObject('/Sig'),NameObject('/FT'):NameObject('/Sig'),
              NameObject('/ByteRange'):ArrayObject([NumberObject(0),NumberObject(20),NumberObject(100),NumberObject(10)]),
              NameObject('/Contents'):ByteStringObject(b'SYNTHETIC_NOT_A_REAL_SIGNATURE')})
        w._root_object[NameObject('/AcroForm')]=DictionaryObject({NameObject('/Fields'):ArrayObject([w._add_object(signature)])})
    elif kind=='active':w.add_js("app.alert('SYNTHETIC');")
    elif kind=='encrypted':w.encrypt('SYNTHETIC_PASSWORD')
    elif kind=='complex':w.add_metadata({'/Title':'SYNTHETIC PDF metadata'})
    b=io.BytesIO();w.write(b);return b.getvalue()


def legacy(db,device,content,name='legacy.txt',wrong_hash=False):
    sha=hashlib.sha256(content).hexdigest() if not wrong_hash else '0'*64
    doc=internal_id('DOC');vid=internal_id('DOCVER')
    with connect(db) as c:
        c.execute('INSERT INTO asset_documents VALUES(?,?,?,?,?)',(doc,'SYNTHETIC LEGACY','DOCUMENT',1,now()))
        c.execute('INSERT INTO document_asset_links VALUES(?,?,?,?)',(doc,device,1,'{}'))
        c.execute('INSERT OR IGNORE INTO file_contents VALUES(?,?,?,?)',(sha,'text/plain; charset=utf-8',len(content),content))
        c.execute('INSERT INTO document_versions VALUES(?,?,?,?,?,?,?,?)',(vid,doc,1,sha,name,js({'source_ref':'SYNTHETIC_LEGACY'}),ADMIN,now()))
    return vid
