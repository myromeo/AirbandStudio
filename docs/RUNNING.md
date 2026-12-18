# Running AirbandStudio

Everything runs in one image: the web app, a patched RTLSDR-Airband receiver and
Icecast. GitHub Actions builds it on every push to `main`, so the host only downloads
it.

## Deploy

With Docker Compose, use the `docker-compose.yml` in this repository (or the copy in
the README) and run `docker compose up -d`.

With Portainer, add a stack from this Git repository, branch `main`, compose path
`docker-compose.yml`. No environment variables are needed.

| Variable | Default | Meaning |
|---|---|---|
| `AIRBAND_PORT` | `8080` | Port for the web app |
| `AIRBAND_SERIAL` | `00000001` | Serial of the RTL-SDR dongle to use |

- Stop anything else that uses the dongle first. If the host has loaded the DVB
  driver for it, blacklist `dvb_usb_rtl28xxu`.
- Settings, earlier versions of them and the event log are kept in the `data` volume.
- To update: pull the image again and recreate the container (in Portainer:
  **Pull and redeploy**).

## Security

There is no sign-in. Anyone who can reach the port can listen and change settings, so
keep it on your local network. To use it from outside, put it behind a proxy with its
own authentication; the proxy must pass WebSocket upgrades for `/ws/` and must not
buffer `/audio/`.

## First steps

1. **Channels:** under **Add from an airport**, search by code, name or city (for
   example `LHR` or `Heathrow`), tick the frequencies you want, then **Add** them or
   **Replace all channels**. Nothing changes until **Save changes**. The data comes
   from OurAirports and is community-maintained, so check what you add. **Refresh**
   downloads the latest copy into the `data` volume. You can also add channels by
   hand or import a CSV.

   Channels close enough together are received at once; the rest are grouped into
   tuner windows and scanned, so a large airport's full set can slow the scan. The
   screen shows the windows, and whether a change applies live or restarts the
   receiver.
2. **Frequency correction** (Receiver screen): choose **Automatic**. It measures every
   clear transmission, so it needs some traffic. For a quicker, steadier result,
   choose one station under **Measure on**, ideally one that never stops, such as an
   ATIS. You can also enter your dongle's error by hand.
3. **Gain** (Receiver screen): run a sweep when the band is quiet, then choose
   **Automatic**. To measure against a station that never stops, type its frequency
   under **Add a reference** on the sweep card and choose it under **Measure against**.
   The audio level changes while the sweep runs. Afterwards, an overload guard lowers
   the gain if a strong signal starts to clip.

## Everyday use

- **Live:** the NOW panel shows who is talking, with a 60-second signal and noise
  trace. Tap a channel for its squelch and mute. Recent calls are listed below.
- **Signal:** a waterfall across every channel, and a 10-minute signal-to-noise chart.
- **Receiver:** gain, AGC switches, frequency correction, the audio filter (Full,
  Narrow or Tight), sample rate and FFT size. Most changes apply at once; sample rate
  and FFT size restart the receiver.
- **Channels:** edit, reorder, import and export as CSV, and restore earlier versions.
  If the receiver does not come back after a restart, the previous settings are put
  back automatically.
- **Player:** "Follow activity" plays whichever channel is active; you can also pick
  one channel. **Low delay** cuts the delay to a fraction of a second; the normal
  stream keeps playing with a phone's screen locked.

## Development

The receiver can be replaced by a simulator, so most work needs no radio.

```sh
docker compose -f deploy/compose.yaml up --build   # simulator stack on :8080
(cd control && uv run pytest)
(cd engine-sim && uv run pytest)
(cd ui && npm ci && npm run check && npm run build)
docker build --target contract .   # protocol tests against the patched receiver
./deploy/smoke-radio.sh            # whole image, with noise in place of a dongle
./ui/e2e/run.sh                    # browser tests and screenshots
```

The receiver changes are patches to RTLSDR-Airband v7.0.1 in `engine/patches`.
