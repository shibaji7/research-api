"""SCUBAS service: storm-time voltage on submarine cables, from Shibaji Chakraborty's SCUBAS package.

Every number comes from SCUBAS itself (https://github.com/shibaji7/SCUBAS): layered Ocean-Earth
conductivity profiles turn 1-minute magnetometer data into electric fields along each cable section,
and a nodal (equivalent pi-circuit) analysis gives section voltages, end potentials and the total
cable voltage. Nothing here re-implements the model.

Bundled event: the TAT-8 trans-Atlantic cable in the March 1989 storm, run exactly as SCUBAS's own
``examples/network_1989.py`` (section geometry, profiles and magnetometer files are read from it).

    uvicorn app:app --port 8000          # then /scubas/docs
"""

from __future__ import annotations

import hashlib
import importlib.util
import json
import logging
import math
import os
from functools import lru_cache
from pathlib import Path
from typing import Literal

import numpy as np
import pandas as pd
from fastapi import FastAPI, HTTPException, Query
from pydantic import BaseModel, Field

from loguru import logger as _loguru

_loguru.remove()  # SCUBAS logs every step at DEBUG; keep the service log readable
_loguru.add(lambda m: logging.getLogger("uvicorn.error").warning(m.rstrip()), level="WARNING")

import scubas  # noqa: E402
from scubas.cables import Cable, TransmissionLine  # noqa: E402
from scubas.datasets import PROFILES  # noqa: E402

from research_api_common import cached, clean, install, provenance  # noqa: E402

SERVICE = "scubas"
REPO = "https://github.com/shibaji7/SCUBAS"
CITE = (
    "Chakraborty, S., Boteler, D. H., Shi, X., Murphy, B. S., Hartinger, M. D., Wang, X., Lucas, G., "
    "& Baker, J. B. H. (2022). Modeling geomagnetic induction in submarine cables. "
    "Frontiers in Physics, 10, 1022475. doi:10.3389/fphy.2022.1022475"
)
EXAMPLES = Path(os.environ.get("SCUBAS_EXAMPLES", "/srv/scubas-examples"))
MAX_SECTIONS = 20
MAX_POINTS = 4320  # samples per series (the whole 3-day event at 1 minute)

app = FastAPI(
    title="SCUBAS: submarine cable voltage",
    version="1",
    description=(
        "Geomagnetically induced voltage on submarine cables from the SCUBAS package. Free to use and "
        "rate-limited. Every response has a `provenance` block naming the code, version, data source "
        "and the paper to cite. Magnetometer data: the bundled, published event only (upload of your "
        "own 1-minute data is planned)."
    ),
    docs_url=f"/{SERVICE}/docs",
    openapi_url=f"/{SERVICE}/openapi.json",
    redoc_url=None,
)
install(app, SERVICE)


# ── bundled event ────────────────────────────────────────────────────────────

STATIONS = {  # IAGA observatory coordinates and operators (data shipped with SCUBAS)
    "FRD": {"name": "Fredericksburg, USA", "lat": 38.21, "lon": -77.37, "operator": "USGS"},
    "STJ": {"name": "St. John's, Canada", "lat": 47.60, "lon": -52.68, "operator": "NRCan"},
    "HAD": {"name": "Hartland, UK", "lat": 50.99, "lon": -4.48, "operator": "BGS"},
}
EVENT_ID = "tat8-1989"
EVENT = {
    "id": EVENT_ID,
    "title": "TAT-8 trans-Atlantic cable, geomagnetic storm of 13-14 March 1989",
    "cable": "TAT-8: Tuckerton, New Jersey to Widemouth Bay, UK",
    "data_start": "1989-03-12T00:00Z",
    "data_end": "1989-03-14T23:59Z",
    "default_window": ["1989-03-13T00:00Z", "1989-03-14T12:00Z"],
    "stations": STATIONS,
    "data_source": (
        "1-minute magnetometer data from FRD (USGS), STJ (NRCan) and HAD (BGS), via INTERMAGNET / "
        "World Data Centre, as shipped with SCUBAS in examples/datasets/1989"
    ),
    "sign": "Voltages use the sign of SCUBAS's own TAT-8 figure (-V); eastern end minus western end is positive",
    "cite": CITE,
}


@lru_cache(maxsize=1)
def example():
    f = EXAMPLES / "network_1989.py"
    if not f.exists():
        raise RuntimeError(f"SCUBAS example not found at {f}; set SCUBAS_EXAMPLES")
    spec = importlib.util.spec_from_file_location("scubas_network_1989", f)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def station_file(code: str) -> Path:
    return EXAMPLES / "datasets" / "1989" / f"{code}.csv"


def profile_keys() -> list[str]:
    return list(vars(PROFILES).keys())


def site_json(key: str) -> dict:
    s = getattr(PROFILES, key)
    return {
        "id": key,
        "name": s.name,
        "description": s.description,
        "layers": [
            {
                "name": L.name,
                "thickness_m": None if not math.isfinite(L.thickness) else float(L.thickness),
                "conductivity_s_m": float(L.conductivity),
            }
            for L in s.layers
        ],
    }


# ── model run ────────────────────────────────────────────────────────────────


class Point(BaseModel):
    lat: float = Field(..., ge=-90, le=90)
    lon: float = Field(..., ge=-180, le=360)


class Section(BaseModel):
    id: str = Field(..., max_length=16, description="Your label for the section")
    profile: str = Field(..., description="Conductivity profile id, see /scubas/v1/profiles")
    station: Literal["FRD", "STJ", "HAD"] = Field(..., description="Magnetometer that drives this section")
    start: Point
    end: Point


class CableRequest(BaseModel):
    event: Literal["tat8-1989"] = EVENT_ID
    sections: list[Section] = Field(..., min_length=1, max_length=MAX_SECTIONS)
    left_termination: str | None = Field("LD", description="Profile for the western landing (null: none)")
    right_termination: str | None = Field("LD", description="Profile for the eastern landing (null: none)")
    start: str = "1989-03-13T00:00Z"
    end: str = "1989-03-14T12:00Z"
    step: int = Field(2, ge=1, le=30, description="Return every n-th minute")


def window(start: str, end: str, step: int) -> tuple[pd.Timestamp, pd.Timestamp]:
    def naive_utc(x: str) -> pd.Timestamp:
        t = pd.Timestamp(x)
        return t if t.tzinfo is None else t.tz_convert("UTC").tz_localize(None)

    try:
        t0, t1 = naive_utc(start), naive_utc(end)
    except ValueError as e:
        raise HTTPException(422, f"Bad time: {e}") from e
    lo, hi = pd.Timestamp(EVENT["data_start"][:-1]), pd.Timestamp(EVENT["data_end"][:-1])
    if not (lo <= t0 < t1 <= hi):
        raise HTTPException(422, f"Window must lie within {EVENT['data_start']} .. {EVENT['data_end']} and start before end")
    if (t1 - t0).total_seconds() / 60 / step > MAX_POINTS:
        raise HTTPException(422, f"Too many samples: at most {MAX_POINTS} per series (raise `step`)")
    return t0, t1


def r(a, nd=2):
    return [None if not np.isfinite(v) else round(float(v), nd) for v in np.asarray(a, dtype=float)]


def run(sections: list[dict], left: str | None, right: str | None, t0, t1, step: int) -> dict:
    """Build one TransmissionLine per section as network_1989.build_section does, then Cable(...)."""
    keys = set(profile_keys())
    for name in [s["profile"] for s in sections] + [x for x in (left, right) if x]:
        if name not in keys:
            raise HTTPException(422, f"Unknown profile {name!r}; see /scubas/v1/profiles")
    lines = []
    for i, s in enumerate(sections):
        term = {}
        if i == 0 and left:
            term["left"] = getattr(PROFILES, left)
        if i == len(sections) - 1 and right:
            term["right"] = getattr(PROFILES, right)
        tl = TransmissionLine(
            sec_id=s["id"],
            directed_length={"edge_locations": {"initial": s["start"], "final": s["end"]}},
            elec_params={"site": getattr(PROFILES, s["profile"]), "width": 1.0, "flim": [1e-6, 1.0]},
            active_termination=term or None,
        )
        tl.compile_oml(bfield_data_files=[station_file(s["station"])], csv_file_date_name="Date")
        tl.compute_eqv_pi_circuit(components=["X", "Y"])
        lines.append(tl)
    p = Cable(lines, components=["X", "Y"]).tot_params
    w = p.loc[t0:t1].iloc[::step]
    out_secs = []
    for i, (s, tl) in enumerate(zip(sections, lines)):
        v = -w[f"V(v).{i:02d}"]
        out_secs.append({
            "id": s["id"], "profile": s["profile"], "station": s["station"],
            "start": s["start"], "end": s["end"],
            "length_km": round(float(tl.length), 1),
            "ex_mv_km": r(w[f"E.X.{i:02d}"]), "ey_mv_km": r(w[f"E.Y.{i:02d}"]),
            "v": r(v), "v_peak": round(float(v.iloc[int(np.nanargmax(np.abs(v.values)))]), 2),
        })
    vt = -w["Vt(v)"]
    k = int(np.nanargmax(np.abs(vt.values)))
    full = -p.loc[t0:t1, "Vt(v)"]
    kf = int(np.nanargmax(np.abs(full.values)))
    return {
        "times": [t.strftime("%Y-%m-%dT%H:%MZ") for t in w.index],
        "step_minutes": step,
        "v_cable": r(vt), "u_west": r(-w["U0"]), "u_east": r(-w["U1"]),
        "peak": {  # from every minute, not only the returned samples
            "v": round(float(full.iloc[kf]), 2),
            "time": full.index[kf].strftime("%Y-%m-%dT%H:%MZ"),
        },
        "peak_in_samples": {"v": round(float(vt.iloc[k]), 2), "time": w.index[k].strftime("%Y-%m-%dT%H:%MZ")},
        "sections": out_secs,
    }


def prov(function: str) -> dict:
    return provenance("scubas", function, EVENT["data_source"], CITE, repo=REPO)


# ── endpoints ────────────────────────────────────────────────────────────────


@app.get(f"/{SERVICE}", include_in_schema=False)
def index():
    return {
        "service": SERVICE,
        "docs": f"/{SERVICE}/docs",
        "endpoints": [f"/{SERVICE}/v1/profiles", f"/{SERVICE}/v1/events", f"/{SERVICE}/v1/events/{EVENT_ID}", f"POST /{SERVICE}/v1/cable"],
        "cite": CITE,
    }


@app.get(f"/{SERVICE}/v1/profiles", summary="Built-in Ocean-Earth conductivity profiles")
def profiles():
    return {
        "profiles": [site_json(k) for k in profile_keys()],
        "note": "Layers top to bottom, as stored in SCUBAS; thickness_m null means infinite",
        "provenance": provenance("scubas", "scubas.datasets.PROFILES", None, CITE, repo=REPO),
    }


@app.get(f"/{SERVICE}/v1/events", summary="Bundled, published events")
def events():
    ex = example()
    sections = [
        {"id": c["sec_id"], "profile": next(k for k in profile_keys() if getattr(PROFILES, k) is c["profile"]),
         "station": c["station"], "start": c["edge_locations"]["initial"], "end": c["edge_locations"]["final"]}
        for c in ex.SECTION_DEFINITIONS
    ]
    return {"events": [{**EVENT, "sections": sections, "run": f"/{SERVICE}/v1/events/{EVENT_ID}"}]}


@app.get(f"/{SERVICE}/v1/events/{{event_id}}", summary="Run SCUBAS on a bundled event as published")
def event_run(
    event_id: str,
    start: str = Query("1989-03-13T00:00Z", description="UTC, within the event data"),
    end: str = Query("1989-03-14T12:00Z", description="UTC, within the event data"),
    step: int = Query(2, ge=1, le=30, description="Return every n-th minute"),
):
    if event_id != EVENT_ID:
        raise HTTPException(404, f"Unknown event {event_id!r}; see /{SERVICE}/v1/events")
    t0, t1 = window(start, end, step)
    sections = events()["events"][0]["sections"]

    def compute():
        res = run(sections, "LD", "LD", t0, t1, step)
        return clean({"event": EVENT, **res, "provenance": prov("examples/network_1989.py sections -> TransmissionLine.compile_oml -> Cable(...).tot_params")})

    return cached(f"scubas:event:{event_id}:{t0:%Y%m%d%H%M}:{t1:%Y%m%d%H%M}:{step}", 30 * 86400, compute)


@app.post(f"/{SERVICE}/v1/cable", summary="Your own cable layout, driven by a bundled event")
def cable(req: CableRequest):
    t0, t1 = window(req.start, req.end, req.step)
    body = req.model_dump()
    key = "scubas:cable:" + hashlib.sha256(json.dumps(body, sort_keys=True).encode()).hexdigest()[:32]
    secs = body["sections"]

    def compute():
        res = run(secs, req.left_termination, req.right_termination, t0, t1, req.step)
        return clean({"event": {k: EVENT[k] for k in ("id", "title", "data_source", "sign")}, **res,
                      "provenance": prov("scubas.cables.TransmissionLine(...).compile_oml(...) per section -> Cable(...).tot_params")})

    return cached(key, 86400, compute)


__all__ = ["app", "scubas"]
