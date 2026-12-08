# research-api

Web services for Shibaji Chakraborty's open-source space-weather research code, plus the server
setup that runs them next to the website <https://shibajichakraborty.science>.

**Free to use, rate-limited (60 requests per minute per address).** Every response carries a
`provenance` block: package, version, commit, the function called, the data source, and the
paper to cite. Nothing here re-implements a model; each service calls the published package.

| Service | Base path | Package | Status |
|---|---|---|---|
| XRAP: solar-flare HF absorption | `/xrap/v1/` ([docs](https://api.shibajichakraborty.science/xrap/docs)) | [XRAP](https://github.com/shibaji7/XRAP) | built |
| SCUBAS: submarine-cable voltage | `/scubas/v1/` | [SCUBAS](https://github.com/shibaji7/SCUBAS) | planned |
| GeoPulse: Earth conductivity models | `/geopulse/v1/` | GeoPulse | planned |
| raidpy, TRACE | | | 2027 |

## XRAP endpoints

| Endpoint | What it returns |
|---|---|
| `GET /xrap/v1/absorption?time=&lat=&lon=&freq=10&model=xrap` | Absorption (dB) at one place and time, with the GOES flux and solar zenith angle used |
| `GET /xrap/v1/timeseries?start=&end=&lat=&lon=&freq=&model=` | GOES flux, solar zenith angle and absorption, 1-min, window up to 3 days |
| `GET /xrap/v1/map?time=&freq=&model=&res=2` | Global absorption grid (1, 2 or 4 degrees) |
| `GET /xrap/v1/now?freq=&res=4` | Latest GOES flux and class, and the absorption map now |
| `GET /xrap/v1/flares` | Flares in the last 7 days (NOAA SWPC event list) |

`model` is `xrap` (default) or `drap2`; `freq` is 2-30 MHz. GOES/XRS data: the NOAA SWPC real-time
feed for the last 7 days, NOAA science data (via SunPy, on the flare-class scale) before that.

```bash
curl "https://api.shibajichakraborty.science/xrap/v1/absorption?time=2017-09-06T12:02Z&lat=20&lon=30&freq=10"
```

Cite: Fiori, R. A. D., Chakraborty, S., & Nikitina, L. (2022), JASTP, doi:10.1016/j.jastp.2022.105843.

## Layout

```
compose.yml        Caddy + website + one container per service + Redis
Caddyfile          HTTPS (on the server), routing by name, compression, security headers
common/            shared FastAPI pieces: provenance, Redis cache, rate limit, errors
services/xrap/     app.py, Dockerfile (XRAP pinned to a commit), tests/
.github/workflows/ unit tests, live test, and the full stack started and checked through Caddy
```

## Run

Tests and a single service, without Docker:

```bash
python -m venv --system-site-packages .venv && .venv/bin/pip install -r services/xrap/requirements-test.txt
cd services/xrap && ../../.venv/bin/python -m pytest -q tests
PYTHONPATH=../../common ../../.venv/bin/uvicorn app:app --port 8000   # http://localhost:8000/xrap/docs
```

The whole stack (needs Docker; the website repo checked out next to this one):

```bash
docker compose up --build      # http://localhost  and  http://api.localhost/xrap/docs
```

On the server, a `.env` (see `.env.example`) sets the real domain names; Caddy then obtains HTTPS
certificates itself.

## Rules

Only packages and data marked public; no partner or embargoed studies; inputs validated and
capped; containers run as non-root with read-only file systems; no personal data stored.

Licence: MIT.
