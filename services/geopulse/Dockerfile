# GeoPulse service. Build from the repository root:  docker build -f services/geopulse/Dockerfile .
FROM python:3.12-slim
ARG GEOPULSE_COMMIT=d0d5546cc881f325d9e29f4dce077dac5878e369
ARG GIT_SHA=dev
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 HOME=/tmp MPLBACKEND=Agg MPLCONFIGDIR=/tmp/mpl \
    OMP_NUM_THREADS=1 OPENBLAS_NUM_THREADS=1 \
    GEOPULSE_COMMIT=${GEOPULSE_COMMIT} GIT_SHA=${GIT_SHA} GEOPULSE_BENCHMARKS=/srv/geopulse-benchmarks
WORKDIR /srv
# GeoPulse pinned to a commit from GitHub; the same tarball supplies benchmarks/horton2012
ADD https://github.com/shibaji7/geopulse/archive/${GEOPULSE_COMMIT}.tar.gz /tmp/geopulse.tar.gz
RUN pip install --no-cache-dir /tmp/geopulse.tar.gz "fastapi==0.165.*" "uvicorn[standard]==0.56.*" "redis==8.*" \
 && mkdir -p /srv/geopulse-benchmarks \
 && tar -xzf /tmp/geopulse.tar.gz -C /srv/geopulse-benchmarks --strip-components=2 "geopulse-${GEOPULSE_COMMIT}/benchmarks/horton2012" \
 && rm /tmp/geopulse.tar.gz
COPY common/research_api_common /srv/research_api_common
COPY services/geopulse/app.py /srv/app.py
USER nobody
EXPOSE 8000
HEALTHCHECK --interval=30s --timeout=5s CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/geopulse/health')"
CMD ["uvicorn", "app:app", "--host", "0.0.0.0", "--port", "8000", "--proxy-headers", "--forwarded-allow-ips", "*", "--workers", "2"]
