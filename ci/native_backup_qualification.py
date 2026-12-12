"""Disposable native scanner qualification; never point /var/data at real data.
Requires the explicit Docker native-qualification target, 1 CPU / 2 GiB,
non-root UID 1000 and a new empty Docker volume. No credentials or activation.
This smoke test does not qualify long-duration load or Windows end-to-end.
"""

def boundary_tests():
    import json,subprocess,sys,tempfile,zipfile
    from pathlib import Path
    root=Path(tempfile.mkdtemp(prefix='zip-limit-qa-'));results=[]
    def scan(label,path,limit,alert,expected):
        p=subprocess.run(['clamscan','--database=/qa/fixtures/clamav.hdb','--max-filesize='+str(limit),'--max-scansize=1M','--alert-exceeds-max='+alert,str(path)],capture_output=True,text=True,timeout=30)
        limit_found='Heuristics.Limits.Exceeded.MaxFileSize FOUND' in p.stdout
        ok=p.returncode==expected and limit_found==(expected!=0)
        results.append({'case':label,'pass':ok,'exit':p.returncode,'output':p.stdout[-1000:],'stderr':p.stderr[-300:]});print(json.dumps(results[-1]),flush=True)
    limit=1024
    for method in [zipfile.ZIP_STORED,zipfile.ZIP_DEFLATED,zipfile.ZIP_BZIP2]:
        sizes=[limit-1,limit,limit+1,4096]
        if method==zipfile.ZIP_STORED:
            # Stored data adds the ZIP headers to the outer file size.
            empty=root/'stored-overhead.zip'
            with zipfile.ZipFile(empty,'w',method) as z:z.writestr('synthetic.txt',b'')
            overhead=empty.stat().st_size
            sizes=[size-overhead for size in sizes[:-1]]+[sizes[-1]]
        for size in sizes:
            path=root/('%s-%s.zip'%(method,size))
            with zipfile.ZipFile(path,'w',method) as z:z.writestr('synthetic.txt',b'A'*size)
            archive_size=path.stat().st_size
            # ClamAV 1.5 rejects an oversized input file with SCAN_ERROR (2).
            # Oversized decoded members report the same heuristic with exit 1.
            expected=2 if archive_size>limit else 1 if size>limit else 0
            scan('method=%s member=%s archive=%s alert=yes'%(method,size,archive_size),path,limit,'yes',expected)
        scan('method=%s alert=no'%method,path,limit,'no',0)
    for name in ['clam.bz2.zip','clam.d64.zip','clam.impl.zip']:
        path=root/name
        subprocess.run([sys.executable,'/qa/fixtures/xor_testfile.py','--in_file','/qa/fixtures/'+name+'.xor','--out_file',str(path)],check=True)
        scan('upstream-'+name,path,500,'yes',1)
    print('BOUNDARY_REPORT '+json.dumps({'pass':all(r['pass'] for r in results),'cases':results}),flush=True)
    if not all(r['pass'] for r in results):raise AssertionError('ZIP_BOUNDARY_QUALIFICATION_FAILED')
    return len(results)



def runtime_tests():
    import concurrent.futures,hashlib,json,os,socket,struct,sys,threading,time,traceback,zipfile,zlib
    import subprocess
    from contextlib import ExitStack
    from datetime import datetime, timezone
    from email.utils import parsedate_to_datetime
    from pathlib import Path
    from types import SimpleNamespace
    from unittest.mock import patch
    from urllib.request import urlopen
    sys.path.insert(0,'/opt/cmms')
    from deploy import runtime
    from cmms import scan_verdict,server_scanner
    from cmms.clean import create_empty
    from cmms.db import initialize,connect,verify_audit
    from cmms.backup import backup_database,restore_database
    from cmms.backup_export import MAX_BUNDLE, BackupScanner, export_is_current, verify_export
    from cmms.server_scanner import ClamDScanner
    R=Path('/var/data/qa');R.mkdir();os.umask(0o077)
    report={'head':os.environ.get('CMMS_QA_SOURCE_SHA','LOCAL_UNPUBLISHED'),'synthetic_only':True,'checks':[]}
    def check(name,ok,detail=None):
        report['checks'].append({'name':name,'pass':bool(ok),'detail':detail});print(json.dumps(report['checks'][-1]),flush=True)
        if not ok:raise AssertionError(name)
    def mem():
        return {n:Path('/sys/fs/cgroup/'+n).read_text() for n in ['memory.current','memory.peak','memory.events','cpu.max','memory.max']}
    supervisor=runtime.Runtime(threading.Event(),backup_export=True)
    overrides=ExitStack()
    freshclam=supervisor.update
    signature_timestamp=None
    proof_age=4*24*3600

    def update_signatures():
        nonlocal signature_timestamp
        if not freshclam():
            return False
        version=subprocess.check_output(
            ['clamd','--config-file='+str(runtime.AV/'clamd.conf'),'--version'],text=True,timeout=30).strip()
        signature_timestamp=parsedate_to_datetime(version.split('/',2)[2]+' +0000').timestamp()
        return True

    def proof_now():
        return signature_timestamp+proof_age

    try:
        create_empty(runtime.DATA/'cmms.sqlite3',tenant='cmms-operational',operational=True)
        runtime.prepare(True)
        overrides.enter_context(patch('tempfile.tempdir', str(runtime.AV/'tmp')))
        check('signature_sync_completed',update_signatures())
        report['source_signature_age_seconds']=round(time.time()-signature_timestamp)
        report['signature_policy_clock']='fixture_relative_to_installed_database'
        # Vary only the policy clock of this synthetic test process. ClamD, FreshClam,
        # the real web child, socket credentials and I/O deadlines use their usual clocks.
        overrides.enter_context(patch.object(scan_verdict,'time',SimpleNamespace(time=proof_now)))
        overrides.enter_context(patch.object(server_scanner,'datetime',SimpleNamespace(
            now=lambda tz:datetime.fromtimestamp(proof_now(),tz))))
        overrides.enter_context(patch.object(supervisor,'update',side_effect=update_signatures))
        runtime.release_signature_cache('qa-initial')
        supervisor.start_daemon()
        gen=supervisor.current_backup_generation()
        check('older_signatures_allow_verified_backup_generation',bool(gen))
        supervisor.start_backup_control()
        supervisor.web=runtime.launch([sys.executable,'-B',str(runtime.ROOT/'web.py'),'--data-root',str(runtime.DATA),'--port','10000','--storage-config',str(runtime.ROOT/'deploy/clamd.storage.json'),'--receipt',str(R/'web-receipt.json'),'--enable-verified-backup-export'])
        deadline=time.monotonic()+45
        while time.monotonic()<deadline:
            if supervisor.web.poll() is not None:raise AssertionError('web exited')
            try:
                with socket.create_connection(('127.0.0.1',10000),timeout=1):break
            except OSError:time.sleep(.5)
        else:raise AssertionError('web not listening')
        with urlopen('http://127.0.0.1:10000/healthz',timeout=5) as response:
            check('actual_web_entrypoint',response.status==200 and json.load(response).get('ok') is True)
        clean=R/'clean.txt';clean.write_bytes(b'SYNTHETIC QA ONLY\n'*1000)
        upload_scanner=ClamDScanner(unix_socket=str(runtime.SOCKET))
        aged=upload_scanner.scan(clean)
        check('older_signatures_allow_file_proof',aged.get('safety')=='CLEAN'
            and upload_scanner.verifies_original(aged.get('evidence',{}),
                hashlib.sha256(clean.read_bytes()).hexdigest(),clean.stat().st_size))
        # A signature timestamp ahead of the verifier clock must still be rejected.
        proof_age = -120
        try:
            future=upload_scanner.scan(clean)
        finally:
            proof_age = 4*24*3600
        check('future_signature_timestamp_rejected',future.get('safety')=='UNVERIFIED' and 'evidence' not in future)
        with socket.socket(socket.AF_UNIX,socket.SOCK_STREAM) as s:
            s.connect(str(runtime.AV/'backup-runtime.sock'));check('real_generation_socket',s.recv(100).decode()==gen)
        scanner=BackupScanner(unix_socket=str(runtime.SOCKET),runtime_generation=supervisor.current_backup_generation)
        check('real_clean_scan',scanner.scan(clean)['safety']=='CLEAN')
        eicar=R/'eicar.txt';eicar.write_bytes(b'X5O!P%@AP[4\\PZX54(P^)7CC)7}$EICAR-STANDARD-ANTIVIRUS-TEST-FILE!$H+H*')
        verdict=scanner.scan(eicar);check('real_eicar_rejected',verdict.get('safety')=='INFECTED' and verdict.get('reason')=='CLAMD_THREAT_FOUND',verdict.get('safety'))
        from pypdf import PdfWriter
        encrypted=R/'encrypted.pdf';writer=PdfWriter();writer.add_blank_page(width=200,height=200);writer.encrypt('QA SYNTHETIC ONLY');writer.write(encrypted)
        verdict=scanner.scan(encrypted);check('encrypted_PDF_native_rejection',verdict.get('safety')=='INFECTED' and verdict.get('reason')=='CLAMD_THREAT_FOUND',verdict.get('safety'))
        large=R/'large.bin'
        with large.open('wb') as f:
            for _ in range(65):f.write(b'Q'*1024*1024)
        check('backup_client_65MiB_clean', scanner.scan(large)['safety']=='CLEAN')
        native_large = R/'manual-capacity.zip'
        with zipfile.ZipFile(native_large, 'w', zipfile.ZIP_STORED) as archive:
            block = b'QA-SYNTHETIC-001' * 65536
            for member in range(5):
                with archive.open(f'payload-{member}.bin', 'w') as entry:
                    for _ in range(63):
                        entry.write(block)
        # Use the staged-file scanner and a full-size syntactically valid ZIP
        # near the application cap. Keep each native object under 64 MiB.
        with native_large.open('rb') as source:
            now = time.monotonic()
            scan = scanner.scan_file(source, timeout=120)
            check('native_large_zip_scan', scan['safety']=='CLEAN' and MAX_BUNDLE - 20*1024*1024 < native_large.stat().st_size <= MAX_BUNDLE
                  and scan.get('evidence',{}).get('bytes')==native_large.stat().st_size,
                  {'seconds':time.monotonic()-now,'bytes':native_large.stat().st_size})
        native_large.unlink()
        bomb=R/'over-limit.zip'
        with zipfile.ZipFile(bomb,'w',zipfile.ZIP_DEFLATED) as z:z.write(large,'synthetic-large.bin')
        verdict=scanner.scan(bomb)
        with socket.socket(socket.AF_UNIX,socket.SOCK_STREAM) as channel:
            channel.settimeout(30);channel.connect(str(runtime.SOCKET));channel.sendall(b'zINSTREAM\0')
            with bomb.open('rb') as stream:
                for block in iter(lambda:stream.read(65536),b''):
                    channel.sendall(struct.pack('!I',len(block))+block)
            channel.sendall(struct.pack('!I',0))
            raw_reply=ClamDScanner._reply(channel,time.monotonic()+30)
        check('native_archive_below_profile_limit', verdict.get('safety')=='CLEAN' and raw_reply=='stream: OK',raw_reply)
        upload=ClamDScanner(unix_socket=str(runtime.SOCKET))
        check('8MiB_upload_limit',upload.scan(large)['safety']!='CLEAN')
        db=R/'synthetic.sqlite3';initialize(db)
        manifest=backup_database(db,R/'backups');snapshot=R/'backups'/manifest['file']
        begin=time.monotonic();export=verify_export(snapshot,scanner);elapsed=time.monotonic()-begin
        check('older_signatures_allow_verified_backup_hash',export['sha256']==hashlib.sha256(snapshot.with_suffix('.zip').read_bytes()).hexdigest(),{'seconds':elapsed,'bytes':export['bytes']})
        limitdb=R/'limit.sqlite3';initialize(limitdb)
        with connect(limitdb) as c:
            c.execute('CREATE TABLE retained_source(content BLOB)');c.execute('INSERT INTO retained_source VALUES(?)',(bomb.read_bytes(),))
        limitmanifest=backup_database(limitdb,R/'limit-backups');blocked=False
        try:verify_export(R/'limit-backups'/limitmanifest['file'],scanner)
        except ValueError as error:blocked=str(error)=='BACKUP_EXPANSION_LIMIT';print('REJECTION_REASON '+str(error),flush=True)
        check('application_rejects_oversized_decoded_member',blocked)
        check('live_export_valid',export_is_current(export,scanner))
        manual = verify_export(snapshot,scanner,manual=True)
        with manual['file'] as stream:
            stream.seek(0)
            check('live_staged_manual_export', export_is_current(manual,scanner)
                  and hashlib.file_digest(stream, 'sha256').hexdigest()==export['sha256'])
        restored=R/'restored.sqlite3';restore_database(snapshot,restored)
        with connect(restored) as c:check('isolated_restore',c.execute('PRAGMA integrity_check').fetchone()[0]=='ok' and verify_audit(c)['valid'])
        def scan_upload():return ClamDScanner(unix_socket=str(runtime.SOCKET)).scan(clean)['safety']=='CLEAN'
        def scan_backup():return bool(verify_export(snapshot,BackupScanner(unix_socket=str(runtime.SOCKET),runtime_generation=supervisor.current_backup_generation))['sha256'])
        begin=time.monotonic()
        with concurrent.futures.ThreadPoolExecutor(max_workers=4) as pool:
            results=list(pool.map(lambda f:f(),[scan_upload,scan_backup]*4))
        check('concurrent_upload_and_backup',all(results),{'operations':len(results),'seconds':time.monotonic()-begin})
        supervisor.refresh_signatures()
        newgen=supervisor.current_backup_generation();check('real_sequential_refresh',bool(newgen) and newgen!=gen)
        check('old_export_invalidated',not export_is_current(export,scanner))
        check('fresh_export_after_refresh',export_is_current(verify_export(snapshot,scanner),scanner))
        report['status']='PASS_PARTIAL' if all(c['pass'] for c in report['checks']) else 'FAILED_NATIVE_LIMIT_GATE';report['not_qualified']=['live upstream signature freshness','encrypted archive native rejection','full application scheduled download end-to-end','long-duration sustained load']
    except BaseException as e:
        report['status']='FAIL';report['error']=type(e).__name__+': '+str(e);traceback.print_exc()
    finally:
        supervisor.stop.set();supervisor.close();overrides.close()
        report['resources']=mem();print('QA_REPORT '+json.dumps(report),flush=True)
        (R/'report.json').write_text(json.dumps(report,indent=2))
        if report['status']!='PASS_PARTIAL':raise AssertionError('NATIVE_RUNTIME_QUALIFICATION_FAILED')
    return report







if __name__ == '__main__':
    import json
    boundaries = boundary_tests()
    report = runtime_tests()
    assert boundaries == 18 and len(report['checks']) == 22
    print(json.dumps({'status':'PASS_SMOKE', 'zip_cases':boundaries, 'runtime_checks':len(report['checks']), 'head':report['head'], 'not_qualified':report['not_qualified']}), flush=True)
