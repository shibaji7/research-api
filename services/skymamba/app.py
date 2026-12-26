"""skymamba service: HF rays in one and two dimensions, from Shibaji Chakraborty's skymamba package.

Every number comes from the public release of skymamba on PyPI (https://github.com/shibaji7/skymamba). Two questions are answered:

- ``vertical`` (1-D): a wave that goes straight up. O and X ionogram, true heights, critical frequencies.
- ``rays2d`` (2-D): a fan of rays in one great-circle plane, without the magnetic field.

The ionosphere is PyIRI (monthly climatology) or one Chapman layer that the caller describes. Warnings of the package
(for example: "trace in three dimensions") are passed on in ``warnings``. Rays in three dimensions are not served.

    uvicorn app:app --port 8000          # then /skymamba/docs
"""

from __future__ import annotations

import datetime as dt
import json
import threading
import warnings
from contextlib import contextmanager
from typing import Literal

import numpy as np
from fastapi import FastAPI, HTTPException, Query, Request
from fastapi.responses import JSONResponse

import skymamba
from skymamba.contracts import Mode, RayStatus
from skymamba.errors import PropagationError, PropagationWarning
from skymamba.ionosphere.analytic import ChapmanLayer
from skymamba.ionosphere.magnetic_field import IgrfField
from skymamba.ionosphere.medium import ProfileMedium
from skymamba.ionosphere.models.iri import iri_grid
from skymamba.raytrace.ray2d import trace_plane
from skymamba.raytrace.vertical import ionogram, layer_peaks
from skymamba.tools.geo import destination, distance_km
from skymamba.units import plasma_frequency_hz

from research_api_common import UpstreamError, cached, clean, install, provenance

SERVICE = "skymamba"
REPO = "https://github.com/shibaji7/skymamba"
DOCS = "https://skymamba.readthedocs.io/en/stable/"
CITE = (
    f"Chakraborty, S. (2026). skymamba: HF radio propagation through a structured ionosphere (version {skymamba.__version__}) "
    "[Computer software]. https://github.com/shibaji7/skymamba"
)
CITE_IRI = "Forsythe et al. (2024), PyIRI, Space Weather, 22, e2023SW003739, doi:10.1029/2023SW003739"
CITE_IGRF = "Alken et al. (2021), IGRF, Earth, Planets and Space, 73, 49"

MAX_RAYS = 60
MAX_FREQS = 250
RANGE_KM = 3500.0  # rays are followed this far along the ground
MAX_LAT = 78.0  # the latitude-longitude grid of the ionosphere gets too coarse nearer to a pole
ALT_KM = np.arange(64.0, 601.0, 4.0)
TOP_KM = 600.0
BUSY_S = 25.0

app = FastAPI(
    title="skymamba: HF ray tracing in 1-D and 2-D",
    version="1",
    description=(
        "HF radio rays through the ionosphere from the skymamba package: vertical sounding (O and X) and fans of rays in one "
        "vertical plane. Free to use and rate-limited. Every response has a `provenance` block naming the code, version, inputs "
        "and what to cite. skymamba is alpha software: it is checked against theory, not yet against measurements. "
        f"Known limits: {DOCS}user/limits/"
    ),
    docs_url=f"/{SERVICE}/docs",
    openapi_url=f"/{SERVICE}/openapi.json",
    redoc_url=None,
)
install(app, SERVICE, per_minute=30)


@app.exception_handler(PropagationError)
async def refused(_: Request, e: PropagationError):
    return JSONResponse({"error": "not_computable", "detail": str(e)}, status_code=422)


# One run at a time: the server has one core, and `warnings.catch_warnings` is not safe between threads.
_run = threading.Lock()


@contextmanager
def one_run():
    if not _run.acquire(timeout=BUSY_S):
        raise UpstreamError("The service is busy with other runs. Try again in a moment.", status=503, code="busy")
    try:
        with warnings.catch_warnings(record=True) as seen:
            warnings.simplefilter("ignore")
            warnings.simplefilter("always", PropagationWarning)
            yield seen
    finally:
        _run.release()


def told(seen) -> list[str]:
    return sorted({f"{w.category.__name__}: {w.message}" for w in seen})


# ── the ionosphere ───────────────────────────────────────────────────────────


def when(text: str) -> dt.datetime:
    try:
        t = dt.datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError as e:
        raise HTTPException(422, f"Bad time {text!r}; use ISO format, e.g. 2024-04-08T18:00Z") from e
    t = t if t.tzinfo is None else t.astimezone(dt.timezone.utc).replace(tzinfo=None)
    if not dt.datetime(1960, 1, 1) <= t < dt.datetime(2030, 1, 1):
        raise HTTPException(422, "time must lie between 1960 and 2029 (the magnetic field model ends in 2030)")
    return t.replace(second=0, microsecond=0)


def iri_box(t: dt.datetime, lats: np.ndarray, lons: np.ndarray, f107: float):
    """PyIRI on a latitude-longitude box around the points (longitudes unwrapped), with at most about 30 x 40 columns."""
    lo, hi = lats.min() - 4.0, lats.max() + 4.0
    west, east = lons.min() - 4.0, lons.max() + 4.0
    lat = np.linspace(lo, hi, max(4, int(np.ceil((hi - lo) / 2.0)) + 1))
    lon = np.linspace(west, east, max(4, min(40, int(np.ceil((east - west) / 2.0)) + 1)))
    return iri_grid([t], lat, lon, ALT_KM, f107=f107)


def describe(model: str, t: dt.datetime, f107: float, fof2: float, hmf2: float, scale: float) -> dict:
    if model == "iri":
        return {"model": "iri", "time": f"{t:%Y-%m-%dT%H:%MZ}", "f107_12month_mean": f107,
                "note": "Monthly median climatology, not the state of that day; without sporadic E"}
    return {"model": "chapman", "fof2_mhz": fof2, "hmf2_km": hmf2, "scale_km": scale, "note": "One Chapman layer, the same everywhere"}


def prov(function: str, model: str, field: bool) -> dict:
    data = "PyIRI (International Reference Ionosphere, computed)" if model == "iri" else "Chapman layer from the request"
    cite = CITE + (f"; {CITE_IRI}" if model == "iri" else "")
    if field:
        data, cite = data + "; magnetic field IGRF-14", cite + f"; {CITE_IGRF}"
    return provenance("skymamba", function, data, cite, repo=REPO)


def peak_density(fof2_mhz: float) -> float:
    return (fof2_mhz * 1e6 / float(plasma_frequency_hz(1.0))) ** 2


def r(a, nd: int = 2) -> list:
    return [None if not np.isfinite(v) else round(float(v), nd) for v in np.asarray(a, dtype=float).ravel()]


# ── parameters shared by both ────────────────────────────────────────────────

LAT = Query(40.0, ge=-MAX_LAT, le=MAX_LAT, description="Latitude of the transmitter, degrees")
LON = Query(-80.0, ge=-180, le=360, description="Longitude of the transmitter, degrees east")
MODEL = Query("iri", description="Ionosphere: PyIRI climatology, or one Chapman layer")
TIME = Query("2024-04-08T18:00Z", description="UTC, ISO format (for iri, and for the magnetic field)")
F107 = Query(150.0, ge=60, le=300, description="12-month mean of F10.7, solar flux units (iri only)")
FOF2 = Query(9.0, ge=2, le=20, description="Critical frequency of the layer, MHz (chapman only)")
HMF2 = Query(300.0, ge=200, le=450, description="Height of its peak, km (chapman only)")
SCALE = Query(50.0, ge=20, le=100, description="Its scale height, km (chapman only)")


# ── endpoints ────────────────────────────────────────────────────────────────


@app.get(f"/{SERVICE}", include_in_schema=False)
def index():
    return {"service": SERVICE, "docs": f"/{SERVICE}/docs", "endpoints": [f"/{SERVICE}/v1/vertical", f"/{SERVICE}/v1/rays2d"],
            "limits": f"{DOCS}user/limits/", "cite": CITE}


@app.get(f"/{SERVICE}/v1/vertical", summary="1-D: ionogram and critical frequencies straight up (O and X)")
def vertical(
    lat: float = LAT, lon: float = LON, model: Literal["iri", "chapman"] = MODEL, time: str = TIME, f107: float = F107,
    fof2: float = FOF2, hmf2: float = HMF2, scale: float = SCALE,
    fmin: float = Query(1.8, ge=1.7, le=25, description="Lowest frequency, MHz"),
    fmax: float = Query(16.0, ge=2, le=30, description="Highest frequency, MHz"),
    df: float = Query(0.1, ge=0.02, le=1, description="Frequency step, MHz"),
):
    t = when(time)
    if fmin >= fmax:
        raise HTTPException(422, "fmin must be below fmax")
    freqs = np.round(np.arange(fmin, fmax + 1e-9, df), 4)
    if freqs.size > MAX_FREQS:
        raise HTTPException(422, f"At most {MAX_FREQS} frequencies; raise df")
    lon = (lon + 180.0) % 360.0 - 180.0

    def compute():
        with one_run() as seen:
            field = IgrfField(t)
            if model == "iri":
                medium = iri_box(t, np.array([lat]), np.array([lon]), f107).to_medium(b_enu_t=field)
            else:
                alt = np.arange(80.0, 601.0, 2.0)
                layer = ChapmanLayer(peak_ne_m3=peak_density(fof2), peak_km=hmf2, scale_km=scale)
                medium = ProfileMedium(alt, layer.state(lat, lon, alt).ne_m3, b_enu_t=field)
            got = ionogram(medium, freqs * 1e6, lat_deg=lat, lon_deg=lon, modes=(Mode.O, Mode.X))
            modes = {}
            for i, m in enumerate(got.modes):
                p = layer_peaks(medium, lat_deg=lat, lon_deg=lon, mode=m)
                modes[m.name.lower()] = {
                    "virtual_height_km": r(got.virtual_height_km[i]), "true_height_km": r(got.reflection_height_km[i]),
                    "status": [str(s) for s in got.status[i]],
                    "critical": [{"mhz": round(float(f) / 1e6, 3), "height_km": round(float(h), 1)}
                                 for h, f in zip(p.alt_km, p.critical_hz, strict=True)],
                }
            z = np.arange(80.0, 600.1, 5.0)
            fp = plasma_frequency_hz(medium.state(lat, lon, z).ne_m3) / 1e6
            notes = told(seen)
        return clean({
            "dimension": 1, "site": {"lat": lat, "lon": round(lon, 4)}, "ionosphere": describe(model, t, f107, fof2, hmf2, scale),
            "freq_mhz": freqs.tolist(), "modes": modes, "profile": {"alt_km": z.tolist(), "plasma_freq_mhz": r(fp, 3)},
            "notes": ["Virtual height: half the group path of the echo; null means no echo. Collisions are left out."],
            "warnings": notes, "provenance": prov("skymamba.raytrace.vertical.ionogram, layer_peaks", model, True),
        })

    key = json.dumps([lat, lon, model, str(t), *((f107,) if model == "iri" else (fof2, hmf2, scale)), fmin, fmax, df])
    return cached(f"skymamba:{skymamba.__version__}:1d:{key}", 7 * 86400, compute)


@app.get(f"/{SERVICE}/v1/rays2d", summary="2-D: a fan of rays in one great-circle plane")
def rays2d(
    freq: float = Query(14.0, ge=2, le=30, description="Frequency, MHz"),
    azimuth: float = Query(45.0, ge=0, le=360, description="Direction of the plane, degrees clockwise from north"),
    elev_min: float = Query(5.0, ge=2, le=89, description="Lowest elevation, degrees"),
    elev_max: float = Query(55.0, ge=2, le=89, description="Highest elevation, degrees"),
    elev_step: float = Query(2.5, ge=0.1, le=30, description="Step of the elevation, degrees"),
    lat: float = LAT, lon: float = LON, model: Literal["iri", "chapman"] = MODEL, time: str = TIME, f107: float = F107,
    fof2: float = FOF2, hmf2: float = HMF2, scale: float = SCALE,
):
    t = when(time)
    if elev_min > elev_max:
        raise HTTPException(422, "elev_min must not be above elev_max")
    elevations = np.round(np.arange(elev_min, elev_max + 1e-9, elev_step), 4)
    if elevations.size > MAX_RAYS:
        raise HTTPException(422, f"At most {MAX_RAYS} rays; raise elev_step")
    lon = (lon + 180.0) % 360.0 - 180.0
    x = np.linspace(0.0, RANGE_KM, 71)
    plat, plon = (np.asarray(v, dtype=float) for v in destination(lat, lon, azimuth, x))
    if model == "iri" and np.abs(plat).max() > MAX_LAT:
        raise HTTPException(422, f"The {RANGE_KM:.0f} km path passes beyond {MAX_LAT:.0f} degrees latitude; choose another azimuth or model=chapman")

    def compute():
        with one_run() as seen:
            if model == "iri":
                medium = iri_box(t, plat, np.degrees(np.unwrap(np.radians(plon))), f107).to_medium()
            else:
                medium = ChapmanLayer(peak_ne_m3=peak_density(fof2), peak_km=hmf2, scale_km=scale, top_km=TOP_KM)
            traced = trace_plane(medium, freq * 1e6, elevations, azimuth, tx_lat_deg=lat, tx_lon_deg=lon, max_ground_km=RANGE_KM)
            rays = []
            for e, ray in zip(elevations, traced, strict=True):
                along = np.asarray(distance_km(lat, lon, ray.lat_deg, ray.lon_deg), dtype=float)
                n = len(along)
                keep = np.unique(np.append(np.linspace(0, n - 1, min(n, 90)).round().astype(int), int(np.argmax(ray.alt_km))))
                down = ray.status is RayStatus.GROUND
                rays.append({
                    "elevation_deg": float(e), "status": str(ray.status),
                    "ground_range_km": round(float(along[-1]), 2) if down else None,
                    "turning_height_km": round(float(ray.meta["apex_km"]), 2) if down else None,
                    "group_path_km": round(float(ray.group_path_km[-1]), 2) if down else None,
                    "lands_at": {"lat": round(float(ray.lat_deg[-1]), 4), "lon": round(float(ray.lon_deg[-1]), 4)} if down else None,
                    "range_km": r(along[keep], 1), "alt_km": r(np.asarray(ray.alt_km)[keep], 1),
                })
            z = np.arange(80.0, TOP_KM + 0.1, 20.0)
            fp = plasma_frequency_hz(np.asarray(medium.state(plat[:, None], plon[:, None], z[None, :]).ne_m3)) / 1e6
            fp = np.broadcast_to(fp, (x.size, z.size))
            notes = told(seen)
        landed = [q["ground_range_km"] for q in rays if q["ground_range_km"] is not None]
        return clean({
            "dimension": 2, "freq_mhz": freq, "transmitter": {"lat": lat, "lon": round(lon, 4)}, "azimuth_deg": azimuth,
            "ionosphere": describe(model, t, f107, fof2, hmf2, scale), "rays": rays,
            "nearest_landing_km": min(landed) if landed else None,
            "section": {"range_km": x.tolist(), "alt_km": z.tolist(), "plasma_freq_mhz": [r(row, 2) for row in fp]},
            "notes": [
                f"One hop, followed for up to {RANGE_KM:.0f} km along the ground (then status max_length).",
                "The magnetic field and the density gradient across the plane are left out. Rays give no partial reflection, "
                "tunnelling or field strength.",
                "nearest_landing_km is the nearest landing in this fan, not an exact skip distance.",
            ],
            "warnings": notes, "provenance": prov("skymamba.raytrace.ray2d.trace_plane", model, False),
        })

    key = json.dumps([freq, azimuth, elev_min, elev_max, elev_step, lat, lon, model, *((str(t), f107) if model == "iri" else (fof2, hmf2, scale))])
    return cached(f"skymamba:{skymamba.__version__}:2d:{key}", 7 * 86400, compute)


__all__ = ["app", "skymamba"]
