"""GeoPulse service: geomagnetically induced currents (GIC), from Shibaji Chakraborty's GeoPulse package.

Every number comes from GeoPulse itself (https://github.com/shibaji7/geopulse). Version 1 exposes:

- the built-in 1-D Earth conductivity models and their plane-wave surface impedance;
- the Horton et al. (2012) EPRI21 benchmark grid: GIC into each substation for a uniform
  geoelectric field you choose, next to the published Table VII values.

GeoPulse's example case studies are not served: most of them drive the chain with synthetic
stand-ins for magnetometer data, and this API serves real, published inputs only.

    uvicorn app:app --port 8000          # then /geopulse/docs
"""

from __future__ import annotations

import csv
import logging
import math
import os
from functools import lru_cache
from pathlib import Path

import numpy as np
from fastapi import FastAPI, HTTPException, Query

import geopulse
from geopulse.earth.library import BUILT_IN_MODELS, get_model, list_models
from geopulse.network.powergrid import PowerGridNetwork
from geopulse.solver.nam import NAMSolver

from research_api_common import cached, clean, install, provenance

logging.getLogger("geopulse").setLevel(logging.WARNING)

SERVICE = "geopulse"
REPO = "https://github.com/shibaji7/geopulse"
CITE_SOFTWARE = "Chakraborty, S., Shi, X., Hartinger, M., & Boteler, D. GeoPulse (software). https://github.com/shibaji7/geopulse"
CITE_HORTON = (
    "Horton, R., Boteler, D., Overbye, T. J., Pirjola, R., & Dugan, R. C. (2012). A test case for the "
    "calculation of geomagnetically induced currents. IEEE Transactions on Power Delivery, 27(4), 2368-2373. doi:10.1109/TPWRD.2012.2206407"
)
BENCH = Path(os.environ.get("GEOPULSE_BENCHMARKS", "/srv/geopulse-benchmarks")) / "horton2012"
MU0 = 4e-7 * math.pi

# Notes carried from the comments in geopulse/earth/library.py
MODEL_NOTES = {
    "uniform_100": "Uniform 100 ohm-m half-space (0.01 S/m); textbook check.",
    "quebec_7layer": (
        "Quebec-region 5-layer model after Boteler et al. GeoPulse marks its layer values as still to be "
        "verified against the primary reference (several published versions exist)."
    ),
}

app = FastAPI(
    title="GeoPulse: geomagnetically induced currents",
    version="1",
    description=(
        "Earth conductivity models and grid GIC from the GeoPulse package. Free to use and rate-limited. "
        "Every response has a `provenance` block naming the code, version, data source and what to cite."
    ),
    docs_url=f"/{SERVICE}/docs",
    openapi_url=f"/{SERVICE}/openapi.json",
    redoc_url=None,
)
install(app, SERVICE)


def prov(function: str, data: str | None, cite: str) -> dict:
    return provenance("geopulse", function, data, cite, repo=REPO)


# ── Earth models ─────────────────────────────────────────────────────────────


def model_json(name: str) -> dict:
    return {
        "id": name,
        "note": MODEL_NOTES.get(name),
        "layers": [
            {"thickness_m": None if math.isinf(L.thickness_m) else float(L.thickness_m), "conductivity_s_m": float(L.conductivity_Sm)}
            for L in BUILT_IN_MODELS[name]
        ],
    }


@app.get(f"/{SERVICE}", include_in_schema=False)
def index():
    return {
        "service": SERVICE,
        "docs": f"/{SERVICE}/docs",
        "endpoints": [f"/{SERVICE}/v1/earth-models", f"/{SERVICE}/v1/earth-models/{{id}}/impedance", f"/{SERVICE}/v1/benchmarks/horton2012"],
    }


@app.get(f"/{SERVICE}/v1/earth-models", summary="Built-in 1-D Earth conductivity models")
def earth_models():
    return {
        "models": [model_json(n) for n in list_models()],
        "note": "Layers top to bottom; thickness_m null is the bottom half-space",
        "provenance": prov("geopulse.earth.library.BUILT_IN_MODELS", None, CITE_SOFTWARE),
    }


@app.get(f"/{SERVICE}/v1/earth-models/{{model_id}}/impedance", summary="Plane-wave surface impedance of a model")
def impedance(
    model_id: str,
    fmin: float = Query(1e-5, gt=0, le=1, description="Lowest frequency, Hz"),
    fmax: float = Query(1e-1, gt=0, le=10, description="Highest frequency, Hz"),
    n: int = Query(41, ge=2, le=200, description="Number of log-spaced frequencies"),
):
    if model_id not in BUILT_IN_MODELS:
        raise HTTPException(404, f"Unknown model {model_id!r}; available: {list_models()}")
    if fmin >= fmax:
        raise HTTPException(422, "fmin must be below fmax")

    def compute():
        f = np.logspace(np.log10(fmin), np.log10(fmax), n)
        z = get_model(model_id).compute_impedance(f).Z_values
        omega = 2 * np.pi * f
        return clean({
            "model": model_json(model_id),
            "freq_hz": f.tolist(),
            "z_re_ohm": z.real.tolist(), "z_im_ohm": z.imag.tolist(),
            "z_abs_mv_km_nt": (np.abs(z) / MU0 * 1e-6).tolist(),  # |E|/|B| in (mV/km)/nT
            "phase_deg": np.degrees(np.angle(z)).tolist(),
            "apparent_resistivity_ohm_m": (np.abs(z) ** 2 / (omega * MU0)).tolist(),
            "units": {"z": "ohm (E/H)", "z_abs_mv_km_nt": "(mV/km) per nT, i.e. |Z|/mu0", "apparent_resistivity": "|Z|^2/(omega mu0)"},
            "provenance": prov("geopulse.earth.library.get_model(id).compute_impedance(freqs)", None, CITE_SOFTWARE),
        })

    return cached(f"geopulse:z:{model_id}:{fmin}:{fmax}:{n}", 30 * 86400, compute)


# ── Horton (2012) EPRI21 benchmark ───────────────────────────────────────────


@lru_cache(maxsize=1)
def epri21():
    net = PowerGridNetwork.from_file(str(BENCH / "epri21.m"))
    Y, Z = net.assemble_network_admittance(), net.assemble_earthing_impedance()
    table = {}
    with (BENCH / "expected_gic.csv").open() as fh:
        for row in csv.reader(fh):
            if row and not row[0].startswith("#") and row[0] != "node_id":
                table[row[0]] = (float(row[1]), float(row[2]))
    return net, Y, Z, table


def substation_gic(e_north_v_km: float, e_east_v_km: float) -> dict[str, float]:
    """GIC into each node's ground, the way GeoPulse's case_23_horton_benchmark.py computes it."""
    net, Y, Z, _ = epri21()
    v_th = net.compute_thevenin_voltages(ex_Vm=e_east_v_km * 1e-3, ey_Vm=e_north_v_km * 1e-3)
    res = NAMSolver().solve(net, Y, Z, v_th)
    dz = np.diag(Z)
    gic = np.where(dz > 0, res.node_voltages_V / np.where(dz > 0, dz, 1.0), 0.0)
    return dict(zip(res.node_ids, gic.tolist()))


@app.get(f"/{SERVICE}/v1/benchmarks/horton2012", summary="EPRI21 test grid: substation GIC for a uniform field")
def horton(
    e_north: float = Query(1.0, ge=-20, le=20, description="Northward geoelectric field, V/km"),
    e_east: float = Query(0.0, ge=-20, le=20, description="Eastward geoelectric field, V/km"),
):
    def compute():
        net, _, _, table = epri21()
        gic = substation_gic(e_north, e_east)
        nodes = {n.node_id: n for n in net.get_nodes()}
        subs = []
        for sid, (ref_n, ref_e) in table.items():
            ref = ref_n * e_north + ref_e * e_east  # Table VII is for 1 V/km; GIC is linear in a uniform field
            got = gic[sid]
            subs.append({
                "id": sid, "lat": nodes[sid].latitude_deg, "lon": nodes[sid].longitude_deg,
                "gic_a": round(got, 3),
                "horton_table_vii_a": round(ref, 3),
                "difference_pct": None if abs(ref) < 1e-9 else round(100 * (got - ref) / ref, 3),
            })
        lines = [{"id": b.branch_id, "from": b.from_node, "to": b.to_node, "length_km": round(b.length_m / 1e3, 2)} for b in net.get_branches()]
        return clean({
            "field": {"e_north_v_km": e_north, "e_east_v_km": e_east},
            "substations": subs,
            "lines": lines,
            "notes": [
                "Table VII of Horton et al. (2012) gives GIC for 1 V/km north and 1 V/km east; for other fields "
                "the published values are combined linearly (valid for a uniform field).",
                "Sub 1 has a GIC blocking device and Sub 7 has no grounded transformer, so both carry 0 A.",
                "GeoPulse uses a spherical Earth (radius 6371 km) where the paper uses WGS84; differences stay below 1 %.",
            ],
            "provenance": prov(
                "PowerGridNetwork.from_file(epri21.m) -> compute_thevenin_voltages -> NAMSolver().solve (as examples/case_studies/case_23_horton_benchmark.py)",
                "EPRI21 test system (epri21.m from lanl-ansi/PowerModelsGMD.jl, BSD-3-Clause) and Table VII of Horton et al. (2012)",
                CITE_HORTON + "; " + CITE_SOFTWARE,
            ),
        })

    return cached(f"geopulse:horton:{e_north}:{e_east}", 30 * 86400, compute)


__all__ = ["app", "geopulse"]
