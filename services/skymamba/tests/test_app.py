"""skymamba service tests: numbers compared with skymamba called directly and with its published example."""

from __future__ import annotations

import datetime as dt
from pathlib import Path

import numpy as np
import pytest
from fastapi.testclient import TestClient

from research_api_common import store

import app as svc
from skymamba.contracts import Mode
from skymamba.ionosphere.magnetic_field import IgrfField
from skymamba.ionosphere.models.iri import iri_grid
from skymamba.raytrace.vertical import ionogram
from skymamba.units import plasma_frequency_hz

FOF2 = float(plasma_frequency_hz(1e12)) / 1e6  # the layer of skymamba's example "rays in a plane"


@pytest.fixture(autouse=True)
def fresh():
    store.clear()
    yield


@pytest.fixture(scope="module")
def client():
    return TestClient(svc.app)


def test_rays2d_gives_the_published_example(client):
    """docs/examples/output/rays_in_a_plane.txt of skymamba 0.1.0: 14 MHz, Chapman layer of 1e12 m^-3 at 300 km."""
    j = client.get("/skymamba/v1/rays2d", params={"freq": 14, "azimuth": 45, "elev_min": 5, "elev_max": 55, "elev_step": 5,
                                                  "model": "chapman", "fof2": FOF2, "hmf2": 300, "scale": 50}).json()
    want = {5: (2446, 207, 2528), 10: (1859, 213, 1950), 15: (1487, 220, 1596), 20: (1245, 230, 1377),
            25: (1086, 240, 1249), 30: (990, 254, 1196), 35: (1010, 276, 1300)}
    for ray in j["rays"]:
        e = ray["elevation_deg"]
        if e in want:
            assert ray["status"] == "ground"
            assert (round(ray["ground_range_km"]), round(ray["turning_height_km"]), round(ray["group_path_km"])) == want[e]
        else:
            assert ray["status"] == "penetrated" and ray["ground_range_km"] is None
    assert j["nearest_landing_km"] == pytest.approx(990, abs=1)
    assert j["provenance"]["package"] == "skymamba" and j["provenance"]["version"] == "0.1.0"


def test_paths_start_at_the_transmitter_and_reach_the_top(client):
    j = client.get("/skymamba/v1/rays2d", params={"model": "chapman"}).json()
    for ray in j["rays"]:
        assert ray["range_km"][0] == 0 and ray["alt_km"][0] == 0
        assert len(ray["range_km"]) == len(ray["alt_km"]) <= 91
        if ray["status"] == "ground":
            assert ray["alt_km"][-1] == 0
            assert max(ray["alt_km"]) == pytest.approx(ray["turning_height_km"], abs=1)


def test_vertical_critical_frequency_of_a_chapman_layer(client):
    j = client.get("/skymamba/v1/vertical", params={"model": "chapman", "fof2": 8, "hmf2": 280, "fmax": 10}).json()
    crit = j["modes"]["o"]["critical"]
    assert crit[-1]["mhz"] == pytest.approx(8.0, abs=0.01) and crit[-1]["height_km"] == pytest.approx(280, abs=1)
    assert j["modes"]["x"]["critical"][-1]["mhz"] > crit[-1]["mhz"]
    for f, h in zip(j["freq_mhz"], j["modes"]["o"]["virtual_height_km"], strict=True):
        assert (h is None) == (f > 8.0)


def test_vertical_iri_matches_skymamba(client):
    j = client.get("/skymamba/v1/vertical", params={"lat": 40, "lon": -80, "fmin": 3, "fmax": 8, "df": 1}).json()
    t = dt.datetime(2024, 4, 8, 18)
    grid = iri_grid([t], np.linspace(36, 44, 5), np.linspace(-84, -76, 5), np.arange(64.0, 601.0, 4.0), f107=150.0)
    got = ionogram(grid.to_medium(b_enu_t=IgrfField(t)), np.arange(3e6, 8.1e6, 1e6), lat_deg=40, lon_deg=-80, modes=(Mode.O,))
    np.testing.assert_allclose(np.array(j["modes"]["o"]["virtual_height_km"], dtype=float), got.virtual_height_km[0], atol=0.006)


def test_iri_across_the_date_line_and_warnings_are_passed_on(client):
    a = client.get("/skymamba/v1/rays2d", params={"lat": 20, "lon": 170, "azimuth": 90, "elev_step": 25})
    assert a.status_code == 200, a.text
    assert any(x["status"] == "ground" for x in a.json()["rays"])
    b = client.get("/skymamba/v1/rays2d", params={"lat": 32, "lon": -100, "azimuth": 60, "elev_step": 5}).json()
    assert any("sideways" in w for w in b["warnings"])


@pytest.mark.parametrize("path,params", [
    ("rays2d", {"elev_step": 0.1}), ("rays2d", {"elev_min": 50, "elev_max": 10}), ("rays2d", {"lat": 75, "azimuth": 0}),
    ("rays2d", {"freq": 50}), ("rays2d", {"time": "yesterday"}), ("rays2d", {"model": "sami3"}), ("rays2d", {"lat": "nan"}),
    ("vertical", {"fmin": 9, "fmax": 4}), ("vertical", {"df": 0.02, "fmax": 20}), ("vertical", {"time": "2050-01-01"}),
])
def test_bad_input_is_refused(client, path, params):
    assert client.get(f"/skymamba/v1/{path}", params=params).status_code == 422


def test_busy_answers_503(client, monkeypatch):
    monkeypatch.setattr(svc, "BUSY_S", 0.01)
    with svc._run:
        assert client.get("/skymamba/v1/rays2d", params={"model": "chapman"}).status_code == 503


def test_only_one_and_two_dimensions_are_served(client):
    paths = client.get("/skymamba/openapi.json").json()["paths"]
    assert set(paths) == {"/skymamba/v1/vertical", "/skymamba/v1/rays2d"}
    assert "ray3d" not in Path(svc.__file__).read_text()
