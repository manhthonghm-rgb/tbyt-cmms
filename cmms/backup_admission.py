"""Dedicated backup admission, independent of HTTP/export and SQLite writer locks."""
import errno
import os
from pathlib import Path
import stat

from .service import Error


class BackupAdmission:
    def __init__(self, db_path):
        self.db = Path(db_path).resolve()
        self.fd = None

    def acquire(self):
        if self.fd is not None:
            return
        # SQLite database hard links have no unique sidecar namespace. Fail closed
        # rather than admit parallel backups through two different path aliases.
        database = self.db.stat()
        if not stat.S_ISREG(database.st_mode) or database.st_nlink != 1:
            raise ValueError('BACKUP_UNSAFE_DATABASE_PATH')
        path = self.db.with_name(self.db.name + '.backup-admission.lock')
        if path.is_symlink():
            raise ValueError('BACKUP_UNSAFE_ADMISSION_LOCK')
        fd = os.open(path, os.O_RDWR | os.O_CREAT | getattr(os, 'O_NOFOLLOW', 0), 0o600)
        try:
            info = os.fstat(fd)
            named = path.lstat()
            if (not stat.S_ISREG(info.st_mode) or info.st_nlink != 1
                    or not stat.S_ISREG(named.st_mode)
                    or (info.st_dev, info.st_ino) != (named.st_dev, named.st_ino)):
                raise ValueError('BACKUP_UNSAFE_ADMISSION_LOCK')
            if os.name == 'posix':
                import fcntl
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            elif os.name == 'nt':
                import msvcrt
                # Windows permits locking a byte beyond EOF; never truncate or
                # unlink the stable sidecar while another process can hold it.
                os.lseek(fd, 0, os.SEEK_SET)
                msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
            else:
                raise ValueError('BACKUP_ADMISSION_PLATFORM_UNSUPPORTED')
        except OSError as error:
            os.close(fd)
            if error.errno in (errno.EACCES, errno.EAGAIN, errno.EDEADLK):
                raise Error('BACKUP_BUSY', 429) from error
            raise
        except BaseException:
            os.close(fd)
            raise
        self.fd = fd

    def release(self):
        if self.fd is not None:
            os.close(self.fd)
            self.fd = None
