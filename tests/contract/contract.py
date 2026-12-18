"""Protocol contract tests for the patched engine's control socket, standard library only.

    python contract.py --sim PATH_TO_engine-sim    # the simulator
    python contract.py --engine rtl_airband        # the patched engine, fed synthetic IQ

The engine run also checks what only real DSP can show: the noise figure follows a gain
step, the squelch stays closed on noise, transmissions are reported and clipping appears.
"""

from __future__ import annotations

import argparse
import json
import math
import os
import random
import socket
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path
from typing import Any

SAMPLE_RATE = 2_560_000
CENTRE = 120_000_000
CARRIER = 120_200_000  # keyed on and off
CARRIER_ERROR = -1_500  # the carrier is really this far from CARRIER, below it
OFF = 120_400_000  # a second keyed carrier,
OFF_ERROR = 5_800  # so far off that the phase alone would put it at -2.2 kHz
QUIET = 119_700_000  # noise only
FAR = 124_000_000  # second window

Message = dict[str, Any]


class Client:
    def __init__(self, path: Path) -> None:
        deadline = time.monotonic() + 20
        while True:
            try:
                self.sock = socket.socket(socket.AF_UNIX)
                self.sock.connect(str(path))
                break
            except OSError:
                if time.monotonic() > deadline:
                    raise
                time.sleep(0.1)
        self.sock.settimeout(10)
        self.lines = self.sock.makefile("rb")
        self.next_id = 0
        self.events: list[Message] = []

    def read(self) -> Message:
        line = self.lines.readline()
        assert line, "connection closed"
        message = json.loads(line)
        if message["type"] == "tx":
            self.events.append(message)
        return message

    def call(self, cmd: str, **args: Any) -> Message:
        self.next_id += 1
        payload = {"id": self.next_id, "cmd": cmd, **args}
        self.sock.sendall(json.dumps(payload).encode() + b"\n")
        while True:
            message = self.read()
            if message["type"] == "reply" and message["id"] == self.next_id:
                return message

    def telemetry(self, seconds: float = 0.0) -> Message:
        """The first telemetry message at least `seconds` from now."""
        deadline = time.monotonic() + seconds
        while True:
            message = self.read()
            if message["type"] == "telemetry" and time.monotonic() >= deadline:
                return message


def row(telemetry: Message, freq: int) -> Message:
    return next(c for c in telemetry["channels"] if c["freq"] == freq)


def check_protocol(client: Client, freq: int) -> None:
    hello = client.read()
    assert hello["type"] == "hello" and hello["protocol"] == 1

    state = client.call("get_state")["result"]
    assert any(c["freq"] == freq for c in state["channels"])
    gains = client.call("list_gains", dev=0)["result"]["gains_db"]
    assert len(gains) == 29 and gains[0] == 0.0 and gains[-1] == 49.6

    applied = client.call("set_gain", dev=0, mode="manual", gain_db=30)["result"]
    # Approximate: the engine builds with -ffast-math.
    assert applied["mode"] == "manual" and abs(applied["gain_db"] - 29.7) < 1e-6, applied
    assert client.call("set_correction", dev=0, ppm=52)["result"] == {"ppm": 52}
    muted = client.call("set_channel", dev=0, freq=freq, mute=True)["result"]
    assert muted["mute"] is True
    client.call("set_channel", dev=0, freq=freq, mute=False)
    squelch = client.call("set_channel", dev=0, freq=freq, squelch_snr_threshold_db=None)
    assert abs(squelch["result"]["squelch_snr_threshold_db"] - 9.54) < 0.01

    assert client.call("set_audio", dev=0, carrier_normalise=True)["result"] == {
        "carrier_normalise": True
    }
    client.call("set_audio", dev=0, carrier_normalise=False)
    assert client.call("set_spectrum", enabled=True)["result"] == {"enabled": True}
    while (frame := client.read())["type"] != "spectrum":
        pass
    assert len(frame["bins"]) == 256 and frame["sample_rate"] == SAMPLE_RATE, frame
    client.call("set_spectrum", enabled=False)

    switched = client.call("set_gain", dev=0, mode="manual", gain_db=30, rtl_agc=True)["result"]
    assert switched["rtl_agc"] is True, switched
    # Leaving the field out keeps the switch where it is.
    assert client.call("set_gain", dev=0, mode="manual", gain_db=30)["result"]["rtl_agc"] is True
    client.call("set_gain", dev=0, mode="manual", gain_db=30, rtl_agc=False)
    assert client.call("hold_window", dev=0, window=0)["result"] == {"window": 0}
    assert client.call("hold_window", dev=0, window=None)["ok"]
    assert client.call("hold_window", dev=0, window=99)["error"]["code"] == "out_of_range"

    for cmd, args, code in [
        ("nope", {}, "unknown_command"),
        ("set_gain", {"dev": 9, "mode": "manual", "gain_db": 1}, "unknown_device"),
        ("set_gain", {"mode": "manual"}, "bad_request"),
        ("set_correction", {"ppm": 999}, "out_of_range"),
        ("set_channel", {"freq": 1}, "unknown_channel"),
    ]:
        reply = client.call(cmd, **args)
        assert reply["ok"] is False and reply["error"]["code"] == code, (cmd, reply)
    client.sock.sendall(b"[\n")
    while (message := client.read())["type"] != "reply":
        pass
    assert message["error"]["code"] == "bad_request"

    telemetry = client.telemetry()
    device = telemetry["devices"][0]
    for key in ("tuner_gain_db", "gain_mode", "ppm", "clip_ratio", "peak_dbfs", "rms_dbfs",
                "buffer_overflows", "usb_errors", "window"):  # fmt: skip
        assert key in device, key
    for key in ("noise_dbfs", "signal_dbfs", "snr_db", "squelch_open", "active",
                "squelch_threshold_dbfs", "offset_hz", "offset_coh"):  # fmt: skip
        assert key in row(telemetry, freq), key


# ---- the patched engine ----


def iq_block(amplitude: float, seed: int) -> bytes:
    """0.1 s of 2 LSB noise, plus two carriers. Repeats without a phase jump."""
    rng = random.Random(seed)
    steps = [
        2 * math.pi * (freq - CENTRE) / SAMPLE_RATE
        for freq in (CARRIER + CARRIER_ERROR, OFF + OFF_ERROR)
    ]
    out = bytearray()
    for n in range(SAMPLE_RATE // 10):
        for wave in (math.cos, math.sin):
            value = 127.5 + rng.gauss(0, 2) + sum(amplitude * wave(step * n) for step in steps)
            out.append(min(255, max(0, round(value))))
    return bytes(out)


def feed(fifo: Path, stop: threading.Event) -> None:
    """Carrier on for 2 s, off for 3 s. The reader sets the pace."""
    on, off = iq_block(10, 1), iq_block(0, 2)
    try:
        with fifo.open("wb") as pipe:
            n = 0
            while not stop.is_set():
                pipe.write(on if n % 50 < 20 else off)
                n += 1
    except BrokenPipeError:
        pass


def engine_conf(directory: Path, windows: bool) -> str:
    def channel(freq: int, window: int) -> str:
        extra = f"window = {window}; " if windows else ""
        # As airband-control writes it: the filter can then be switched live.
        extra += "bandwidth = 0; " if freq in (CARRIER, OFF) else ""
        output = 'type = "udp_stream"; dest_address = "127.0.0.1"; dest_port = "9";'
        return f"{{ freq = {freq}; {extra}outputs: ( {{ {output} }} ); }}"

    rows = [channel(CARRIER, 0), channel(QUIET, 0), channel(OFF, 0)]
    rows += [channel(FAR, 1)] if windows else []
    tuning = (
        f"windows = ( {CENTRE}, {FAR + 100_000} ); window_dwell = 1.0;"
        if windows
        else f"centerfreq = {CENTRE};"
    )
    return f"""
fft_size = 512;
control_socket = "{directory}/engine.sock";
devices: ( {{
  type = "file"; filepath = "{directory}/iq"; speedup_factor = 1.0;
  sample_rate = {SAMPLE_RATE}; gain = 29.7; mode = "multichannel"; {tuning}
  channels: ( {", ".join(rows)} );
}} );
"""


class Engine:
    def __init__(self, binary: str, windows: bool = False) -> None:
        self.tmp = tempfile.TemporaryDirectory(prefix="ab-")
        directory = Path(self.tmp.name)
        os.mkfifo(directory / "iq")
        (directory / "engine.conf").write_text(engine_conf(directory, windows))
        self.stop = threading.Event()
        self.log = (directory / "log").open("w+")
        self.process = subprocess.Popen(
            [binary, "-F", "-e", "-c", str(directory / "engine.conf")],
            stdout=self.log,
            stderr=subprocess.STDOUT,
        )
        threading.Thread(target=feed, args=(directory / "iq", self.stop), daemon=True).start()
        self.client = Client(directory / "engine.sock")

    def close(self) -> None:
        self.stop.set()
        if self.process.poll() is None:
            self.process.terminate()
            self.process.wait(10)
        self.log.seek(0)
        sys.stderr.write(self.log.read()[-2000:])
        self.tmp.cleanup()


def quiet_telemetry(client: Client, seconds: float) -> Message:
    """Telemetry taken while the keyed carrier is off."""
    message = client.telemetry(seconds)
    while row(message, CARRIER)["snr_db"] > 6:
        message = client.telemetry()
    return client.telemetry(0.6)


def check_dsp(client: Client) -> None:
    base = quiet_telemetry(client, 6)
    noise = row(base, QUIET)["noise_dbfs"]
    assert not row(base, QUIET)["squelch_open"], row(base, QUIET)
    assert base["devices"][0]["clip_ratio"] == 0, base["devices"][0]

    # The carrier must show in the right slice of the spectrum, above the noise around it.
    client.call("set_spectrum", enabled=True)
    slot = (CARRIER - CENTRE) * 256 // SAMPLE_RATE + 128
    contrast = 0
    deadline = time.monotonic() + 8
    while time.monotonic() < deadline:
        message = client.read()
        if message["type"] == "spectrum":
            bins = message["bins"]
            contrast = max(contrast, bins[slot] - sorted(bins)[128])
    assert contrast > 20, contrast
    client.call("set_spectrum", enabled=False)

    # A transmission must keep reading as signal for as long as it lasts, not become noise.
    strong = []
    for _ in range(14):
        strong.append(row(client.telemetry(), CARRIER)["snr_db"] > 20)
    assert "111" in "".join("1" if x else "0" for x in strong), strong
    closes = [e for e in client.events if e["event"] == "close" and e["freq"] == CARRIER]
    assert closes and closes[-1]["duration_s"] > 1 and closes[-1]["peak_snr_db"] > 20, closes

    # +12.5 dB: the noise figure must follow at once and the squelch must stay shut.
    up = client.call("set_gain", dev=0, mode="manual", gain_db=42.1)["result"]["gain_db"]
    stepped = quiet_telemetry(client, 2.5)
    rise = row(stepped, QUIET)["noise_dbfs"] - noise
    assert abs(rise - (up - 29.7)) < 2, f"noise rose {rise:.1f} dB for a {up - 29.7:.1f} dB step"
    for _ in range(6):
        assert not row(client.telemetry(), QUIET)["squelch_open"]

    client.call("set_gain", dev=0, mode="manual", gain_db=49.6)
    clip = max(client.telemetry()["devices"][0]["clip_ratio"] for _ in range(12))
    assert clip > 0.001, clip

    client.call("set_gain", dev=0, mode="manual", gain_db=29.7)
    back = quiet_telemetry(client, 2.5)
    assert abs(row(back, QUIET)["noise_dbfs"] - noise) < 2


def check_offset(client: Client) -> None:
    """The carrier offset follows what is really on the air, including past the point
    where the phase alone wraps, and says nothing about noise."""
    readings: dict[int, list[float]] = {CARRIER: [], OFF: [], QUIET: []}
    trace: list[tuple[float | None, float | None, float]] = []
    deadline = time.monotonic() + 14
    while time.monotonic() < deadline:
        message = client.telemetry()
        for freq, values in readings.items():
            reading = row(message, freq)
            assert "offset_hz" in reading and "offset_coh" in reading, reading
            if freq == CARRIER:
                trace.append((reading["offset_hz"], reading["offset_coh"], reading["snr_db"]))
            if reading["offset_hz"] is not None and reading["offset_coh"] > 0.6:
                values.append(reading["offset_hz"])
    for freq, error in ((CARRIER, CARRIER_ERROR), (OFF, OFF_ERROR)):
        values = sorted(readings[freq])
        assert len(values) >= 3, (freq, values)
        median = values[len(values) // 2]
        assert abs(median - error) < 100, (freq, error, values, trace)
    assert not readings[QUIET], readings[QUIET]


def opened(client: Client, seconds: float) -> dict[int, bool]:
    found = {CARRIER: False, OFF: False}
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        message = client.telemetry()
        for freq in found:
            found[freq] |= row(message, freq)["squelch_open"]
    return found


def check_filter(client: Client) -> None:
    """The filter before the detector switches live and keeps a carrier 1.5 kHz off centre.
    (The one 5.8 kHz off still opens: the channel's 8 kHz stream folds it to -2.2 kHz,
    inside the filter.)"""
    assert client.call("set_channel", dev=0, freq=QUIET, bandwidth_hz=6000)["error"]["code"] == (
        "restart_needed"
    )
    assert client.call("set_channel", dev=0, freq=CARRIER, bandwidth_hz=500)["error"]["code"] == (
        "out_of_range"
    )
    for freq, hz in ((CARRIER, 6000), (OFF, 5000)):
        result = client.call("set_channel", dev=0, freq=freq, bandwidth_hz=hz)["result"]
        assert result["bandwidth_hz"] == hz, result
    state = client.call("get_state")["result"]["channels"]
    assert next(c for c in state if c["freq"] == CARRIER)["bandwidth_hz"] == 6000
    client.telemetry(2)  # let any call in progress finish
    client.events.clear()
    after = opened(client, 12)
    assert after[CARRIER], after
    closes = [e for e in client.events if e["event"] == "close" and e["freq"] == CARRIER]
    assert closes and closes[-1]["peak_snr_db"] > 20, closes
    for freq in (CARRIER, OFF):
        result = client.call("set_channel", dev=0, freq=freq, bandwidth_hz=None)["result"]
        assert result["bandwidth_hz"] == 0, result


def check_windows(client: Client) -> None:
    seen: dict[int, set[bool]] = {QUIET: set(), FAR: set()}
    deadline = time.monotonic() + 15
    while time.monotonic() < deadline and any(len(v) < 2 for v in seen.values()):
        message = client.telemetry()
        for freq, values in seen.items():
            values.add(row(message, freq)["active"])
        assert not (row(message, QUIET)["active"] and row(message, FAR)["active"])
    assert seen == {QUIET: {True, False}, FAR: {True, False}}, seen

    # A held window stays tuned for longer than the dwell time.
    client.call("hold_window", dev=0, window=1)
    deadline = time.monotonic() + 5
    while not row(client.telemetry(), FAR)["active"]:
        assert time.monotonic() < deadline
    for _ in range(8):
        assert row(client.telemetry(), FAR)["active"]
    client.call("hold_window", dev=0, window=None)

    # A window with nothing but muted channels is passed over.
    client.call("set_channel", dev=0, freq=FAR, mute=True)
    deadline = time.monotonic() + 5
    while not row(client.telemetry(), QUIET)["active"]:
        assert time.monotonic() < deadline
    for _ in range(8):
        assert row(client.telemetry(), QUIET)["active"]
    client.call("set_channel", dev=0, freq=FAR, mute=False)


def run_engine(binary: str) -> None:
    engine = Engine(binary)
    try:
        check_protocol(engine.client, CARRIER)
        check_dsp(engine.client)
        check_offset(engine.client)
        check_filter(engine.client)
        assert engine.client.call("reload", reason="test")["ok"]
        assert engine.process.wait(10) == 75, engine.process.returncode
        print(
            "PASS protocol, gain, squelch, transmissions, clipping, carrier offset, filter, reload"
        )
    finally:
        engine.close()

    engine = Engine(binary, windows=True)
    try:
        check_windows(engine.client)
        print("PASS window scanning")
    finally:
        engine.close()


def run_sim(source: Path) -> None:
    with tempfile.TemporaryDirectory(prefix="ab-") as tmp:
        channels = [
            {"freq_hz": QUIET, "mute": False, "squelch_snr_db": None, "window": 0},
        ]
        device = {"dev": 0, "sample_rate": SAMPLE_RATE, "fft_size": 512, "gain_db": 29.7,
                  "correction_ppm": 0, "channels": channels}  # fmt: skip
        Path(tmp, "channels.json").write_text(json.dumps({"devices": [device]}))
        env = {**os.environ, "AIRBAND_RUN": tmp, "PYTHONPATH": str(source)}
        process = subprocess.Popen([sys.executable, "-m", "airband_sim.server"], env=env)
        try:
            client = Client(Path(tmp, "engine.sock"))
            check_protocol(client, QUIET)
            assert client.call("reload")["ok"]
            assert process.wait(10) == 75
            print("PASS protocol (simulator)")
        finally:
            if process.poll() is None:
                process.terminate()


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument("--engine", help="path or name of the patched rtl_airband")
    group.add_argument("--sim", type=Path, help="directory holding the airband_sim package")
    arguments = parser.parse_args()
    run_engine(arguments.engine) if arguments.engine else run_sim(arguments.sim.resolve())
