"""Invented assets only: no real workbook, catalog or approved assignments."""
import base64
import io
import uuid
from pathlib import Path
import openpyxl
from openpyxl.comments import Comment

ADMIN='SIM-QUAN-TRI'

def payload(**values):
    return {'simulation_ack':True,'request_key':'QA-'+str(uuid.uuid4()),**values}

def legacy(folder,codes,tag='one'):
    book=openpyxl.Workbook();sheet=book.active;sheet.title='Nhap_thiet_bi'
    headers=['QA_'+str(i) for i in range(38)]
    for index,name in {0:'Trạng thái',1:'Cơ sở',2:'Mã tài sản',3:'Tên thiết bị',4:'Mã BHXH',7:'Model',8:'Serial',16:'Chọn đơn vị sử dụng',24:'Điều kiện vận hành',28:'Nguồn đối chiếu dữ liệu',29:'Ghi chú thiếu hoặc sai khác',31:'Tên khoa nguồn',32:'Số lượng'}.items():headers[index]=name
    for i in range(6):sheet.append(['QA SYNTHETIC ONLY'])
    sheet.append(headers)
    for i,code in enumerate(codes):
        row=[None]*38;row[0]='QA DRAFT';row[1]='Cơ sở 1' if i%2==0 else 'Cơ sở 2'
        row[2]=code;row[3]='THIẾT BỊ GIẢ LẬP '+str(i);row[4]=' 000-BHXH-CHUNG '
        row[7]='MODEL '+str(i);row[8]=' 000SERIAL '+str(i)+' ';row[16]='ĐƠN VỊ GIẢ LẬP'
        row[24]='QA';row[28]='QA:'+tag;row[29]='Không phải tài sản thật';row[31]='ĐƠN VỊ THỬ CHƯA PHÊ DUYỆT';row[32]=1
        sheet.append(row);c=sheet.cell(8+i,3);c.number_format='@';c.comment=Comment('Nguồn giả lập '+tag,'QA')
        if code is not None:c.hyperlink='https://example.invalid/qa/'+str(i)
        c.value=code
        if isinstance(code,str):c.data_type='s'
    for title in ['DM_don_vi','DM_nhan_su','Tai_chinh']+['QA_'+str(i) for i in range(11)]:
        s=book.create_sheet(title)
        for i in range(5):s.append(['QA SYNTHETIC ONLY'])
        s.append([None,None,None,None,None])
    path=Path(folder)/('qa-'+tag+'.xlsx');book.save(path);book.close();return path

def excel(rows):
    b=openpyxl.Workbook();s=b.active;s.title='devices'
    fields=['asset_code','bhxh_code','device_name','site','model','serial_number','device_quantity','device_id','expected_revision']
    s.append(fields)
    for row in rows:
        s.append([row.get(k) for k in fields])
        for c in s[s.max_row]:
            if isinstance(c.value,str):c.data_type='s';c.number_format='@'
    out=io.BytesIO();b.save(out);b.close()
    return payload(file_name='qa-registry.xlsx',sheet='devices',base64=base64.b64encode(out.getvalue()).decode())

def device(code,bhxh=' 000-BHXH-CHUNG ',site='CS1',**extra):
    return {'asset_code':code,'bhxh_code':bhxh,'device_name':'THIẾT BỊ GIẢ LẬP '+str(code),'site':site,'device_quantity':1,'model':'QA MODEL '+str(code),'serial_number':' 000SERIAL '+str(code)+' ',**extra}
