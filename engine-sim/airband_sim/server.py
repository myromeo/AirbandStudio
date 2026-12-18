"""Serves the engine's control protocol on a Unix socket, for the channels in the config."""

from __future__ import annotations

import asyncio
import json
import logging
import os
import sys
import time
from pathlib import Path
from typing import Any

from .model import DEFAULT_SQUELCH_DB, GAINS_DB, Device, Message, Receiver

INTERVAL = 0.5
MAX_LINE = 64 * 1024
RELOAD_EXIT_CODE = 75
log = logging.getLogger("airband.sim")


class CommandError(Exception):
    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code


def _number(value: Any, low: float, high: float) -> float:
    if isinstance(value, bool) or not isinstance(value, int | float):
        raise CommandError("bad_request", "expected a number")
    if not low <= value <= high:
        raise CommandError("out_of_range", f"expected {low} to {high}")
    return float(value)


class Server:
    def __init__(self, receiver: Receiver) -> None:
        self.receiver = receiver
        self.writer: asyncio.StreamWriter | None = None
        self.reload = asyncio.Event()
        self.seq = 0
        self.spectrum = False

    def _device(self, request: Message) -> Device:
        for device in self.receiver.devices:
            if device.dev == request.get("dev", 0):
                return device
        raise CommandError("unknown_device", "no such device")

    def execute(self, request: Message) -> Message:
        match request.get("cmd"):
            case "get_state":
                return {
                    "devices": [vars(d) for d in self.receiver.devices],
                    "channels": [
                        {
                            "dev": c.dev,
                            "freq": c.freq,
                            "mute": c.mute,
                            "squelch_snr_threshold_db": c.squelch_snr_db,
                            "bandwidth_hz": c.bandwidth_hz,
                        }
                        for c in self.receiver.channels
                    ],
                }
            case "list_gains":
                self._device(request)
                return {"gains_db": list(GAINS_DB)}
            case "set_gain":
                device = self._device(request)
                mode = request.get("mode")
                if mode not in ("manual", "tuner_agc"):
                    raise CommandError("bad_request", "unknown mode")
                if mode == "manual":
                    wanted = _number(request.get("gain_db"), 0, 50)
                    device.gain_db = min(GAINS_DB, key=lambda g: abs(g - wanted))
                device.gain_mode = mode
                device.rtl_agc = bool(request.get("rtl_agc", device.rtl_agc))
                return {"mode": mode, "gain_db": device.gain_db, "rtl_agc": device.rtl_agc}
            case "hold_window":
                device = self._device(request)
                window = request.get("window")
                if window is not None:
                    window = int(_number(window, 0, 1000))
                    if window >= device.window_count:
                        raise CommandError("out_of_range", "window")
                device.held = window
                return {"window": window}
            case "set_correction":
                device = self._device(request)
                device.ppm = int(_number(request.get("ppm"), -200, 200))
                return {"ppm": device.ppm}
            case "set_channel":
                for c in self.receiver.channels:
                    if (c.dev, c.freq) != (request.get("dev", 0), request.get("freq")):
                        continue
                    if "mute" in request:
                        c.mute = bool(request["mute"])
                    if "squelch_snr_threshold_db" in request:
                        value = request["squelch_snr_threshold_db"]
                        c.squelch_snr_db = None if value is None else _number(value, 0, 60)
                    if "bandwidth_hz" in request:
                        value = request["bandwidth_hz"]
                        hz = 0 if value is None else int(_number(value, 0, 7900))
                        if 0 < hz < 1000:
                            raise CommandError("out_of_range", "expected 0 or 1000 to 7900")
                        c.bandwidth_hz = hz
                    threshold = c.squelch_snr_db
                    return {
                        "bandwidth_hz": c.bandwidth_hz,
                        "mute": c.mute,
                        "squelch_snr_threshold_db": DEFAULT_SQUELCH_DB
                        if threshold is None
                        else threshold,
                    }
                raise CommandError("unknown_channel", "no such channel")
            case "set_spectrum":
                if not isinstance(request.get("enabled"), bool):
                    raise CommandError("bad_request", "expected true or false")
                self.spectrum = request["enabled"]
                return {"enabled": self.spectrum}
            case "set_audio":
                device = self._device(request)
                if not isinstance(request.get("carrier_normalise"), bool):
                    raise CommandError("bad_request", "expected true or false")
                device.carrier_normalise = request["carrier_normalise"]
                return {"carrier_normalise": device.carrier_normalise}
            case "reload":
                self.reload.set()
                return {}
            case _:
                raise CommandError("unknown_command", "unknown command")

    def reply(self, line: bytes) -> Message:
        ident = None
        try:
            request = json.loads(line)
            if not isinstance(request, dict):
                raise CommandError("bad_request", "expected an object")
            ident = request.get("id")
            return {"type": "reply", "id": ident, "ok": True, "result": self.execute(request)}
        except CommandError as error:
            failure = {"code": error.code, "message": str(error)}
        except ValueError:
            failure = {"code": "bad_request", "message": "not JSON"}
        return {"type": "reply", "id": ident, "ok": False, "error": failure}

    def send(self, message: Message) -> None:
        if self.writer is None or self.writer.is_closing():
            return
        # Drop telemetry rather than buffer without limit behind a slow reader.
        if message["type"] == "telemetry" and self.writer.transport.get_write_buffer_size() > (
            MAX_LINE
        ):
            return
        self.writer.write(json.dumps(message).encode() + b"\n")

    async def handle(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        if self.writer:
            self.writer.close()
        self.writer = writer
        self.spectrum = False
        self.send({"type": "hello", "protocol": 1, "engine": "sim", "features": ["gain", "ppm"]})
        try:
            while line := await reader.readline():
                self.send(self.reply(line))
        except (OSError, ValueError):
            pass
        finally:
            writer.close()

    async def ticks(self) -> None:
        last = time.monotonic()
        while True:
            await asyncio.sleep(INTERVAL)
            now = time.monotonic()
            for message in self.receiver.step(time.time(), now - last):
                if message["type"] == "telemetry":
                    self.seq += 1
                    message["seq"] = self.seq
                self.send(message)
            if self.spectrum:
                for frame in self.receiver.spectrum(time.time()):
                    self.send(frame)
            last = now


async def run(run_dir: Path) -> int:
    channels = run_dir / "channels.json"
    while not channels.exists():  # noqa: ASYNC110 - waiting for another container
        await asyncio.sleep(0.5)
    restart = run_dir / "engine.restart"

    def key() -> str:
        return restart.read_text() if restart.exists() else ""

    started_with = key()
    text = channels.read_text()
    server = Server(Receiver.from_channel_list(json.loads(text)))
    path = run_dir / "engine.sock"
    path.unlink(missing_ok=True)
    listener = await asyncio.start_unix_server(server.handle, str(path), limit=MAX_LINE)
    os.chmod(path, 0o660)
    log.info("simulating %d channels on %s", len(server.receiver.channels), path)
    ticker = asyncio.create_task(server.ticks())
    try:
        while not server.reload.is_set() and key() == started_with:  # noqa: ASYNC110
            await asyncio.sleep(1)
        await asyncio.sleep(0.1)  # let a reload reply leave
        return RELOAD_EXIT_CODE
    finally:
        ticker.cancel()
        listener.close()


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s %(message)s")
    sys.exit(asyncio.run(run(Path(os.environ.get("AIRBAND_RUN", "/run/airband")))))


if __name__ == "__main__":
    main()
