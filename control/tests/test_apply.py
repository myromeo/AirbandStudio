import asyncio
from pathlib import Path

from fastapi.testclient import TestClient

from airband_control.app import create_app
from airband_control.apply import Applier
from airband_control.config import Channel, Config, default_config
from airband_control.controller import Controller
from airband_control.engine import EngineLink, Hub
from airband_control.events import Events
from airband_control.store import Store


def telemetry(config: Config) -> dict[str, object]:
    channels = [{"dev": 0, "freq": c.freq_hz} for c in config.devices[0].channels]
    return {"type": "telemetry", "ts": 0.0, "devices": [], "channels": channels}


def changed() -> Config:
    config = default_config()
    config.devices[0].channels.append(Channel(freq_hz=118_500_000, label="Extra"))
    return config


class Rig:
    def __init__(self, tmp_path: Path) -> None:
        self.store = Store(tmp_path / "data", tmp_path / "run")
        self.store.load()
        self.hub = Hub()
        self.engine = EngineLink(tmp_path / "none.sock", self.hub)
        events = Events(tmp_path / "events.db")
        controller = Controller(self.store, self.engine, events)
        self.applier = Applier(self.store, self.engine, self.hub, events, controller, timeout=0.5)
        self.hub.publish(telemetry(default_config()))

    async def engine_runs(self, config: Config) -> None:
        """A restarted engine: a new connection that keeps sending telemetry."""
        self.engine.generation += 1
        while self.applier.busy():
            self.hub.publish(telemetry(config))
            await asyncio.sleep(0.02)


def test_a_change_the_receiver_returns_from_is_kept(tmp_path: Path) -> None:
    asyncio.run(_a_change_the_receiver_returns_from_is_kept(tmp_path))


async def _a_change_the_receiver_returns_from_is_kept(tmp_path: Path) -> None:
    rig = Rig(tmp_path)
    assert await rig.applier.apply(changed(), "test") is True
    await rig.engine_runs(changed())
    assert rig.applier.status["state"] == "applied"
    assert len(rig.store.load().devices[0].channels) == 8


def test_a_change_the_receiver_does_not_return_from_is_undone(tmp_path: Path) -> None:
    asyncio.run(_a_change_the_receiver_does_not_return_from_is_undone(tmp_path))


async def _a_change_the_receiver_does_not_return_from_is_undone(tmp_path: Path) -> None:
    rig = Rig(tmp_path)
    await rig.applier.apply(changed(), "test")
    # Nothing comes back until the old settings are restored.
    while len(rig.store.load().devices[0].channels) == 8:  # noqa: ASYNC110
        await asyncio.sleep(0.02)
    await rig.engine_runs(default_config())
    assert rig.applier.status["state"] == "rolled_back"
    assert len(rig.store.load().devices[0].channels) == 7


def test_telemetry_from_the_old_engine_does_not_count(tmp_path: Path) -> None:
    asyncio.run(_telemetry_from_the_old_engine_does_not_count(tmp_path))


async def _telemetry_from_the_old_engine_does_not_count(tmp_path: Path) -> None:
    rig = Rig(tmp_path)
    await rig.applier.apply(changed(), "test")
    while rig.applier.busy():
        rig.hub.publish(telemetry(changed()))  # same connection as before
        await asyncio.sleep(0.02)
    assert rig.applier.status["state"] == "failed"
    assert len(rig.store.load().devices[0].channels) == 7


def test_channel_endpoints(tmp_path: Path) -> None:
    with TestClient(create_app(tmp_path / "data", tmp_path / "run")) as client:
        channels = client.get("/api/preset").json()
        body = {"channels": [*channels, {"freq_hz": 118_500_000, "label": "Extra"}]}
        preview = client.post("/api/channels/preview", json=body).json()
        assert preview["restart"] is True
        assert client.post("/api/channels", json=body).status_code == 200
        assert len(client.get("/api/state").json()["config"]["devices"][0]["channels"]) == 8

        twice = {"channels": [channels[0], channels[0]]}
        reply = client.post("/api/channels", json=twice)
        assert reply.status_code == 422
        assert "duplicate" in reply.json()["detail"]

        version = client.get("/api/versions").json()[0]["version"]
        restored = client.post("/api/versions/restore", json={"version": version})
        assert restored.status_code == 200
        assert len(client.get("/api/state").json()["config"]["devices"][0]["channels"]) == 7

        notes_only = {"channels": [{**channels[0], "notes": "n"}, *channels[1:]]}
        preview = client.post("/api/channels/preview", json=notes_only).json()
        assert preview["restart"] is False
