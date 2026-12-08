# SCUBAS service. Build from the repository root:  docker build -f services/scubas/Dockerfile .
FROM python:3.12-slim
ARG SCUBAS_COMMIT=dd4ee93bde5b121909d0843b6688230b4e6a04f6
ARG GIT_SHA=dev
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 HOME=/tmp MPLBACKEND=Agg MPLCONFIGDIR=/tmp/mpl \
    OMP_NUM_THREADS=1 OPENBLAS_NUM_THREADS=1 \
    SCUBAS_COMMIT=${SCUBAS_COMMIT} GIT_SHA=${GIT_SHA} SCUBAS_EXAMPLES=/srv/scubas-examples
WORKDIR /srv
# SCUBAS pinned to a commit from GitHub; the same tarball supplies the TAT-8 example and its
# 1989 magnetometer files (examples/network_1989.py, examples/datasets/1989)
ADD https://github.com/shibaji7/SCUBAS/archive/${SCUBAS_COMMIT}.tar.gz /tmp/scubas.tar.gz
RUN pip install --no-cache-dir /tmp/scubas.tar.gz "fastapi==0.165.*" "uvicorn[standard]==0.56.*" "redis==8.*" \
 && mkdir -p /srv/scubas-examples \
 && tar -xzf /tmp/scubas.tar.gz -C /srv/scubas-examples --strip-components=2 \
      "SCUBAS-${SCUBAS_COMMIT}/examples/network_1989.py" "SCUBAS-${SCUBAS_COMMIT}/examples/datasets/1989" \
 && rm /tmp/scubas.tar.gz
COPY common/research_api_common /srv/research_api_common
COPY services/scubas/app.py /srv/app.py
USER nobody
EXPOSE 8000
HEALTHCHECK --interval=30s --timeout=5s CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/scubas/health')"
CMD ["uvicorn", "app:app", "--host", "0.0.0.0", "--port", "8000", "--proxy-headers", "--forwarded-allow-ips", "*", "--workers", "2"]
