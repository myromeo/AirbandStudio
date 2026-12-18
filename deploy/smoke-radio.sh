#!/bin/sh
# Runs the whole image with random noise as the receiver's input instead of a dongle,
# then checks Icecast, telemetry, the audio proxy and that gain and mute change while
# audio streams, without an engine restart, and that a gain sweep completes.
# Uses its own Compose project and removes it afterwards.
set -eu
cd "$(dirname "$0")"

export AIRBAND_PORT="${SMOKE_PORT:-18080}"
compose() { docker compose -p airband-smoke -f compose.yaml --profile noise "$@"; }
cleanup() {
    compose down -v --remove-orphans >/dev/null 2>&1
    rm -f "${gap:-}"
}
trap cleanup EXIT
[ -z "${SMOKE_KEEP:-}" ] || trap - EXIT
gap=$(mktemp)
base="http://127.0.0.1:$AIRBAND_PORT"

compose up -d --build --wait noise
sleep 12
logs=$(compose logs noise 2>&1)
echo "$logs" | grep -E "Connected to|rror|arning" || true
echo "$logs" | grep -q "Connected to 127.0.0.1:8000" || { echo "$logs"; echo "FAIL: engine"; exit 1; }

# Telemetry starts once the engine has planned its FFT, which takes a few seconds.
for _ in $(seq 30); do
    health=$(curl -fsS "$base/api/health")
    echo "$health" | grep -q '"engine":true' && break
    sleep 1
done
echo "health: $health"
echo "$health" | grep -q '"engine":true' || { echo "FAIL: no telemetry"; exit 1; }
mount=$(curl -fsS "$base/api/state" | sed -n 's/.*"mounts":\[{"name":"\([^"]*\)".*/\1/p')

# Reads one telemetry message from the engine's socket.
telemetry() {
    compose exec -T noise /venv/bin/python -c '
import json, socket
s = socket.socket(socket.AF_UNIX)
s.settimeout(10)
s.connect("/run/airband/engine.sock")
for line in s.makefile():
    message = json.loads(line)
    if message["type"] == "telemetry":
        print(json.dumps(message["devices"][0]))
        break
'
}
change() {
    curl -fsS -H 'content-type: application/json' \
        -d "$2" "$base$1"
}

for _ in $(seq 30); do
    code=$(curl -s --max-time 1 -o /dev/null -w '%{http_code}' "$base/audio/$mount" || true)
    [ "$code" = 200 ] && break
    sleep 1
done

# Times the audio stream while the receiver is reconfigured underneath it.
python3 -I - "$base/audio/$mount" >"$gap" <<'PY' &
import sys, time, urllib.request
with urllib.request.urlopen(sys.argv[1], timeout=10) as stream:
    stream.read1(65536)
    start = last = time.monotonic()
    total = longest = 0.0
    while last - start < 12:
        chunk = stream.read1(65536)
        if not chunk:
            sys.exit("stream ended")
        now = time.monotonic()
        total, longest, last = total + len(chunk), max(longest, now - last), now
print(int(total), round(longest * 1000))
PY
reader=$!
sleep 4
change /api/receiver '{"gain_db": 40.2, "correction_ppm": 5}'
change /api/channel '{"freq_hz": 119700000, "mute": true}'
sleep 2
reading=$(telemetry)
echo "telemetry: $reading"
echo "$reading" | grep -q '"tuner_gain_db": 40\.' || { echo "FAIL: gain not applied"; exit 1; }
echo "$reading" | grep -q '"ppm": 5,' || { echo "FAIL: correction not applied"; exit 1; }
wait "$reader" || { echo "FAIL: audio stream"; exit 1; }
read -r bytes longest <"$gap"
echo "audio from $mount: $bytes bytes over 12 s, longest gap ${longest} ms"
[ "$bytes" -gt 2000 ] || { echo "FAIL: no audio"; exit 1; }
# Icecast delivers this stream in chunks about 1.4 s apart, so this catches a missed chunk
# and cannot see anything shorter.
[ "$longest" -lt 2500 ] || { echo "FAIL: audio gap"; exit 1; }
# A short gain sweep. Noise input gives no meaningful curve; this checks that the engine's
# gain steps and telemetry are what the sweep expects.
# Measuring against a channel also checks that the engine holds its tuner window.
change /api/receiver '{"rtl_agc": true}'
telemetry | grep -q '"rtl_agc": true' || { echo "FAIL: RTL AGC not switched"; exit 1; }
sleep 3 # reading telemetry took the engine's one connection; the app needs it back
change /api/receiver '{"rtl_agc": false}'
change /api/autogain '{"settings": {"sweep_min_db": 25.4, "sweep_max_db": 33.8, "settle_s": 0.5, "measure_s": 1, "reference_hz": 124375000}}'
change /api/sweep '{}'
for _ in $(seq 30); do
    receiver=$(curl -fsS "$base/api/receiver")
    echo "$receiver" | grep -q '"chosen_db"' && break
    sleep 1
done
echo "$receiver" | grep -q '"chosen_db"' || { echo "$receiver"; echo "FAIL: sweep"; exit 1; }
echo "sweep: $(echo "$receiver" | sed -n 's/.*"points":\(\[[^]]*\]\).*/\1/p')"

starts=$(compose logs noise 2>&1 | grep -c "starting$" || true)
[ "$starts" = 1 ] || { echo "FAIL: engine restarted ($starts starts)"; exit 1; }
# Low delay audio and the spectrum. A squelch of 0 holds one channel open, as noise would
# otherwise send nothing.
change /api/channel '{"freq_hz": 119700000, "mute": false, "squelch_snr_db": 0}'
compose exec -T noise /venv/bin/python -c '
import asyncio, json
from websockets.asyncio.client import connect

async def main():
    url = "ws://127.0.0.1:8080/ws/"
    async with connect(url + "audio/airband-119700000.mp3") as ws:
        rate = json.loads(await ws.recv())["rate"]
        await asyncio.wait_for(ws.recv(), 15)  # until the tuner reaches its window
        loop = asyncio.get_running_loop()
        start, total = loop.time(), 0
        while loop.time() - start < 3:
            total += len(await asyncio.wait_for(ws.recv(), 2)) // 2
        print(f"low delay audio: {total / (loop.time() - start):.0f} samples/s of {rate}")
        assert total > rate * 2
    async with connect(url + "spectrum") as ws:
        frame = json.loads(await asyncio.wait_for(ws.recv(), 5))
        print("spectrum:", len(frame["bins"]), "bins around", frame["centre_hz"])
        assert len(frame["bins"]) == 256

asyncio.run(main())
' || { echo "FAIL: low delay audio or spectrum"; exit 1; }
change /api/receiver '{"carrier_normalise": true}'

# A new channel restarts the real engine and must be judged to have worked.
with_extra=$(curl -fsS "$base/api/preset" |
    python3 -I -c 'import json, sys
print(json.dumps({"channels": json.load(sys.stdin) + [{"freq_hz": 118500000, "label": "Extra"}]}))')
change /api/channels "$with_extra" >/dev/null
for _ in $(seq 90); do
    applied=$(curl -fsS "$base/api/apply")
    echo "$applied" | grep -q '"state":"applying"' || break
    sleep 1
done
echo "apply: $applied"
echo "$applied" | grep -q '"state":"applied"' || { echo "FAIL: channel change"; exit 1; }
echo PASS
