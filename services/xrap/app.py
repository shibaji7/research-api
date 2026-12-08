"""XRAP service: solar-flare HF radio absorption from Shibaji Chakraborty's XRAP package.

Every number comes from XRAP itself (https://github.com/shibaji7/XRAP) driven by GOES/XRS
soft X-ray flux: the live SWPC feed for the last 7 days, NOAA science data (via SunPy)
before that. Nothing here re-implements the model.

    uvicorn app:app --port 8000          # then /xrap/docs
"""

from __future__ import annotations

import logging
import os
from datetime import datetime, timedelta, timezone
from typing import Literal

import numpy as np
import pandas as pd
import xarray as xr
from fastapi import FastAPI, HTTPException, Query

import xrap
from research_api_common import UpstreamError, cached, clean, install, provenance

SERVICE = "xrap"
CITE = "Fiori, R. A. D., Chakraborty, S., & Nikitina, L. (2022). JASTP. doi:10.1016/j.jastp.2022.105843"
REPO = "https://github.com/shibaji7/XRAP"
log = logging.getLogger("uvicorn.error")
RECENT = timedelta(days=6, hours=20)  # SWPC JSON feeds cover the last 7 days
MAX_WINDOW = timedelta(days=3)
NEAREST = timedelta(minutes=5)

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


def goes_series(start: pd.Timestamp, end: pd.Timestamp) -> dict:
    """GOES/XRS long channel (flare-class scale) on [start, end], cached.

    Last ~7 days: SWPC JSON (xrap source "noaa_json"). Earlier: NOAA science data via SunPy,
    put on the flare-class scale by XRAP (flare_scale=True)."""
    end = min(end, now())
    if end <= start:
        raise HTTPException(422, "The time window is empty or in the future.")
    recent = start >= now() - RECENT
    src = "noaa_json" if recent else "sunpy"
    key = f"goes:{src}:{start.floor('min').isoformat()}:{end.ceil('min').isoformat()}"

    def fetch() -> dict:
        try:
            ds = xrap.fetch_goes_xrs(start.to_pydatetime(), end.to_pydatetime(), source=src)
        except Exception as e:  # network, archive gaps, SunPy search errors
            log.warning("GOES fetch failed (%s, %s to %s): %r", src, start, end, e)
            raise UpstreamError(f"GOES/XRS data could not be fetched ({type(e).__name__}).") from e
        t = pd.to_datetime(ds["time"].values, utc=True)
        b = ds["xrsb"].values.astype(float)
        keep = (t >= start.floor("min")) & (t <= end.ceil("min"))
        return {
            "t": [x.isoformat() for x in t[keep]],
            "b": clean([float(v) for v in b[keep]]),
            "satellite": str(ds.attrs.get("satellite", "")),
            "source": src,
        }

    data = cached(key, 60 if recent else 7 * 86400, fetch)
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
