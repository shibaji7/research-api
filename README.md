# research-api

Web services for Shibaji Chakraborty's open-source space-weather research code, plus the server
setup that runs them next to the website <https://shibajichakraborty.science>.

**Free to use, rate-limited (60 requests per minute per address).** Every response carries a
`provenance` block: package, version, commit, the function called, the data source, and the
paper to cite. Nothing here re-implements a model; each service calls the published package.

| Service | Base path | Package | Status |
|---|---|---|---|
| XRAP: solar-flare HF absorption | `/xrap/v1/` ([docs](https://api.shibajichakraborty.science/xrap/docs)) | [XRAP](https://github.com/shibaji7/XRAP) | built |
| SCUBAS: submarine-cable voltage | `/scubas/v1/` ([docs](https://api.shibajichakraborty.science/scubas/docs)) | [SCUBAS](https://github.com/shibaji7/SCUBAS) | built |
| GeoPulse: Earth conductivity and grid GIC | `/geopulse/v1/` ([docs](https://api.shibajichakraborty.science/geopulse/docs)) | [GeoPulse](https://github.com/shibaji7/geopulse) | built |
| skymamba: HF rays in 1-D and 2-D | `/skymamba/v1/` ([docs](https://api.shibajichakraborty.science/skymamba/docs)) | [skymamba](https://github.com/shibaji7/skymamba) | built |
| raidpy | | | 2027 |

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

## SCUBAS endpoints

| Endpoint | What it returns |
|---|---|
| `GET /scubas/v1/profiles` | The built-in Ocean-Earth conductivity profiles (layers, thickness, conductivity) |
| `GET /scubas/v1/events` | Bundled published events: the TAT-8 cable in the March 1989 storm, with its sections |
| `GET /scubas/v1/events/tat8-1989?start=&end=&step=2` | SCUBAS run as in its `examples/network_1989.py`: E-field and voltage per section, end potentials, total cable voltage, peak |
| `POST /scubas/v1/cable` | Your own sections (coordinates, profile, driving magnetometer) under the bundled event |

Magnetometer data: FRD (USGS), STJ (NRCan), HAD (BGS) via INTERMAGNET, as shipped with SCUBAS.
Upload of your own 1-minute data is planned. SCUBAS pinned to commit `dd4ee93`.

```bash
curl -X POST https://api.shibajichakraborty.science/scubas/v1/cable -H 'Content-Type: application/json' -d '{
  "sections": [{"id": "A", "profile": "CS_W", "station": "FRD",
                "start": {"lat": 39.6, "lon": -74.33}, "end": {"lat": 38.79, "lon": -72.62}}]}'
```

Cite: Chakraborty, S., et al. (2022), Frontiers in Physics, 10, 1022475, doi:10.3389/fphy.2022.1022475.

## GeoPulse endpoints

| Endpoint | What it returns |
|---|---|
| `GET /geopulse/v1/earth-models` | Built-in 1-D Earth conductivity models |
| `GET /geopulse/v1/earth-models/{id}/impedance?fmin=&fmax=&n=` | Plane-wave surface impedance, phase, apparent resistivity |
| `GET /geopulse/v1/benchmarks/horton2012?e_north=&e_east=` | GIC into each substation of the EPRI21 test grid for a uniform field (V/km), next to Horton et al. (2012) Table VII |

GeoPulse's example case studies are not served: most of them use synthetic stand-ins for
magnetometer data. GeoPulse pinned to commit `d0d5546` (0.3.0a3).

Cite: Horton, R., et al. (2012), IEEE Trans. Power Delivery, 27(4), 2368-2373, doi:10.1109/TPWRD.2012.2206407, for the benchmark;
GeoPulse (github.com/shibaji7/geopulse) for the code.

## skymamba endpoints

| Endpoint | What it returns |
|---|---|
| `GET /skymamba/v1/vertical?lat=&lon=&time=&f107=&fmin=&fmax=&df=` | 1-D: O and X ionogram (virtual and true height), critical frequencies, density profile |
| `GET /skymamba/v1/rays2d?freq=&azimuth=&elev_min=&elev_max=&elev_step=&lat=&lon=&time=&f107=` | 2-D: a fan of up to 60 rays in one vertical plane, where each lands, and the ionosphere behind them |

`model=iri` (default; PyIRI monthly climatology) or `model=chapman` with `fof2`, `hmf2`, `scale`. The package's own accuracy
warnings are passed on in `warnings`. Limit: 30 requests per minute per address, one run at a time (503 when busy). Rays in three
dimensions are not served. skymamba 0.1.0 from PyPI; alpha, checked against theory and not yet against measurements
([known limits](https://skymamba.readthedocs.io/en/stable/user/limits/)).

```bash
curl "https://api.shibajichakraborty.science/skymamba/v1/rays2d?freq=14&azimuth=60&lat=32&lon=-100&time=2024-04-08T18:00Z"
```

Cite: Chakraborty, S. (2026), skymamba [Computer software], https://github.com/shibaji7/skymamba; for IRI, Forsythe et al. (2024), doi:10.1029/2023SW003739.

## Website extras on the same server

- **Contact**: `/contact.html` shows an email address (encoded in the page, decoded in the browser); no form.
- **Analytics**: Cloudflare Web Analytics (cookie-free, hosted by Cloudflare, so nothing runs here). The website's
  `/stats.js` loads Cloudflare's beacon when `CF_BEACON_TOKEN` is set; empty means analytics off. Read the numbers
  in the Cloudflare dashboard > Analytics & Logs > Web Analytics.

## Layout

```
compose.yml        Caddy + website + one container per service + Redis
Caddyfile          HTTPS (on the server), routing by name, compression, security headers
common/            shared FastAPI pieces: provenance, Redis cache, rate limit, errors
services/xrap/     app.py, Dockerfile (XRAP pinned to a commit), tests/
services/scubas/   app.py, Dockerfile (SCUBAS and its 1989 example data pinned to a commit), tests/
services/geopulse/ app.py, Dockerfile (GeoPulse and its Horton benchmark pinned to a commit), tests/
services/skymamba/ app.py, Dockerfile (skymamba pinned to its PyPI release), tests/
.github/workflows/ unit tests, live test, the full stack checked through Caddy, and the ops scripts on a fresh Ubuntu VM
ops/               server runbook and scripts: bootstrap, deploy, check (see ops/README.md)
```

## Run

Tests and a single service, without Docker:

```bash
python -m venv --system-site-packages .venv && .venv/bin/pip install -r services/xrap/requirements-test.txt
cd services/xrap && ../../.venv/bin/python -m pytest -q tests
PYTHONPATH=../../common ../../.venv/bin/uvicorn app:app --port 8000   # http://localhost:8000/xrap/docs
```

SCUBAS and GeoPulse tests need the model data from their repositories:
`SCUBAS_EXAMPLES=<SCUBAS checkout>/examples` and `GEOPULSE_BENCHMARKS=<GeoPulse checkout>/benchmarks`.

The whole stack (needs Docker; the website repo checked out next to this one):

```bash
docker compose up --build      # http://localhost , http://api.localhost/xrap/docs
```

On the server, a `.env` (see `.env.example`) sets the real domain names; Caddy then obtains HTTPS
certificates itself. Setting up and updating the server: [ops/README.md](ops/README.md).

## Rules

Only packages and data marked public; no partner or embargoed studies; inputs validated and
capped; containers run as non-root with read-only file systems; no personal data stored.

Licence: MIT.
