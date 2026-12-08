"""Live checks against the real data sources (RUN_LIVE=1). The archive test needs SunPy's
download extras, which the unit tests do not exercise."""

import os

import pytest
from fastapi.testclient import TestClient

import app as svc
from research_api_common import store

pytestmark = pytest.mark.skipif(os.environ.get("RUN_LIVE") != "1", reason="live network test; RUN_LIVE=1 to run")


def test_live_archive_2017():
    store.clear()
    r = TestClient(svc.app).get("/xrap/v1/absorption", params={"time": "2017-09-06T12:02Z", "lat": 20, "lon": 30, "freq": 10})
    assert r.status_code == 200, r.text
    assert r.json()["absorption_db"] > 10
