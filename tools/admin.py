"""Offline administrator actions. No credentials or policy grants."""
import argparse
import os
from pathlib import Path
from cmms.backup import backup_database, restore_database
from cmms.lifecycle_migration import migrate_production
from cmms.contracts_migration import migrate_production as contracts
from cmms.parts_release import prepare_parts_release
from cmms.assignment import initialize
from cmms.auth import actor
from cmms.db import connect,verify_audit

def main():
    os.umask(0o077)
    p=argparse.ArgumentParser()
    p.add_argument('action',choices=['backup','restore-copy','lifecycle','contracts','assignment','parts'])
    p.add_argument('--actor')
    p.add_argument('--authorization')
    p.add_argument('--release')
    p.add_argument('--backup',type=Path)
    p.add_argument('--target',type=Path)
    p.add_argument('--policy',type=Path)
    a=p.parse_args()
    root=Path(os.environ['CMMS_DATA_ROOT']).resolve()
    db=root/'cmms.sqlite3'
    if not db.is_file() or db.is_symlink():p.error('Current database required')
    if a.action=='restore-copy':
        if not a.target or a.target.exists() or not a.backup or not a.backup.is_file():p.error('New target and existing backup required')
        print(restore_database(a.backup,a.target,current_db=db))
        return
    if not a.actor:p.error('Actor ID required')
    with connect(db) as c:
        actor(c,a.actor,'backup')
        verify_audit(c)
    folder=root/'backups'
    if a.action=='backup':
        print(backup_database(db,folder,a.actor))
        return
    if not a.authorization or not a.release:p.error('Provide approval and release references')
    if a.action=='parts':
        if not a.policy:p.error('Private backup policy required')
        print(prepare_parts_release(db,a.policy,a.release))
    elif a.action=='assignment':
        from cmms.db import audit
        from cmms.lifecycle_migration import require_production
        with connect(db) as c:
            require_production(c)
            actor(c,a.actor,'auth_manage')
        backup_database(db,folder,a.actor)
        initialize(db)
        with connect(db) as c:
            audit(c,a.actor,'ASSIGNMENT_SCHEMA','assignment',None,{'ref':a.authorization,'release':a.release})
    else:
        print((contracts if a.action=='contracts' else migrate_production)(db,folder,a.actor,a.authorization,a.release))
if __name__=='__main__':main()
