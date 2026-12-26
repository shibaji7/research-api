# skymamba service. Build from the repository root:  docker build -f services/skymamba/Dockerfile .
FROM python:3.12-slim
ARG GIT_SHA=dev
# The public release from PyPI; SKYMAMBA_COMMIT is the commit of its tag v0.1.0 in github.com/shibaji7/skymamba
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 HOME=/tmp MPLBACKEND=Agg MPLCONFIGDIR=/tmp/mpl \
    OMP_NUM_THREADS=1 OPENBLAS_NUM_THREADS=1 \
    SKYMAMBA_COMMIT=36fba19add7c74f8aebc1b9e9b68b31ccfd469c1 GIT_SHA=${GIT_SHA}
WORKDIR /srv
RUN pip install --no-cache-dir "skymamba==0.1.0" "PyIRI==0.1.7" "fastapi==0.165.*" "uvicorn[standard]==0.56.*" "redis==8.*"
COPY common/research_api_common /srv/research_api_common
COPY services/skymamba/app.py /srv/app.py
USER nobody
EXPOSE 8000
HEALTHCHECK --interval=30s --timeout=5s CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/skymamba/health')"
# One worker: a run takes about 2 s of the only core and 220 MB
CMD ["uvicorn", "app:app", "--host", "0.0.0.0", "--port", "8000", "--proxy-headers", "--forwarded-allow-ips", "*", "--workers", "1"]
