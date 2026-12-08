"""GeoPulse service tests: numbers compared with GeoPulse called directly and with Horton (2012)."""

from __future__ import annotations

import numpy as np
import pytest
from fastapi.testclient import TestClient

from research_api_common import store

import app as svc
from geopulse.earth.library import get_model


@pytest.fixture(autouse=True)
def fresh():
    store.clear()
    yield


@pytest.fixture(scope="module")
def client():
    return TestClient(svc.app)


def test_earth_models(client):
    j = client.get("/geopulse/v1/earth-models").json()
    ids = [m["id"] for m in j["models"]]
    assert "uniform_100" in ids and "quebec_7layer" in ids
    u = next(m for m in j["models"] if m["id"] == "uniform_100")
    assert u["layers"] == [{"thickness_m": None, "conductivity_s_m": 0.01}]
    assert j["provenance"]["package"] == "geopulse"


def test_impedance_matches_geopulse(client):
    j = client.get("/geopulse/v1/earth-models/quebec_7layer/impedance", params={"fmin": 1e-4, "fmax": 1e-1, "n": 7}).json()
    z = get_model("quebec_7layer").compute_impedance(np.logspace(-4, -1, 7)).Z_values
    np.testing.assert_allclose(j["z_re_ohm"], z.real, rtol=1e-12)
    np.testing.assert_allclose(j["z_im_ohm"], z.imag, rtol=1e-12)


def test_uniform_half_space_apparent_resistivity_is_100(client):
    j = client.get("/geopulse/v1/earth-models/uniform_100/impedance", params={"n": 5}).json()
    np.testing.assert_allclose(j["apparent_resistivity_ohm_m"], 100.0, rtol=1e-9)
    np.testing.assert_allclose(j["phase_deg"], 45.0, atol=1e-9)


def test_unknown_model_and_bad_band(client):
    assert client.get("/geopulse/v1/earth-models/nope/impedance").status_code == 404
    assert client.get("/geopulse/v1/earth-models/uniform_100/impedance", params={"fmin": 0.1, "fmax": 0.01}).status_code == 422


@pytest.mark.parametrize("field", [(1.0, 0.0), (0.0, 1.0)])
def test_horton_table_vii_within_one_percent(client, field):
    en, ee = field
    j = client.get("/geopulse/v1/benchmarks/horton2012", params={"e_north": en, "e_east": ee}).json()
    assert len(j["substations"]) == 8
    for s in j["substations"]:
        if s["difference_pct"] is None:
            assert abs(s["gic_a"]) < 1e-6  # Sub 1 (blocked) and Sub 7 (no grounded transformer)
        else:
            assert abs(s["difference_pct"]) < 1.0, s


def test_horton_is_linear_in_the_field(client):
    a = {s["id"]: s["gic_a"] for s in client.get("/geopulse/v1/benchmarks/horton2012", params={"e_north": 1, "e_east": 0}).json()["substations"]}
    b = {s["id"]: s["gic_a"] for s in client.get("/geopulse/v1/benchmarks/horton2012", params={"e_north": 0, "e_east": 1}).json()["substations"]}
    c = {s["id"]: s["gic_a"] for s in client.get("/geopulse/v1/benchmarks/horton2012", params={"e_north": 3, "e_east": -2}).json()["substations"]}
    for k in a:
        assert c[k] == pytest.approx(3 * a[k] - 2 * b[k], abs=0.01)


def test_horton_field_limit(client):
    assert client.get("/geopulse/v1/benchmarks/horton2012", params={"e_north": 50}).status_code == 422
