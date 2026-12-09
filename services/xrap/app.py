"""XRAP service: solar-flare HF radio absorption from Shibaji Chakraborty's XRAP package.

Every number comes from XRAP itself (https://github.com/shibaji7/XRAP) driven by GOES/XRS
soft X-ray flux: the live SWPC feed for the last 7 days, NOAA science data (via SunPy)
before that. Nothing here re-implements the model.

    uvicorn app:app --port 8000          # then /xrap/docs
"""

from __future__ import annotations

import fcntl
import json
import logging
import os
from datetime import datetime, timedelta, timezone
from typing import Literal

import numpy as np
import pandas as pd
import xarray as xr
from fastapi import FastAPI, HTTPException, Query

import requests
import xrap
import xrap.goes
from research_api_common import UpstreamError, cached, clean, install, provenance, store

SERVICE = "xrap"
CITE = "Fiori, R. A. D., Chakraborty, S., & Nikitina, L. (2022). JASTP. doi:10.1016/j.jastp.2022.105843"
REPO = "https://github.com/shibaji7/XRAP"
log = logging.getLogger("uvicorn.error")
RECENT = timedelta(days=6, hours=20)  # SWPC JSON feeds cover the last 7 days
MAX_WINDOW = timedelta(days=3)
NEAREST = timedelta(minutes=5)
DAY_TTL = 7 * 86400   # archive days do not change
EMPTY_TTL = 3600      # a day with no archive data yet may be filled later
LOCKS = "/tmp/xrap-locks"

app = FastAPI(
    title="XRAP: flare HF absorption",
    version="1",
    description=(
        "Solar-flare D-region (HF radio) absorption from the XRAP package, driven by GOES/XRS X-ray "
        "flux. Free to use and rate-limited. Every response has a `provenance` block naming the code, "
        "version, data source and the paper to cite."
    ),
    docs_url=f"/{SERVICE}/docs",
    openapi_url=f"/{SERVICE}/openapi.json",
    redoc_url=None,
)
install(app, SERVICE)

Model = Literal["xrap", "drap2"]
Freq = Query(10.0, ge=2.0, le=30.0, description="HF frequency in MHz (2-30)")
Lat = Query(..., ge=-90, le=90, description="Latitude in degrees")
Lon = Query(..., ge=-180, le=360, description="Longitude in degrees, east-positive")
ModelQ = Query("xrap", description="`xrap` (default) or `drap2` (NOAA D-RAP2 formulation in XRAP)")


# NOAA's CDN sometimes serves a cut-off gzip copy of a SWPC JSON feed (seen 2026-12-09: the 1-day
# X-ray feed two bytes short, for minutes at a time) while the uncompressed file is whole. When the
# JSON does not parse, fetch the same URL once more uncompressed.
_xrap_get_json = xrap.goes._get_json


def _get_json(url: str):
    try:
        return _xrap_get_json(url)
    except ValueError as e:  # requests' JSONDecodeError
        log.warning("SWPC JSON unreadable (%r); fetching %s uncompressed", e, url)
        r = requests.get(url, timeout=60, headers={"Accept-Encoding": "identity"})
        r.raise_for_status()
        return r.json()


xrap.goes._get_json = _get_json


# ── helpers ──────────────────────────────────────────────────────────────────


def utc(t: datetime) -> pd.Timestamp:
    ts = pd.Timestamp(t)
    return ts.tz_localize("UTC") if ts.tzinfo is None else ts.tz_convert("UTC")


def now() -> pd.Timestamp:
    return pd.Timestamp(datetime.now(timezone.utc))


def flare_class(flux: float | None) -> str | None:
    if flux is None or not np.isfinite(flux) or flux <= 0:
        return None
    for letter, base in (("X", 1e-4), ("M", 1e-5), ("C", 1e-6), ("B", 1e-7), ("A", 1e-8)):
        if flux >= base or letter == "A":
            return f"{letter}{flux / base:.1f}"
    return None


def _rows(ds, start=None, end=None) -> dict:
    t = pd.to_datetime(ds["time"].values, utc=True)
    b = ds["xrsb"].values.astype(float)
    keep = np.ones(len(t), bool) if start is None else (t >= start) & (t <= end)
    return {"t": [x.isoformat() for x in t[keep]], "b": clean([float(v) for v in b[keep]]),
            "satellite": str(ds.attrs.get("satellite", ""))}


def _drop_cached_files(day: pd.Timestamp) -> None:
    """Delete this day's downloaded archive files, e.g. one left half-written by a timed-out download."""
    root = os.environ.get("XRAP_CACHE")
    if not root or not os.path.isdir(root):
        return
    tag = f"_d{day:%Y%m%d}"
    for f in os.listdir(root):
        if tag in f:
            try:
                os.remove(os.path.join(root, f))
            except OSError:
                pass


def goes_day(day: pd.Timestamp) -> dict:
    """One UTC day of NOAA science GOES/XRS data, downloaded once and cached.

    Every archive request is split into whole days, so the map (±5 min) and the time series (±3 h)
    of one page share a single download. A per-day file lock stops the two uvicorn workers from
    downloading the same file at once (one used to read the other's half-written file), and a
    file that fails to read is deleted and fetched again once."""
    key = f"goes:sunpy:day:{day:%Y-%m-%d}"
    hit = store.get(key)
    if hit is not None:
        return json.loads(hit)
    os.makedirs(LOCKS, exist_ok=True)
    with open(os.path.join(LOCKS, f"{day:%Y%m%d}.lock"), "w") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)  # released when the file closes
        hit = store.get(key)  # the other worker may have just fetched it
        if hit is not None:
            return json.loads(hit)
        end = day + pd.Timedelta(days=1) - pd.Timedelta(seconds=1)
        for attempt in (1, 2):
            try:
                ds = xrap.fetch_goes_xrs(day.to_pydatetime(), end.to_pydatetime(), source="sunpy")
                data = _rows(ds, day, end)  # only this day, so days never overlap
                break
            except Exception as e:
                if isinstance(e, ValueError) and "no GOES/XRS" in str(e):  # XRAP: an archive gap
                    log.warning("No GOES archive data for %s: %r", day.date(), e)
                    data = {"t": [], "b": [], "satellite": ""}
                    break
                # network, SunPy search errors, an unreadable (half-written) file
                log.warning("GOES fetch failed (sunpy, %s, attempt %d): %r", day.date(), attempt, e)
                _drop_cached_files(day)
                if attempt == 2:
                    raise UpstreamError(f"GOES/XRS data could not be fetched ({type(e).__name__}).") from e
        store.set(key, json.dumps(data, separators=(",", ":")), DAY_TTL if data["t"] else EMPTY_TTL)
        return data


def goes_series(start: pd.Timestamp, end: pd.Timestamp) -> dict:
    """GOES/XRS long channel (flare-class scale) on [start, end], cached.

    Last ~7 days: SWPC JSON (xrap source "noaa_json"). Earlier: NOAA science data via SunPy,
    put on the flare-class scale by XRAP (flare_scale=True), fetched by whole UTC day."""
    end = min(end, now())
    if end <= start:
        raise HTTPException(422, "The time window is empty or in the future.")
    lo, hi = start.floor("min"), end.ceil("min")
    if start < now() - RECENT:
        days = [goes_day(d) for d in pd.date_range(lo.floor("D"), hi.floor("D"), freq="D")]
        t = [x for d in days for x in d["t"]]
        b = [x for d in days for x in d["b"]]
        ts = pd.to_datetime(t, utc=True)
        keep = (ts >= lo) & (ts <= hi) if len(t) else []
        sats = list(dict.fromkeys(d["satellite"] for d in days if d["satellite"]))
        data = {"t": [x for x, k in zip(t, keep) if k], "b": [x for x, k in zip(b, keep) if k],
                "satellite": "/".join(sats), "source": "sunpy"}
    else:
        src = "noaa_json"

        def fetch() -> dict:
            try:
                ds = xrap.fetch_goes_xrs(start.to_pydatetime(), end.to_pydatetime(), source=src)
            except Exception as e:  # network, feed outages
                log.warning("GOES fetch failed (%s, %s to %s): %r", src, start, end, e)
                raise UpstreamError(f"GOES/XRS data could not be fetched ({type(e).__name__}).") from e
            return {**_rows(ds, lo, hi), "source": src}

        data = cached(f"goes:{src}:{lo.isoformat()}:{hi.isoformat()}", 60, fetch)
    if not data["t"]:
        raise UpstreamError("No GOES/XRS data for that time.", status=404, code="no_data")
    return data


def data_source(g: dict) -> str:
    sat = f"{g['satellite']} " if g.get("satellite") else ""
    if g["source"] == "noaa_json":
        return f"{sat}XRS 0.1-0.8 nm, NOAA SWPC real-time JSON (public domain)"
    return f"{sat}XRS 0.1-0.8 nm, NOAA NCEI science data via SunPy, on the flare-class scale (public domain)"


def flux_at(t: pd.Timestamp) -> tuple[pd.Timestamp, float, dict]:
    g = goes_series(t - NEAREST, t + NEAREST)
    times = pd.to_datetime(g["t"], utc=True)
    flux = np.array([np.nan if v is None else v for v in g["b"]], dtype=float)
    ok = np.isfinite(flux)
    if not ok.any():
        raise UpstreamError("No valid GOES/XRS sample within 5 minutes of that time.", status=404, code="no_data")
    i = int(np.argmin(np.where(ok, np.abs((times - t).total_seconds()), np.inf)))
    return times[i], float(flux[i]), g


def sza(lat, lon, t) -> np.ndarray:
    return np.asarray(xrap.solar_zenith_angle(lat, lon, t), dtype=float)


def grid(res: int):
    lats = np.arange(-90, 90 + 1e-9, res, dtype=float)
    lons = np.arange(-180, 180 + 1e-9, res, dtype=float)
    la, lo = np.meshgrid(lats, lons, indexing="ij")
    return lats, lons, la, lo


def absorption_map(t: pd.Timestamp, flux: float, freq: float, model: str, res: int) -> dict:
    lats, lons, la, lo = grid(res)
    chi = sza(la.ravel(), lo.ravel(), t).reshape(la.shape)
    db = np.asarray(xrap.absorption(freq, chi, flux, model=model), dtype=float)
    return {
        "lat": lats.tolist(),
        "lon": lons.tolist(),
        "absorption_db": np.round(db, 2).tolist(),
        "max_db": round(float(np.nanmax(db)), 3),
    }


# ── endpoints ────────────────────────────────────────────────────────────────


@app.get(f"/{SERVICE}/v1/absorption", summary="Absorption at one place and time")
def absorption_point(
    time: datetime = Query(..., description="UTC time, ISO 8601, e.g. 2017-09-06T12:02Z"),
    lat: float = Lat,
    lon: float = Lon,
    freq: float = Freq,
    model: Model = ModelQ,
):
    t = utc(time)
    tg, flux, g = flux_at(t)
    chi = float(sza(lat, lon, t).ravel()[0])
    db = float(np.asarray(xrap.absorption(freq, chi, flux, model=model)).ravel()[0])
    return clean({
        "time": t.isoformat(),
        "lat": lat, "lon": lon, "freq_mhz": freq, "model": model,
        "goes": {"time": tg.isoformat(), "flux_wm2": flux, "class": flare_class(flux), "satellite": g["satellite"]},
        "sza_deg": round(chi, 3),
        "absorption_db": round(db, 4),
        "provenance": provenance("xrap", "xrap.absorption(freq, solar_zenith_angle(lat, lon, time), flux, model=model)",
                                 data_source(g), CITE, repo=REPO),
    })


@app.get(f"/{SERVICE}/v1/timeseries", summary="GOES flux and absorption over a window (max 3 days)")
def timeseries(
    start: datetime = Query(..., description="UTC start, ISO 8601"),
    end: datetime = Query(..., description="UTC end, ISO 8601 (at most 3 days after start)"),
    lat: float = Lat,
    lon: float = Lon,
    freq: float = Freq,
    model: Model = ModelQ,
):
    s, e = utc(start), utc(end)
    if e <= s or e - s > MAX_WINDOW:
        raise HTTPException(422, "end must be after start, and the window at most 3 days.")
    g = goes_series(s, e)
    ds = xr.Dataset(
        {"xrsb": ("time", np.array([np.nan if v is None else v for v in g["b"]], dtype=float))},
        coords={"time": pd.to_datetime(g["t"], utc=True).tz_convert(None)},
    )
    df = xrap.AbsorptionModel(freq_mhz=freq, model=model).predict(lat, lon, s, e, xray=ds)
    return clean({
        "lat": lat, "lon": lon, "freq_mhz": freq, "model": model,
        "time": [pd.Timestamp(x).isoformat() for x in df.index],
        "flux_wm2": [float(v) for v in df["xrsb"]],
        "sza_deg": [round(float(v), 3) for v in df["sza_deg"]],
        "absorption_db": [round(float(v), 4) for v in df["absorption_db"]],
        "provenance": provenance("xrap", "xrap.AbsorptionModel(freq_mhz, model).predict(lat, lon, start, end, xray=goes)",
                                 data_source(g), CITE, repo=REPO),
    })


@app.get(f"/{SERVICE}/v1/map", summary="Global absorption map at one time")
def absorption_map_at(
    time: datetime = Query(..., description="UTC time, ISO 8601"),
    freq: float = Freq,
    model: Model = ModelQ,
    res: int = Query(2, description="Grid spacing in degrees: 1, 2 or 4"),
):
    if res not in (1, 2, 4):
        raise HTTPException(422, "res must be 1, 2 or 4.")
    t = utc(time)
    tg, flux, g = flux_at(t)
    return clean({
        "time": t.isoformat(), "freq_mhz": freq, "model": model, "res_deg": res,
        "goes": {"time": tg.isoformat(), "flux_wm2": flux, "class": flare_class(flux), "satellite": g["satellite"]},
        **absorption_map(t, flux, freq, model, res),
        "provenance": provenance("xrap", "xrap.absorption(freq, solar_zenith_angle(grid, time), flux, model=model)",
                                 data_source(g), CITE, repo=REPO),
    })


@app.get(f"/{SERVICE}/v1/now", summary="Current X-ray flux, class and absorption map")
def now_view(freq: float = Freq, model: Model = ModelQ, res: int = Query(4, description="Grid spacing in degrees: 2 or 4")):
    if res not in (2, 4):
        raise HTTPException(422, "res must be 2 or 4.")

    def build() -> dict:
        g = goes_series(now() - timedelta(hours=6), now())
        times = pd.to_datetime(g["t"], utc=True)
        flux = np.array([np.nan if v is None else v for v in g["b"]], dtype=float)
        ok = np.flatnonzero(np.isfinite(flux))
        if not len(ok):
            raise UpstreamError("No recent GOES/XRS sample.", status=404, code="no_data")
        i = int(ok[-1])
        t, f = times[i], float(flux[i])
        return clean({
            "time": t.isoformat(), "freq_mhz": freq, "model": model, "res_deg": res,
            "goes": {"time": t.isoformat(), "flux_wm2": f, "class": flare_class(f), "satellite": g["satellite"]},
            **absorption_map(t, f, freq, model, res),
            "provenance": provenance("xrap", "xrap.absorption(freq, solar_zenith_angle(grid, time), latest flux, model=model)",
                                     data_source(g), CITE, repo=REPO),
        })

    return cached(f"now:{freq}:{model}:{res}", 60, build)


@app.get(f"/{SERVICE}/v1/flares", summary="Flares in the last 7 days (NOAA SWPC event list)")
def flares():
    def build() -> dict:
        try:
            df = xrap.fetch_goes_flares()
        except Exception as e:
            raise UpstreamError(f"SWPC flare list unavailable ({type(e).__name__}).") from e
        rows = [
            {
                "begin": pd.Timestamp(r["begin_time"]).isoformat() if pd.notna(r.get("begin_time")) else None,
                "peak": pd.Timestamp(r["max_time"]).isoformat() if pd.notna(r.get("max_time")) else None,
                "end": pd.Timestamp(r["end_time"]).isoformat() if pd.notna(r.get("end_time")) else None,
                "class": r.get("max_class"),
                "peak_flux_wm2": float(r["max_xrlong"]) if pd.notna(r.get("max_xrlong")) else None,
                "satellite": int(r["satellite"]) if pd.notna(r.get("satellite")) else None,
            }
            for r in df.to_dict("records")
        ]
        return clean({
            "flares": rows,
            "provenance": provenance("xrap", "xrap.fetch_goes_flares()", "NOAA SWPC xray-flares-7-day JSON (public domain)", CITE, repo=REPO),
        })

    return cached("flares:7d", 300, build)


@app.get(f"/{SERVICE}", include_in_schema=False)
@app.get(f"/{SERVICE}/", include_in_schema=False)
def index():
    return {
        "service": "xrap", "version": "v1", "docs": f"/{SERVICE}/docs",
        "endpoints": [f"/{SERVICE}/v1/{p}" for p in ("absorption", "timeseries", "map", "now", "flares")],
        "commit": os.environ.get("XRAP_COMMIT", "unknown"),
    }
