from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from airband_control.app import create_app


@pytest.fixture
def client(tmp_path: Path):
    app = create_app(tmp_path / "data", tmp_path / "run")
    with TestClient(app) as c:
        yield c


EVIL = {"origin": "https://evil.example"}


def test_no_sign_in_but_other_sites_cannot_change_or_listen(client: TestClient) -> None:
    config = client.get("/api/state").json()["config"]
    assert client.put("/api/config", json=config).status_code == 204
    assert client.put("/api/config", json=config, headers=EVIL).status_code == 403
    with (
        pytest.raises(WebSocketDisconnect),
        client.websocket_connect("/ws/live", headers=EVIL) as ws,
    ):
        ws.receive_json()


def test_websocket_streams_telemetry(client: TestClient) -> None:
    client.app.state.hub.publish({"type": "telemetry", "channels": []})
    with client.websocket_connect("/ws/live") as ws:
        assert ws.receive_json()["type"] == "telemetry"


def test_changes_need_a_connected_receiver(client: TestClient) -> None:
    reply = client.post("/api/receiver", json={"gain_db": 40})
    assert reply.status_code == 503
    assert client.get("/api/state").json()["config"]["devices"][0]["gain_db"] == 29.7


def test_changes_are_sent_to_the_receiver_then_stored(client: TestClient) -> None:
    sent: list[tuple[str, dict]] = []

    async def fake(cmd: str, **args: object) -> dict:
        sent.append((cmd, args))
        return {}

    client.app.state.engine.request = fake
    change = {"gain_db": 40, "correction_ppm": 52}
    assert client.post("/api/receiver", json=change).status_code == 204
    mute = {"freq_hz": 119_700_000, "mute": True}
    assert client.post("/api/channel", json=mute).status_code == 204
    assert [c for c, _ in sent] == ["set_gain", "set_correction", "set_channel"]
    assert sent[2][1] == {"dev": 0, "freq": 119_700_000, "mute": True}
    device = client.get("/api/state").json()["config"]["devices"][0]
    assert (device["gain_db"], device["correction_ppm"]) == (40.2, 52)
    assert device["channels"][0]["mute"] is True

    tight = {"freq_hz": 119_700_000, "bandwidth": "tight"}
    assert client.post("/api/channel", json=tight).status_code == 204
    assert sent[3] == ("set_channel", {"dev": 0, "freq": 119_700_000, "bandwidth_hz": 5000})
    channel = client.get("/api/state").json()["config"]["devices"][0]["channels"][0]
    assert channel["bandwidth"] == "tight"


def test_automatic_gain_needs_a_sweep(client: TestClient) -> None:
    reply = client.post("/api/receiver", json={"gain_mode": "auto"})
    assert reply.status_code == 409
    assert client.post("/api/sweep", json={}).status_code == 503


def test_restart_settings_are_stored(client: TestClient) -> None:
    change = {"sample_rate": 2_048_000, "fft_size": 1024}
    assert client.post("/api/receiver/restart", json=change).status_code == 204
    device = client.get("/api/state").json()["config"]["devices"][0]
    assert (device["sample_rate"], device["fft_size"]) == (2_048_000, 1024)
    assert client.get("/api/receiver").json()["events"][0]["kind"] == "config"
    assert client.get("/api/plan?sample_rate=1024000").json()["windows"]


def test_sweep_restores_the_stored_gain_despite_late_telemetry(client: TestClient) -> None:

    async def fake(cmd: str, **args: object) -> dict:
        return {"gains_db": [12.5, 29.7, 40.2, 49.6]} if cmd == "list_gains" else {}

    client.app.state.engine.request = fake
    stale = {"type": "telemetry", "ts": 1.0, "channels": [], "devices": []}
    stale["devices"] = [{"dev": 0, "tuner_gain_db": 40.2, "gain_mode": "manual"}]
    client.app.state.hub.publish(stale)
    assert client.post("/api/sweep", json={}).status_code == 204
    assert client.app.state.controller.sweeps[0].previous == 29.7


def test_dongle_serial_comes_from_the_deployment(tmp_path: Path) -> None:
    app = create_app(tmp_path / "data", tmp_path / "run", serial="00000001")
    with TestClient(app):
        conf = (tmp_path / "run" / "rtl_airband.conf").read_text()
    assert 'serial = "00000001";' in conf


def test_a_global_filter_reaches_every_channel_and_ended_calls_are_listed(
    client: TestClient,
) -> None:
    sent: list[tuple[str, dict]] = []

    async def fake(cmd: str, **args: object) -> dict:
        sent.append((cmd, args))
        return {}

    client.app.state.engine.request = fake
    reply = client.post("/api/receiver", json={"bandwidth": "narrow"})
    assert reply.status_code == 204
    device = client.get("/api/state").json()["config"]["devices"][0]
    assert {c["bandwidth"] for c in device["channels"]} == {"narrow"}
    assert len(sent) == len(device["channels"])
    assert all(a["bandwidth_hz"] == 6000 for _, a in sent)

    hub = client.app.state.hub
    hub.publish({"type": "tx", "event": "open", "ts": 1.0, "dev": 0, "freq": 119_700_000})
    close = {"type": "tx", "event": "close", "dev": 0, "freq": 119_700_000}
    hub.publish({**close, "ts": 5.0, "duration_s": 4.0, "peak_snr_db": 21.5})
    hub.publish({**close, "ts": 9.0, "duration_s": 2.0, "peak_snr_db": 18.0})
    calls = client.get("/api/calls").json()
    assert [c["ts"] for c in calls] == [9.0, 5.0]
    assert calls[0]["duration_s"] == 2.0


def test_a_refused_channel_keeps_the_filters_already_changed(client: TestClient) -> None:
    from airband_control.engine import EngineError

    sent: list[int] = []

    async def fake(cmd: str, **args: object) -> dict:
        sent.append(int(args["freq"]))  # type: ignore[call-overload]
        if len(sent) == 2:
            raise EngineError("device_error", "refused")
        return {}

    client.app.state.engine.request = fake
    reply = client.post("/api/receiver", json={"bandwidth": "tight"})
    assert reply.status_code >= 400
    channels = client.get("/api/state").json()["config"]["devices"][0]["channels"]
    assert [c["bandwidth"] for c in channels[:3]] == ["tight", "full", "full"]
