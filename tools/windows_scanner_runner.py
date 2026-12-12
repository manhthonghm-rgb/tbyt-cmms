"""SYSTEM task runner; installed with an admin-only runtime and credentials directory."""
import argparse
import csv
import ctypes
import io
import json
import logging
from logging.handlers import RotatingFileHandler
import os
from pathlib import Path
import subprocess
import sys
from datetime import datetime,timezone


def main():
    parser=argparse.ArgumentParser();parser.add_argument('--config',required=True);args=parser.parse_args()
    if os.name!='nt':raise SystemExit('Windows task required')
    base=Path(__file__).resolve().parent
    config=Path(args.config).resolve()
    if config.parent!=base or config.name!='credentials.dpapi':raise SystemExit('Installed credential path required')
    logs=base/'logs';logs.mkdir(exist_ok=True)
    logger=logging.getLogger('scanner-task');logger.setLevel(logging.INFO)
    handler=RotatingFileHandler(logs/'agent.log',maxBytes=5*1024*1024,backupCount=2,encoding='utf-8')
    handler.setFormatter(logging.Formatter('%(asctime)s %(message)s'));logger.addHandler(handler)
    result=subprocess.run([str(Path(os.environ['SystemRoot'])/'System32/whoami.exe'),'/user','/fo','csv','/nh'],capture_output=True,check=True,timeout=5)
    sid=next(csv.reader(io.StringIO(result.stdout.decode('utf-8-sig'))))[1]
    if sid!='S-1-5-18':logger.error('TASK_CONTEXT_REFUSED');raise SystemExit(2)
    clock=ctypes.windll.kernel32.GetTickCount64;clock.restype=ctypes.c_ulonglong
    boot=datetime.fromtimestamp(datetime.now(timezone.utc).timestamp()-clock()/1000,timezone.utc).isoformat()
    logger.info(json.dumps({'event':'TASK_STARTED','identity':'SYSTEM','pid':os.getpid(),'estimated_boot_utc':boot,'python_isolated':True}))
    with subprocess.Popen([sys.executable,'-I','-S',str(base/'windows_scanner_agent.py'),'--config',str(config)],stdout=subprocess.PIPE,stderr=subprocess.STDOUT,text=True,encoding='utf-8',errors='replace') as child:
        for line in child.stdout:logger.info(line.rstrip())
        code=child.wait()
    logger.info(json.dumps({'event':'TASK_EXITED','code':code}))
    raise SystemExit(code)


if __name__=='__main__':main()
