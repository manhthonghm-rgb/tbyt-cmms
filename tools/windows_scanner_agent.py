"""Run on the approved Windows PC. Outbound HTTPS only; no listener or installer."""
import argparse
import base64
import ctypes
import hashlib
import http.client
import json
import os
from pathlib import Path
import re
import subprocess
import tempfile
import time
import threading

MAX_BYTES = 8 * 1024 * 1024
import os
HOST = os.environ.get('CMMS_SCANNER_HOST','')
STATUS_COMMAND = r'''
$ErrorActionPreference='Stop'
$s=Get-MpComputerStatus
$p=Get-ChildItem -LiteralPath (Join-Path $env:ProgramData 'Microsoft\Windows Defender\Platform') -Directory |
 Where-Object {$_.Name -match '^\d+\.\d+\.\d+\.\d+-\d+$'} |
 Sort-Object {[version]($_.Name.Split('-')[0])} -Descending | Select-Object -First 1
if (!$p) {throw 'DEFENDER_NOT_FOUND'}
$exe=Join-Path $p.FullName 'MpCmdRun.exe'
$sig=Get-AuthenticodeSignature -LiteralPath $exe
if ($sig.Status -ne 'Valid' -or $sig.SignerCertificate.Subject -notmatch 'O=Microsoft Corporation') {throw 'UNTRUSTED_DEFENDER'}
@{service_enabled=[bool]$s.AMServiceEnabled;antivirus_enabled=[bool]$s.AntivirusEnabled;
engine_version=$s.AMEngineVersion;signature_version=$s.AntivirusSignatureVersion;
signature_updated_at=$s.AntivirusSignatureLastUpdated.ToUniversalTime().ToString('o');
checked_at=[DateTime]::UtcNow.ToString('o');executable=$exe} | ConvertTo-Json -Compress
'''


def protect(data, decrypt=False, machine=False):
    """DPAPI current-user protection; never a plaintext credentials file."""
    if os.name != 'nt':raise OSError('Windows required')
    from ctypes import wintypes
    class Blob(ctypes.Structure):
        _fields_ = [('size', wintypes.DWORD), ('data', ctypes.POINTER(ctypes.c_ubyte))]
    buffer = (ctypes.c_ubyte * len(data)).from_buffer_copy(data)
    src, dst = Blob(len(data), buffer), Blob()
    crypt = ctypes.WinDLL('crypt32', use_last_error=True)
    kernel = ctypes.WinDLL('kernel32', use_last_error=True)
    kernel.LocalFree.argtypes = [ctypes.c_void_p]
    kernel.LocalFree.restype = ctypes.c_void_p
    fn = crypt.CryptUnprotectData if decrypt else crypt.CryptProtectData
    fn.argtypes = [ctypes.POINTER(Blob), ctypes.c_void_p, ctypes.POINTER(Blob), ctypes.c_void_p, ctypes.c_void_p, wintypes.DWORD, ctypes.POINTER(Blob)]
    fn.restype = wintypes.BOOL
    if not fn(ctypes.byref(src), None, None, None, None, 1 | (4 if machine and not decrypt else 0), ctypes.byref(dst)):raise OSError('Windows credential protection unavailable')
    try:return ctypes.string_at(dst.data, dst.size)
    finally:
        ctypes.memset(dst.data, 0, dst.size)
        kernel.LocalFree(dst.data)


def defender_status():
    shell = Path(os.environ['SystemRoot']) / 'System32/WindowsPowerShell/v1.0/powershell.exe'
    run = subprocess.run([str(shell), '-NoProfile', '-NonInteractive', '-Command', STATUS_COMMAND],
        stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=8, check=False)
    if run.returncode or len(run.stdout) > 8192:raise ValueError('DEFENDER_STATUS_UNAVAILABLE')
    value = json.loads(run.stdout.decode('utf-8-sig'))
    if value.get('service_enabled') is not True or value.get('antivirus_enabled') is not True:raise ValueError('DEFENDER_NOT_ENABLED')
    executable = value.pop('executable')
    if not isinstance(executable, str) or not Path(executable).is_file():raise ValueError('DEFENDER_NOT_FOUND')
    return value, executable


def credential(path):
    raw=protect(Path(path).read_bytes(),decrypt=True).decode('ascii')
    value={'host':HOST,'key':raw} if re.fullmatch('[0-9a-f]{64}',raw) else json.loads(raw)
    if not isinstance(value,dict) or set(value)!={'host','key'} or not isinstance(value['key'],str) or not re.fullmatch('[0-9a-f]{64}',value['key']):raise ValueError('INVALID_SCANNER_CREDENTIAL')
    validate_host(value['host'])
    return value


def validate_host(host):
    if not HOST or host!=HOST or not re.fullmatch(r'[a-z0-9.-]+',host):raise ValueError('UNAPPROVED_SCANNER_HOST')


def exchange(key, action, payload, host=HOST):
    validate_host(host)
    connection = http.client.HTTPSConnection(host, timeout=12)
    try:
        connection.request('POST', '/api/scanner/' + action, json.dumps(payload).encode(),
            {'Authorization': 'Bearer ' + key, 'Content-Type': 'application/json', 'Connection': 'close'})
        response = connection.getresponse()
        if response.status != 200:raise ValueError('SCANNER_SERVER_REFUSED_' + str(response.status))
        raw = response.read(12 * 1024 * 1024 + 1)
        if len(raw) > 12 * 1024 * 1024:raise ValueError('SCANNER_RESPONSE_LIMIT')
        return json.loads(raw)
    finally:connection.close()


def scan_job(job, before, executable):
    if not isinstance(job, dict) or set(job) != {'id', 'sha256', 'bytes', 'base64'}:raise ValueError('INVALID_SCAN_JOB')
    if not isinstance(job['id'], str) or not re.fullmatch('[0-9a-f]{64}', job['id']):raise ValueError('INVALID_SCAN_ID')
    if type(job['bytes']) is not int or not 0 < job['bytes'] <= MAX_BYTES:raise ValueError('INVALID_SCAN_SIZE')
    if not isinstance(job['base64'], str) or len(job['base64']) > 4 * ((MAX_BYTES + 2) // 3):raise ValueError('INVALID_SCAN_BODY')
    raw = base64.b64decode(job['base64'], validate=True)
    if len(raw) != job['bytes'] or hashlib.sha256(raw).hexdigest() != job['sha256']:raise ValueError('SCAN_HASH_MISMATCH')
    code, unchanged = -1, False
    with tempfile.TemporaryDirectory(prefix='CMMS_SCAN_') as directory:
        path = Path(directory) / 'scan.bin'
        path.write_bytes(raw)
        try:
            run = subprocess.run([executable, '-Scan', '-ScanType', '3', '-File', str(path), '-DisableRemediation'],
                stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=20, check=False)
            code = run.returncode
            unchanged = path.read_bytes() == raw
        except (OSError, subprocess.TimeoutExpired):pass
    after, after_executable = defender_status()
    context_changed=any(after[k] != before[k] for k in ('engine_version', 'signature_version'))
    if after_executable != executable or context_changed:
        code, unchanged = -1, False
    return {'id': job['id'], 'sha256': job['sha256'], 'bytes': job['bytes'], 'exit_code': code,
        'unchanged': unchanged, 'evidence': after,**({'context_changed':True} if context_changed else {})}


def heartbeat(key, stop, host=HOST):
    while not stop.is_set():
        try:
            proof, _ = defender_status()
            exchange(key, 'heartbeat', {'evidence': proof},host)
        except (OSError, ValueError, subprocess.SubprocessError, KeyError, TypeError, http.client.HTTPException):pass
        stop.wait(5)


def main():
    parser = argparse.ArgumentParser(description='CMMS Windows Defender bridge')
    parser.add_argument('--config', required=True)
    args = parser.parse_args()
    configured=credential(args.config);key=configured['key'];host=configured['host']
    print('CMMS: may quet Windows dang ket noi. Giu cua so nay mo; Ctrl+C de dung.', flush=True)
    stop = threading.Event()
    threading.Thread(target=heartbeat, args=(key, stop,host), daemon=True).start()
    last_error = None
    while True:
        try:
            proof, executable = defender_status()
            response = exchange(key, 'poll', {'evidence': proof},host)
            if not isinstance(response, dict) or set(response) != {'job'}:raise ValueError('INVALID_SERVER_RESPONSE')
            if response['job'] is not None:
                result = scan_job(response['job'], proof, executable)
                accepted = exchange(key, 'result', result,host)
                if accepted != {'accepted': True}:raise ValueError('RESULT_NOT_ACCEPTED')
                print('Da tra ket qua quet: ' + ('khong phat hien' if result['exit_code'] == 0 and result['unchanged'] else 'chua xac nhan an toan'), flush=True)
            elif last_error is not None:print('Ket noi may quet da phuc hoi.', flush=True)
            last_error = None
        except (OSError, ValueError, subprocess.SubprocessError, KeyError, TypeError, http.client.HTTPException) as exc:
            error = type(exc).__name__
            if last_error != error:print('Chua ket noi/quet duoc; tep tren may chu van bi chan. Thu lai sau 5 giay. (' + error + ')', flush=True)
            last_error = error
        time.sleep(2 if last_error is None else 5)


if __name__ == '__main__':
    try:main()
    except KeyboardInterrupt:print('Da dung may quet. He thong khong tu bo cach ly.')
    except Exception:raise SystemExit('Khong khoi dong duoc may quet; kiem tra Windows va cau hinh da cap.')
