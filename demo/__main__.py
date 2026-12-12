"""Run only inside the disposable demo container."""
import os
import tempfile
from pathlib import Path
from cmms.deployment import OperationalHTTPServer
from .seed import seed, PASSWORD
import app

def main():
    if os.getenv('CMMS_DEMO') != 'isolated' or not Path('/.dockerenv').is_file():
        raise SystemExit('Run docker compose --profile demo up demo')
    os.umask(0o077)
    with tempfile.TemporaryDirectory(dir='/tmp', prefix='CMMS_OP_FIXTURE_CONTRACTS_') as root:
        f = seed(Path(root))
        handler=app.make_handler(f['db'],storage=f['storage'],inspection_objects_trial=True)
        port=int(os.getenv('PORT','18791'))
        class Demo(handler):
            def do_GET(self):
                # Stateless welcome page. Authentication and all data routes stay in the original handler.
                if self.path == '/welcome' and self.headers.get_all('Host') == [f'127.0.0.1:{port}']:
                    return self.send(('<!doctype html><html lang="vi"><meta charset="utf-8">'
                        '<title>CMMS Community</title><link rel="stylesheet" href="/style.css">'
                        '<main class="panel panel-body"><h1>CMMS Community</h1>'
                        '<p>Chỉ dùng dữ liệu giả lập. Synthetic data only.</p>'
                        '<a class="btn primary" href="/">Mở bản minh họa</a></main></html>').encode(),
                        ctype='text/html; charset=utf-8')
                return super().do_GET()
        with OperationalHTTPServer(('0.0.0.0',port),Demo) as server:
            with Path('/tmp/demo-pass').open('x') as out:
                out.write(PASSWORD+'\n')
            print('Synthetic demo ready. Read the password inside this container only.',flush=True)
            server.serve_forever()
if __name__=='__main__':
    main()
