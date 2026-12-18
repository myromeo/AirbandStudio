import asyncio
import json
import tempfile
from pathlib import Path

import pytest

from airband_sim.model import GAINS_DB, Receiver, noise_floor_dbfs
from airband_sim.server import RELOAD_EXIT_CODE, Server, run

CHANNELS = {
    "devices": [
        {
            "dev": 0,
            "sample_rate": 2_560_000,
            "fft_size": 512,
            "gain_db": 29.7,
            "correction_ppm": 52,
            "channels": [{"freq_hz": 119_700_000, "mute": False, "squelch_snr_db": None}],
        }
    ]
}


def slope(low: float, high: float) -> float:
    return (noise_floor_dbfs(high) - noise_floor_dbfs(low)) / (high - low)


def test_noise_model_has_a_knee() -> None:
    assert slope(0.0, 7.7) < 0.1
    assert slope(40.2, 48.0) > 0.95
    assert slope(22.9, 28.0) == pytest.approx(0.8, abs=0.05)


def test_clipping_appears_only_at_high_gain() -> None:
    receiver = Receiver.from_channel_list(CHANNELS, seed=1)
    server = Server(receiver)
    assert receiver.step(0, 0.5)[-1]["devices"][0]["clip_ratio"] < 0.001
    server.execute({"cmd": "set_gain", "mode": "manual", "gain_db": 40})
    assert receiver.step(1, 0.5)[-1]["devices"][0]["clip_ratio"] > 0.001


def test_transmissions_open_and_close() -> None:
    receiver = Receiver.from_channel_list(CHANNELS, seed=3)
    events = [m for i in range(2000) for m in receiver.step(i / 2, 0.5) if m["type"] == "tx"]
    assert {e["event"] for e in events} == {"open", "close"}


def test_commands_and_errors() -> None:
    server = Server(Receiver.from_channel_list(CHANNELS))

    def ask(**request: object) -> dict:
        return server.reply(json.dumps({"id": 1, **request}).encode())

    assert ask(cmd="list_gains")["result"]["gains_db"] == list(GAINS_DB)
    assert ask(cmd="set_gain", mode="manual", gain_db=30)["result"]["gain_db"] == 29.7
    assert ask(cmd="set_correction", ppm=999)["error"]["code"] == "out_of_range"
    assert ask(cmd="set_channel", freq=1)["error"]["code"] == "unknown_channel"
    assert ask(cmd="nope")["error"]["code"] == "unknown_command"
    assert server.reply(b"[")["error"]["code"] == "bad_request"


def test_socket_round_trip() -> None:
    async def scenario(tmp_path: Path) -> None:
        (tmp_path / "channels.json").write_text(json.dumps(CHANNELS))
        task = asyncio.create_task(run(tmp_path))
        while not (tmp_path / "engine.sock").exists():
            assert not task.done(), task.exception()
            await asyncio.sleep(0.05)
        reader, writer = await asyncio.open_unix_connection(str(tmp_path / "engine.sock"))
        assert json.loads(await reader.readline())["type"] == "hello"
        assert json.loads(await reader.readline())["type"] in ("telemetry", "tx")
        writer.write(b'{"id":1,"cmd":"reload"}\n')
        assert await asyncio.wait_for(task, 5) == RELOAD_EXIT_CODE
        writer.close()

    # Unix socket paths are length limited, so this needs a short temporary directory.
    with tempfile.TemporaryDirectory(prefix="ab-") as short:
        asyncio.run(asyncio.wait_for(scenario(Path(short)), 20))
