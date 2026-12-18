"""The whole loop: controller, engine commands, stored config, against the simulator."""

import asyncio
import json
import sys
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).parents[2] / "engine-sim"))

from airband_sim import model, server  # noqa: E402

from airband_control.config import Channel  # noqa: E402
from airband_control.controller import Controller  # noqa: E402
from airband_control.events import Events  # noqa: E402
from airband_control.generator import render_channels_json  # noqa: E402
from airband_control.store import Store  # noqa: E402


class SimEngine:
    """Runs the simulator's commands directly, without a socket."""

    def __init__(self, store: Store) -> None:
        channels = json.loads(render_channels_json(store.load()))
        self.server = server.Server(model.Receiver.from_channel_list(channels, seed=3))
        self.ts = 0.0

    async def request(self, cmd: str, **args: Any) -> dict[str, Any]:
        return self.server.execute({"cmd": cmd, **args})

    def tick(self) -> dict[str, Any]:
        self.ts += 0.5
        return self.server.receiver.step(self.ts, 0.5)[-1]

    @property
    def gain(self) -> float:
        return self.server.receiver.devices[0].gain_db


def test_sweep_then_automatic_gain(tmp_path: Path) -> None:
    async def scenario() -> None:
        store = Store(tmp_path / "data", tmp_path / "run")
        engine = SimEngine(store)
        events = Events(tmp_path / "data" / "events.db")
        controller = Controller(store, engine, events)  # type: ignore[arg-type]

        async def until_swept() -> None:
            while controller.sweeping(0):
                await controller.on_telemetry(engine.tick())

        await controller.on_telemetry(engine.tick())
        await controller.start_sweep(0, store.load().devices[0], 29.7)
        await until_swept()
        result = controller.result(0)
        assert result and engine.gain == 29.7  # manual mode: the old gain comes back

        config = store.load()
        config.devices[0].gain_mode = "auto"
        store.save(config)
        await controller.start_sweep(0, config.devices[0], 29.7)
        await until_swept()
        chosen = controller.result(0)["chosen_db"]  # type: ignore[index]
        assert engine.gain == chosen == store.load().devices[0].gain_db

        # A transmitter nearby: force an overload and watch the guard react.
        await controller.apply(0, 40.2, "")
        for _ in range(20):
            await controller.on_telemetry(engine.tick())
        assert engine.gain < 40.2
        assert events.recent()[0]["reason"].startswith("Lowered")

        await controller.start_sweep(0, config.devices[0], engine.gain)
        before = controller.sweeps[0].previous
        await controller.stop_sweep(0, "Sweep stopped")
        assert engine.gain == before

        # The nightly sweep starts in its hour, once the last one is from an earlier day.
        config = store.load()
        config.devices[0].auto.nightly_hour_utc = 0
        store.save(config)
        await controller.on_telemetry(engine.tick())
        assert controller.sweeping(0)

    asyncio.run(scenario())


def test_a_sweep_against_a_reference_holds_its_window(tmp_path: Path) -> None:
    async def scenario() -> None:
        store = Store(tmp_path / "data", tmp_path / "run")
        config = store.load()
        device = config.devices[0]
        device.channels.append(Channel(freq_hz=118_375_000, label="ATIS", mute=True))
        device.auto.reference_hz = 118_375_000
        store.save(config)
        engine = SimEngine(store)
        controller = Controller(store, engine, Events(tmp_path / "data" / "events.db"))  # type: ignore[arg-type]
        await controller.on_telemetry(engine.tick())
        await controller.start_sweep(0, device, 29.7)
        assert engine.server.receiver.devices[0].held == 0
        while controller.sweeping(0):
            await controller.on_telemetry(engine.tick())
        result = controller.result(0)
        assert result and result["method"] == "snr"
        assert result["chosen_db"] in (22.9, 25.4, 28.0, 29.7)
        assert engine.server.receiver.devices[0].held is None

    asyncio.run(scenario())
