"""SCUBAS service tests. Every expected number is computed here with SCUBAS itself, the way
SCUBAS's own examples/network_1989.py does it, and compared with what the API returns."""

from __future__ import annotations

import importlib.util
import os
from pathlib import Path

import numpy as np
import pytest
from fastapi.testclient import TestClient

from research_api_common import store

import app as svc
from scubas.cables import Cable

EX = Path(os.environ["SCUBAS_EXAMPLES"])


@pytest.fixture(autouse=True)
def fresh():
    store.clear()
    yield


@pytest.fixture(scope="module")
def client():
    return TestClient(svc.app)


@pytest.fixture(scope="module")
def reference():
    """The TAT-8 run straight from SCUBAS's example (no API code involved)."""
    spec = importlib.util.spec_from_file_location("ref_network_1989", EX / "network_1989.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    sections = [mod.build_section(c) for c in mod.SECTION_DEFINITIONS]
    return Cable(sections, components=["X", "Y"]).tot_params


def test_profiles(client):
    j = client.get("/scubas/v1/profiles").json()
    ids = [p["id"] for p in j["profiles"]]
    for k in ("CS_W", "DO_1", "MAR", "CS_E", "LD"):
        assert k in ids
    mar = next(p for p in j["profiles"] if p["id"] == "MAR")
    assert mar["layers"][0] == {"name": "Seawater", "thickness_m": 3000.0, "conductivity_s_m": mar["layers"][0]["conductivity_s_m"]}
    assert j["provenance"]["package"] == "scubas"


def test_events_lists_the_example_sections(client):
    ev = client.get("/scubas/v1/events").json()["events"][0]
    assert ev["id"] == "tat8-1989"
    assert [s["id"] for s in ev["sections"]] == ["CS-W", "DO-1", "DO-2", "DO-3", "DO-4", "DO-5", "MAR", "DO-6", "CS-E"]
    assert ev["sections"][0]["profile"] == "CS_W" and ev["sections"][0]["station"] == "FRD"


def test_event_run_matches_scubas(client, reference):
    j = client.get("/scubas/v1/events/tat8-1989", params={"step": 1}).json()
    w = reference.loc["1989-03-13 00:00":"1989-03-14 12:00"]
    assert len(j["times"]) == len(w)
    np.testing.assert_allclose(j["v_cable"], -w["Vt(v)"].values, atol=0.006)
    np.testing.assert_allclose(j["sections"][6]["v"], -w["V(v).06"].values, atol=0.006)
    np.testing.assert_allclose(j["sections"][2]["ex_mv_km"], w["E.X.02"].values, atol=0.006)
    v = -w["Vt(v)"]
    k = int(np.argmax(np.abs(v.values)))
    assert j["peak"]["time"] == v.index[k].strftime("%Y-%m-%dT%H:%MZ")
    assert j["peak"]["v"] == pytest.approx(v.iloc[k], abs=0.006)
    assert j["provenance"]["cite"].endswith("doi:10.3389/fphy.2022.1022475")


def test_peak_uses_every_minute_even_when_subsampled(client):
    a = client.get("/scubas/v1/events/tat8-1989", params={"step": 1}).json()["peak"]
    b = client.get("/scubas/v1/events/tat8-1989", params={"step": 2}).json()["peak"]
    assert a == b


def test_post_with_the_event_layout_reproduces_the_event(client):
    ev = client.get("/scubas/v1/events").json()["events"][0]
    body = {"sections": ev["sections"], "start": "1989-03-13T20:00Z", "end": "1989-03-14T04:00Z", "step": 5}
    j = client.post("/scubas/v1/cable", json=body).json()
    k = client.get("/scubas/v1/events/tat8-1989", params={"start": body["start"], "end": body["end"], "step": 5}).json()
    assert j["times"] == k["times"]
    assert j["v_cable"] == k["v_cable"]


def test_post_custom_layout(client, reference):
    """A two-section cable of your own: still SCUBAS, and its length comes from the coordinates."""
    body = {
        "sections": [
            {"id": "A", "profile": "CS_W", "station": "FRD", "start": {"lat": 39.6, "lon": -74.33}, "end": {"lat": 38.79, "lon": -72.62}},
            {"id": "B", "profile": "DO_1", "station": "FRD", "start": {"lat": 38.79, "lon": -72.62}, "end": {"lat": 37.11, "lon": -68.94}},
        ],
    }
    j = client.post("/scubas/v1/cable", json=body).json()
    assert [s["id"] for s in j["sections"]] == ["A", "B"]
    assert all(s["length_km"] > 50 for s in j["sections"])
    assert np.isfinite(j["peak"]["v"])


@pytest.mark.parametrize(
    "params",
    [
        {"start": "1989-03-10T00:00Z"},  # before the data
        {"start": "1989-03-14T00:00Z", "end": "1989-03-13T00:00Z"},  # reversed
        {"step": 0},  # step below 1
    ],
)
def test_bad_windows(client, params):
    assert client.get("/scubas/v1/events/tat8-1989", params=params).status_code == 422


def test_unknown_profile_and_event(client):
    body = {"sections": [{"id": "A", "profile": "NOPE", "station": "FRD", "start": {"lat": 39, "lon": -74}, "end": {"lat": 38, "lon": -72}}]}
    assert client.post("/scubas/v1/cable", json=body).status_code == 422
    assert client.get("/scubas/v1/events/carrington-1859").status_code == 404
