FROM python:3.13-slim-bookworm@sha256:f0fa218d5b06f9b9235024fa061cde2cb141f726de52134471053d2d9b5324a3 AS core
ENV PYTHONUTF8=1 PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 HOME=/tmp
WORKDIR /opt/cmms
COPY requirements-web.lock ./
COPY ci/requirements-runtime.lock ci/
RUN python -m pip install --no-cache-dir --only-binary=:all: -c ci/requirements-runtime.lock -r requirements-web.lock && python -m pip check
RUN groupadd -g 10001 cmms && useradd -u 10001 -g cmms -M cmms && install -d -m 0700 -o cmms -g cmms /var/data/cmms
COPY app.py web.py ./
COPY cmms/ cmms/
COPY static/ static/
COPY assets/ assets/
COPY config/ config/
COPY sources/ sources/
COPY templates/ templates/
COPY deploy/runtime.py deploy/
COPY tools/admin.py tools/
USER 10001:10001
HEALTHCHECK --interval=10s --timeout=4s --start-period=15s --retries=5 CMD python -c "import os,urllib.request; urllib.request.urlopen('http://127.0.0.1:'+os.environ['PORT']+'/api/health',timeout=3)"
FROM core AS demo
COPY demo/ demo/
CMD ["python","-m","demo"]
FROM demo AS check
# This target runs CLI tests. Its exit status is authoritative and it serves no HTTP port.
HEALTHCHECK NONE
USER root
COPY requirements-test.txt ./
RUN python -m pip install --no-cache-dir --only-binary=:all: -r requirements-test.txt
USER 10001:10001
COPY tests/ tests/
CMD ["python","-m","unittest","discover","-s","tests","-v"]
FROM core AS runtime
CMD ["python","web.py","--receipt","/tmp/ready.json"]
