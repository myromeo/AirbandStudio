"""Crystal error tracking, against the simulator's hidden crystal error."""

import asyncio
import math
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parents[2] / "engine-sim"))

from test_controller import SimEngine  # noqa: E402

from airband_control.config import Channel  # noqa: E402
from airband_control.controller import Controller  # noqa: E402
from airband_control.events import Events  # noqa: E402
from airband_control.ppm import PpmTracker  # noqa: E402
from airband_control.store import Store  # noqa: E402


def setup(tmp_path: Path) -> tuple[Store, SimEngine, Events, Controller]:
    store = Store(tmp_path / "data", tmp_path / "run")
    config = store.load()
    config.devices[0].auto_correction = True
    store.save(config)
    engine = SimEngine(store)
    events = Events(tmp_path / "data" / "events.db")
    return store, engine, events, Controller(store, engine, events)  # type: ignore[arg-type]


def loud(engine: SimEngine) -> None:
    """Every channel carries a strong, steady carrier."""
    for c in engine.server.receiver.channels:
        c.burst_left, c.antenna_snr_db = float("inf"), 30.0


async def run(controller: Controller, engine: SimEngine, seconds: float) -> None:
    for _ in range(int(seconds / 0.5)):
        await controller.on_telemetry(engine.tick())


def test_ordinary_traffic_finds_the_crystal_within_minutes(tmp_path: Path) -> None:
    """Short calls on any channel are enough: no constant carrier is needed."""

    async def scenario() -> None:
        store, engine, events, controller = setup(tmp_path)
        engine.server.receiver.devices[0].crystal_ppm = 23.0
        await run(controller, engine, 300)
        correction = store.load().devices[0].correction_ppm
        assert abs(correction - 23) <= 3, correction
        assert engine.server.receiver.devices[0].ppm == correction
        state = controller.ppm.state(0, correction, True, None)
        assert state["source"] == "transmissions" and abs(state["error_ppm"] - 23) < 3, state
        assert [e for e in events.recent() if e["kind"] == "correction"]
        assert events.ppm_history(0, 0)

    asyncio.run(scenario())


def test_a_reference_is_used_alone(tmp_path: Path) -> None:
    async def scenario() -> None:
        store, engine, events, controller = setup(tmp_path)
        receiver = engine.server.receiver
        receiver.devices[0].crystal_ppm = -9.0
        reference = receiver.channels[0]
        reference.tx_ppm, reference.burst_left, reference.antenna_snr_db = 0.0, math.inf, 30.0
        config = store.load()
        config.devices[0].ppm_reference_hz = reference.freq
        store.save(config)
        await run(controller, engine, 120)
        assert abs(store.load().devices[0].correction_ppm + 9) <= 1
        assert controller.ppm.state(0, 0, True, reference.freq)["source"] == "reference"
        assert {p["source"] for p in events.ppm_history(0, 0)} == {"reference"}

    asyncio.run(scenario())


def test_a_muted_reference_alone_in_its_window_is_visited(tmp_path: Path) -> None:
    """The scan skips a window of muted channels, so the controller tunes there itself."""

    async def scenario() -> None:
        store = Store(tmp_path / "data", tmp_path / "run")
        config = store.load()
        device = config.devices[0]
        device.auto_correction = True
        device.channels.append(Channel(freq_hz=136_000_000, label="Reference", mute=True))
        device.ppm_reference_hz = 136_000_000
        store.save(config)
        engine = SimEngine(store)
        receiver = engine.server.receiver
        receiver.devices[0].crystal_ppm = 12.0
        reference = next(c for c in receiver.channels if c.freq == 136_000_000)
        reference.tx_ppm, reference.burst_left, reference.antenna_snr_db = 0.0, math.inf, 30.0
        events = Events(tmp_path / "data" / "events.db")
        controller = Controller(store, engine, events)  # type: ignore[arg-type]
        await run(controller, engine, 240)
        assert abs(store.load().devices[0].correction_ppm - 12) <= 1
        for _ in range(60):  # finish any visit in progress
            if controller.visits[0].until is None:
                break
            await run(controller, engine, 0.5)
        assert receiver.devices[0].held is None, "the visit must let go of the window"

    asyncio.run(scenario())


def test_a_hand_set_value_is_left_alone(tmp_path: Path) -> None:
    async def scenario() -> None:
        store, engine, _, controller = setup(tmp_path)
        config = store.load()
        config.devices[0].auto_correction = False
        store.save(config)
        loud(engine)
        await run(controller, engine, 900)
        assert store.load().devices[0].correction_ppm == 0

    asyncio.run(scenario())


def test_a_change_that_moves_the_measurement_is_undone(tmp_path: Path) -> None:
    """If the correction pushed the wrong way, the measured error would jump by twice the
    step. The tracker must see that, undo it, and give up on the automatic mode."""

    async def scenario() -> None:
        store, engine, _, controller = setup(tmp_path)
        receiver = engine.server.receiver
        receiver.devices[0].crystal_ppm = 20.0
        loud(engine)
        # A dongle whose signals move the other way when the correction is raised.
        original = receiver.step

        def inverted(now: float, dt: float) -> list:
            device = receiver.devices[0]
            real = device.ppm
            device.ppm = -real
            try:
                messages = original(now, dt)
            finally:
                device.ppm = real
            messages[-1]["devices"][0]["ppm"] = real  # the engine still reports what it was told
            return messages

        receiver.step = inverted  # type: ignore[method-assign]
        await run(controller, engine, 600)
        device = store.load().devices[0]
        assert not device.auto_correction, "the automatic mode should have given up"
        assert abs(device.correction_ppm) <= 20

    asyncio.run(scenario())


ATIS = 118_375_000


def carrier_row(freq: int, error_ppm: float, coherence: float, snr_db: float) -> dict:
    """What the engine reports for a carrier whose crystal error is `error_ppm`, with no
    correction applied."""
    return {
        "dev": 0, "freq": freq, "active": True, "snr_db": snr_db,
        "offset_hz": -error_ppm * freq / 1e6, "offset_coh": coherence,
    }  # fmt: skip


def test_a_station_that_never_stops_counts_though_its_snr_reads_zero(tmp_path: Path) -> None:
    """The engine's noise estimate rises to the level of a constant carrier, so an ATIS reads
    about 0 dB however clear it is. It must still be measured."""
    tracker = PpmTracker(Events(tmp_path / "events.db"))
    for step in range(120):
        tracker.feed(0, step * 0.5, 0, [carrier_row(ATIS, 9.0, 0.97, -3.0)], ATIS)
    state = tracker.state(0, 0, True, ATIS)
    assert state["source"] == "reference" and abs(state["error_ppm"] - 9) < 0.1, state
    change = tracker.decide(0, 60.0, 0, ATIS)
    assert change is not None and change.ppm == 9


def test_weak_or_noisy_carriers_are_not_counted_but_are_reported(tmp_path: Path) -> None:
    tracker = PpmTracker(Events(tmp_path / "events.db"))
    for step in range(120):
        tracker.feed(0, step * 0.5, 0, [carrier_row(ATIS, 9.0, 0.12, 12.0)], ATIS)
    state = tracker.state(0, 0, True, ATIS)
    assert state["error_ppm"] is None and state["readings"] == 0
    assert state["best_coherence"] == 0.12 and state["needs_coherence"] == 0.6
