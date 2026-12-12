"""Bounded local parser/preview/scanner child; no shell and no format replacement."""
import ctypes
import json
import os
import subprocess
import sys
import warnings

_job=None


def memory_limit(mb):
    global _job
    if os.name!='nt':
        import resource
        resource.setrlimit(resource.RLIMIT_AS,(mb*1024*1024,mb*1024*1024));return
    from ctypes import wintypes as w
    class Basic(ctypes.Structure):
        _fields_=[('PerProcessUserTimeLimit',ctypes.c_int64),('PerJobUserTimeLimit',ctypes.c_int64),
                  ('LimitFlags',w.DWORD),('MinimumWorkingSetSize',ctypes.c_size_t),('MaximumWorkingSetSize',ctypes.c_size_t),
                  ('ActiveProcessLimit',w.DWORD),('Affinity',ctypes.c_size_t),('PriorityClass',w.DWORD),('SchedulingClass',w.DWORD)]
    class IO(ctypes.Structure):
        _fields_=[(n,ctypes.c_uint64) for n in ('ReadOperationCount','WriteOperationCount','OtherOperationCount','ReadTransferCount','WriteTransferCount','OtherTransferCount')]
    class Extended(ctypes.Structure):
        _fields_=[('BasicLimitInformation',Basic),('IoInfo',IO),('ProcessMemoryLimit',ctypes.c_size_t),
                  ('JobMemoryLimit',ctypes.c_size_t),('PeakProcessMemoryUsed',ctypes.c_size_t),('PeakJobMemoryUsed',ctypes.c_size_t)]
    k=ctypes.WinDLL('kernel32',use_last_error=True)
    k.CreateJobObjectW.argtypes=[ctypes.c_void_p,w.LPCWSTR];k.CreateJobObjectW.restype=w.HANDLE
    k.SetInformationJobObject.argtypes=[w.HANDLE,ctypes.c_int,ctypes.c_void_p,w.DWORD];k.SetInformationJobObject.restype=w.BOOL
    k.GetCurrentProcess.restype=w.HANDLE
    k.AssignProcessToJobObject.argtypes=[w.HANDLE,w.HANDLE];k.AssignProcessToJobObject.restype=w.BOOL
    _job=k.CreateJobObjectW(None,None)
    limits=Extended();limits.BasicLimitInformation.LimitFlags=0x100|0x200|0x2000
    limits.ProcessMemoryLimit=mb*1024*1024;limits.JobMemoryLimit=mb*1024*1024
    if not _job or not k.SetInformationJobObject(_job,9,ctypes.byref(limits),ctypes.sizeof(limits)) or not k.AssignProcessToJobObject(_job,k.GetCurrentProcess()):
        raise RuntimeError('MEMORY_LIMIT_UNAVAILABLE')


def inspect(path,name,pixels,pages,preview=None):
    import codecs
    import zipfile
    ext=name.rsplit('.',1)[-1].lower()
    with open(path,'rb') as f:magic=f.read(16)
    expected={'png':b'\x89PNG\r\n\x1a\n','jpg':b'\xff\xd8\xff','jpeg':b'\xff\xd8\xff','pdf':b'%PDF-', 'docx':b'PK\x03\x04','xlsx':b'PK\x03\x04'}
    if ext in expected and not magic.startswith(expected[ext]):raise ValueError('MAGIC_EXTENSION_MISMATCH')
    info={'ok':True,'format':ext,'replacement':'OFF'}
    if ext in {'png','jpg','jpeg'}:
        from PIL import Image,ImageOps
        Image.MAX_IMAGE_PIXELS=pixels
        warnings.simplefilter('error',Image.DecompressionBombWarning)
        with Image.open(path) as im:
            if im.width*im.height>pixels or getattr(im,'n_frames',1)!=1:raise ValueError('IMAGE_PIXEL_OR_FRAME_LIMIT')
            if im.format!=('PNG' if ext=='png' else 'JPEG'):raise ValueError('IMAGE_FORMAT_MISMATCH')
            info.update(width=im.width,height=im.height,mode=im.mode,decoder='Pillow-'+Image.__version__,metadata='ORIGINAL_UNCHANGED')
            im.verify()
        with Image.open(path) as im:
            im.load()  # verify alone does not prove the decoder can read all pixels.
            if preview:
                derivative=ImageOps.exif_transpose(im).convert('RGBA' if 'A' in im.getbands() or 'transparency' in im.info else 'RGB')
                derivative.thumbnail((preview[1],preview[1]))
                derivative.save(preview[0],format='PNG',optimize=False)
                info['derivative']='NAVIGATION_ONLY_NOT_ORIGINAL';info['orientation']='PREVIEW_ONLY'
    elif preview:raise ValueError('PREVIEW_FORMAT_DISABLED')
    elif ext=='pdf':
        import pypdf
        from pypdf import PdfReader
        reader=PdfReader(path,strict=True)
        if reader.is_encrypted:raise ValueError('ENCRYPTED_PDF_UNVERIFIED')
        if len(reader.pages)>pages:raise ValueError('PDF_PAGE_LIMIT')
        seen=set();stack=[reader.trailer];nodes=0;signed=False;complex_=False
        while stack:
            node=stack.pop()
            if hasattr(node,'get_object'):node=node.get_object()
            ident=id(node)
            if ident in seen:continue
            seen.add(ident);nodes+=1
            if nodes>50000:raise ValueError('PDF_OBJECT_LIMIT')
            if isinstance(node,dict):
                keys={str(k) for k in node}
                if keys & {'/JavaScript','/JS','/Launch','/EmbeddedFiles','/EmbeddedFile','/OpenAction','/AA','/XFA','/RichMedia'}:raise ValueError('PDF_ACTIVE_OR_EMBEDDED_CONTENT')
                signed |= '/ByteRange' in keys or str(node.get('/Type'))=='/Sig' or str(node.get('/FT'))=='/Sig'
                complex_ |= bool(keys & {'/AcroForm','/Annots','/Metadata','/OCProperties'})
                stack.extend(node.values())
            elif isinstance(node,(list,tuple)):stack.extend(node)
        info.update(pages=len(reader.pages),signed_marker=signed,complex=complex_,decoder='pypdf-'+pypdf.__version__,components_verification='NOT_RUN_FORMAT_REPLACEMENT_OFF',policy='PRESERVE_ORIGINAL')
    elif ext=='txt':
        decoder=codecs.getincrementaldecoder('utf-8')()
        with open(path,'rb') as f:
            for b in iter(lambda:f.read(65536),b''):
                if b'\0' in b:raise ValueError('TEXT_NUL_OR_UNKNOWN_BINARY')
                decoder.decode(b)
        decoder.decode(b'',final=True)
    elif ext in {'docx','xlsx'}:
        with zipfile.ZipFile(path) as z:
            items=z.infolist();names=z.namelist()
            if len(items)>10000 or sum(i.file_size for i in items)>80*1024*1024:raise ValueError('OFFICE_ZIP_LIMIT')
            if any(i.flag_bits&1 or i.file_size/max(1,i.compress_size)>1000 for i in items):raise ValueError('OFFICE_ZIP_BOMB_OR_ENCRYPTION')
            if any('..' in n.split('/') or n.startswith(('/','\\')) or '\\' in n or ':' in n or 'vbaproject' in n.lower() for n in names):raise ValueError('OFFICE_UNSAFE_PATH_OR_MACRO')
            if '[Content_Types].xml' not in names or ('word/document.xml' if ext=='docx' else 'xl/workbook.xml') not in names:raise ValueError('OFFICE_STRUCTURE_INVALID')
            if z.testzip() is not None:raise ValueError('OFFICE_CORRUPT_CRC')
    else:raise ValueError('UNKNOWN_FORMAT_PRESERVE_QUARANTINE')
    return info


def main():
    action,path,mb=sys.argv[1:4];memory_limit(int(mb))
    if action=='scan':
        # Executable is server configuration, never request metadata. ClamAV return codes: 0 clean, 1 infected, 2 error.
        result=subprocess.run([sys.argv[4],'--no-summary','--',path],stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL,check=False)
        return {'safety':{0:'CLEAN',1:'INFECTED'}.get(result.returncode,'UNVERIFIED'),
                'reason':{0:'CLAMAV_CLEAN',1:'CLAMAV_INFECTED'}.get(result.returncode,'CLAMAV_ERROR')}
    name,pixels,pages=sys.argv[4:7]
    preview=(sys.argv[7],int(sys.argv[8])) if action=='preview' else None
    return inspect(path,name,int(pixels),int(pages),preview)


if __name__=='__main__':
    try:print(json.dumps(main(),ensure_ascii=True))
    except Exception as exc:
        # Parser errors can include source bytes/paths; expose only a bounded fixed category.
        known=str(exc) if isinstance(exc,(ValueError,RuntimeError)) and str(exc).isupper() else type(exc).__name__
        print(json.dumps({'ok':False,'safety':'UNVERIFIED','reason':known[:100]}))
        sys.exit(2)
