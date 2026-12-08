# XRAP service. Build from the repository root:  docker build -f services/xrap/Dockerfile .
FROM python:3.12-slim
ARG XRAP_COMMIT=3294843440dcc8a5fe5510730c36bb827f39999e
ARG GIT_SHA=dev
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 \
    HOME=/tmp XRAP_CACHE=/tmp/xrap-cache SUNPY_CONFIGDIR=/tmp/sunpy \
    XRAP_COMMIT=${XRAP_COMMIT} GIT_SHA=${GIT_SHA}
WORKDIR /srv
# XRAP pinned to a commit from GitHub (tarball, so no git in the image; version set for setuptools_scm)
RUN SETUPTOOLS_SCM_PRETEND_VERSION_FOR_XRAP="0.1+g${XRAP_COMMIT%${XRAP_COMMIT#???????}}" \
    pip install --no-cache-dir "xrap[netcdf] @ https://github.com/shibaji7/XRAP/archive/${XRAP_COMMIT}.tar.gz" \
      "sunpy[net,timeseries,visualization]" \
      "fastapi==0.165.*" "uvicorn[standard]==0.56.*" "redis==8.*"
COPY common/research_api_common /srv/research_api_common
COPY services/xrap/app.py /srv/app.py
USER nobody
EXPOSE 8000
HEALTHCHECK --interval=30s --timeout=5s CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/xrap/health')"
CMD ["uvicorn", "app:app", "--host", "0.0.0.0", "--port", "8000", "--proxy-headers", "--forwarded-allow-ips", "*", "--workers", "2"]
