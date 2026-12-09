"""XRAP service tests. GOES downloads are replaced by a synthetic series; every model number is
checked against XRAP's own functions, so the service cannot drift from the package."""

import os

import numpy as np
import pandas as pd
import pytest
import xarray as xr
from fastapi.testclient import TestClient

import app as svc
import xrap
from research_api_common import store

PEAK = pd.Timestamp("2017-09-06T12:02Z")


def fake_goes(start, end, *, source="sunpy", **kw):
    t = pd.date_range(pd.Timestamp(start).floor("min"), pd.Timestamp(end).ceil("min"), freq="1min")
    # 1e-4 W m-2 (X1) peak at PEAK, B-level background
    b = 5e-7 + 1e-4 * np.exp(-(((t - PEAK).total_seconds() / 600.0) ** 2))
    return xr.Dataset({"xrsb": ("time", b), "xrsa": ("time", b / 10)}, coords={"time": t.tz_localize(None) if t.tz else t},
                      attrs={"satellite": "GOES-16", "source": source})


@pytest.fixture()
def client(monkeypatch):
    store.clear()
    calls = []
    def spy(*a, **k):
        calls.append(k.get("source"))
        return fake_goes(*a, **k)
    monkeypatch.setattr(svc.xrap, "fetch_goes_xrs", spy)
    c = TestClient(svc.app)
    c.calls = calls
    return c


def test_point_matches_xrap(client):
    r = client.get("/xrap/v1/absorption", params={"time": "2017-09-06T12:02Z", "lat": 20, "lon": 30, "freq": 10})
    assert r.status_code == 200, r.text
    j = r.json()
    chi = float(np.asarray(xrap.solar_zenith_angle(20, 30, PEAK)).ravel()[0])
    ref = float(np.asarray(xrap.absorption(10, chi, j["goes"]["flux_wm2"], model="xrap")).ravel()[0])
    assert j["absorption_db"] == pytest.approx(ref, rel=1e-6, abs=1e-4)
    assert j["goes"]["class"].startswith("X1.0")
    assert j["provenance"]["package"] == "xrap" and "doi:" in j["provenance"]["cite"]
    assert client.calls == ["sunpy"]  # 2017 is history -> science data route


def test_drap2_differs(client):
    p = {"time": "2017-09-06T12:02Z", "lat": 20, "lon": 30, "freq": 10}
    a = client.get("/xrap/v1/absorption", params=p).json()["absorption_db"]
    b = client.get("/xrap/v1/absorption", params={**p, "model": "drap2"}).json()["absorption_db"]
    assert a > 0 and b > 0 and a != b


def test_timeseries_matches_predict(client):
    p = {"start": "2017-09-06T11:00Z", "end": "2017-09-06T13:00Z", "lat": 20, "lon": 30, "freq": 10}
    j = client.get("/xrap/v1/timeseries", params=p).json()
    ds = fake_goes(p["start"], p["end"])
    ref = xrap.AbsorptionModel(freq_mhz=10).predict(20, 30, p["start"], p["end"], xray=ds)
    assert len(j["time"]) == len(ref) == 121
    np.testing.assert_allclose(j["absorption_db"], ref["absorption_db"].round(4), rtol=1e-6, atol=1e-4)


def test_timeseries_window_cap(client):
    r = client.get("/xrap/v1/timeseries", params={"start": "2017-09-01T00:00Z", "end": "2017-09-06T00:00Z", "lat": 0, "lon": 0})
    assert r.status_code == 422


def test_map(client):
    j = client.get("/xrap/v1/map", params={"time": "2017-09-06T12:02Z", "res": 4}).json()
    assert len(j["lat"]) == 46 and len(j["lon"]) == 91
    db = np.array(j["absorption_db"], dtype=float)
    assert db.shape == (46, 91) and db.max() > 1 and (db == 0).any()  # dayside absorbs, nightside zero
    i, k = j["lat"].index(22.0), j["lon"].index(28.0)
    chi = float(np.asarray(xrap.solar_zenith_angle(22.0, 28.0, PEAK)).ravel()[0])
    ref = float(np.asarray(xrap.absorption(10, chi, j["goes"]["flux_wm2"])).ravel()[0])
    assert db[i, k] == pytest.approx(ref, abs=0.006)


def test_validation(client):
    assert client.get("/xrap/v1/absorption", params={"time": "2017-09-06T12:02Z", "lat": 95, "lon": 0}).status_code == 422
    assert client.get("/xrap/v1/absorption", params={"time": "2017-09-06T12:02Z", "lat": 0, "lon": 0, "freq": 50}).status_code == 422
    assert client.get("/xrap/v1/absorption", params={"time": "2017-09-06T12:02Z", "lat": 0, "lon": 0, "model": "x"}).status_code == 422


def test_recent_uses_swpc_feed(client):
    t = (pd.Timestamp.now(tz="UTC") - pd.Timedelta(hours=2)).strftime("%Y-%m-%dT%H:%MZ")
    assert client.get("/xrap/v1/absorption", params={"time": t, "lat": 0, "lon": 0}).status_code == 200
    assert client.calls == ["noaa_json"]


def test_cache(client):
    p = {"time": "2017-09-06T12:02Z", "lat": 20, "lon": 30}
    client.get("/xrap/v1/absorption", params=p)
    client.get("/xrap/v1/absorption", params=p)
    assert len(client.calls) == 1


def test_rate_limit(client):
    codes = [client.get("/xrap/").status_code for _ in range(61)]
    assert codes[:60] == [200] * 60 and codes[60] == 429
    assert client.get("/xrap/health").status_code == 200  # health is never limited


@pytest.mark.skipif(os.environ.get("RUN_LIVE") != "1", reason="live network test; RUN_LIVE=1 to run")
def test_live_now(monkeypatch):
    monkeypatch.undo()
    store.clear()
    j = TestClient(svc.app).get("/xrap/v1/now").json()
    assert j["goes"]["class"] and len(j["lat"]) == 46


def test_archive_fetched_once_per_day(client):
    # the flare-map page asks for the map (±5 min) and the curve (±3 h) of one day: one download
    client.get("/xrap/v1/map", params={"time": "2017-09-06T12:02Z", "res": 4})
    client.get("/xrap/v1/timeseries", params={"start": "2017-09-06T09:02Z", "end": "2017-09-06T15:02Z", "lat": 0, "lon": 0})
    assert client.calls == ["sunpy"]
    # a window over midnight needs both days
    r = client.get("/xrap/v1/timeseries", params={"start": "2017-09-06T22:00Z", "end": "2017-09-07T02:00Z", "lat": 0, "lon": 0})
    assert r.status_code == 200 and len(r.json()["time"]) == 241
    assert client.calls == ["sunpy", "sunpy"]


def test_broken_download_is_retried(client, monkeypatch, tmp_path):
    (tmp_path / "sci_xrsf-l2-avg1m_g16_d20170906_v2-2-2.nc").write_bytes(b"half a file")
    (tmp_path / "sci_xrsf-l2-avg1m_g16_d20170905_v2-2-2.nc").write_bytes(b"other day")
    monkeypatch.setenv("XRAP_CACHE", str(tmp_path))
    tries = []

    def flaky(*a, **k):
        tries.append(1)
        if len(tries) == 1:
            raise RuntimeError("Could not find any timeseries sources to parse")
        return fake_goes(*a, **k)

    monkeypatch.setattr(svc.xrap, "fetch_goes_xrs", flaky)
    r = client.get("/xrap/v1/absorption", params={"time": "2017-09-06T12:02Z", "lat": 20, "lon": 30})
    assert r.status_code == 200 and len(tries) == 2
    assert sorted(f.name for f in tmp_path.iterdir()) == ["sci_xrsf-l2-avg1m_g16_d20170905_v2-2-2.nc"]


def test_archive_gap_is_404(client, monkeypatch):
    def gap(*a, **k):
        raise ValueError("no GOES/XRS avg1m data for 1970-01-01 00:00..1970-01-01 23:59")

    monkeypatch.setattr(svc.xrap, "fetch_goes_xrs", gap)
    r = client.get("/xrap/v1/absorption", params={"time": "1970-01-01T12:00Z", "lat": 0, "lon": 0})
    assert r.status_code == 404


def test_swpc_json_cut_off_is_refetched_uncompressed(monkeypatch):
    def cut_off(url):
        raise ValueError("Expecting ',' delimiter: line 1 column 654646 (char 654645)")

    class Resp:
        def raise_for_status(self):
            pass

        def json(self):
            return [{"ok": 1}]

    seen = {}

    def get(url, timeout, headers):
        seen.update(url=url, headers=headers)
        return Resp()

    monkeypatch.setattr(svc, "_xrap_get_json", cut_off)
    monkeypatch.setattr(svc.requests, "get", get)
    assert xrap.goes._get_json("https://example.org/x.json") == [{"ok": 1}]
    assert seen["headers"] == {"Accept-Encoding": "identity"}
