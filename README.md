# AirbandStudio

A self-hosted VHF airband (aircraft AM voice) listening station for a Raspberry Pi
and an RTL-SDR dongle. One Docker image holds a web app, a patched
[RTLSDR-Airband](https://github.com/rtl-airband/RTLSDR-Airband) receiver and
Icecast. Open it in a browser on your phone or computer and listen.

<p>
  <img src="docs/screenshots/live-desktop.png" alt="The Live screen on a desktop browser" width="72%">
  <img src="docs/screenshots/live-mobile.png" alt="The Live screen on a phone" width="24%">
</p>

## What it does

- **Live:** shows which channel is talking now, with a rolling 60-second signal and
  noise trace, the carrier offset, one line per channel and a list of recent calls.
- **Many channels at once:** channels that fit inside the dongle's bandwidth are
  received together. Channels further apart are grouped into tuner windows and
  scanned in turn.
- **Listening:** a "follow activity" stream or one channel. There is an optional
  low-delay mode, and lock-screen controls on phones.
- **Automatic frequency correction:** measures the dongle's crystal error from real
  transmissions (or one reference station) and corrects it while running.
- **Automatic gain:** a gain sweep picks the best setting. An overload guard then
  lowers the gain if a strong signal starts to clip.
- **Signal:** a waterfall across every channel and a 10-minute signal-to-noise chart.
- **Airport search:** find an airport by code, name or city and add its tower,
  ground, approach and other frequencies in one go. The list covers about 11,000
  airports worldwide, from [OurAirports](https://ourairports.com/data/) (public
  domain). It is bundled in the image, so search works offline, and **Refresh**
  downloads the latest copy. Constant broadcasts such as ATIS are added muted.
- **Channel editor:** colours, squelch, per-channel audio filter, and CSV import and
  export. It says whether a change applies live or needs a receiver restart. A
  restart that fails is rolled back.

<p>
  <img src="docs/screenshots/signal-desktop.png" alt="Waterfall and signal chart" width="49%">
  <img src="docs/screenshots/receiver-desktop.png" alt="Receiver settings" width="49%">
</p>

## You need

- A Raspberry Pi 4 or 5 with a 64-bit OS, or another arm64 Linux machine, with Docker.
  The published image is arm64 only; on other machines build it with `docker build .`.
- An RTL-SDR dongle and an antenna for 118–137 MHz.

## Get started

Save this as `docker-compose.yml` and run `docker compose up -d`. It also works as a
Portainer stack.

```yaml
services:
  airband:
    image: ghcr.io/myromeo/airbandstudio:latest
    pull_policy: always
    restart: unless-stopped
    environment:
      AIRBAND_SERIAL: ${AIRBAND_SERIAL:-00000001} # serial of the dongle to use
    ports:
      - "${AIRBAND_PORT:-8080}:8080"
    volumes:
      - data:/data
    devices:
      - /dev/bus/usb:/dev/bus/usb

volumes:
  data:
```

Then open `http://<your-pi>:8080`.

1. On **Channels**, search for your nearest airport and add its frequencies (or
   enter your own), replacing the example channels.
2. On **Receiver**, turn on **Automatic** frequency correction. Better still, pick a
   station that transmits all the time (such as an ATIS) to measure against.
3. Run a gain sweep at a quiet time, then choose **Automatic** gain.

Notes:

- Many dongles report the serial `00000001`. If yours differs, or you have more
  than one dongle, set `AIRBAND_SERIAL` (`rtl_test` lists serials).
- Stop anything else that uses the dongle. If the host has loaded the DVB driver,
  blacklist `dvb_usb_rtl28xxu`.
- To update, pull the image again (in Portainer: **Pull and redeploy**). Settings are
  kept in the `data` volume.

## Security

There is no sign-in: anyone who can reach the port can listen and change settings.
Keep it on your local network. Requests and live feeds started by other websites are
refused. To reach it from outside, put it behind a proxy with its own
authentication. The proxy must pass WebSocket upgrades for `/ws/` and must not
buffer `/audio/`.

Nothing is recorded. Audio exists only as live streams.

Whether you may listen to airband radio depends on where you live. Check your local
rules.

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

Using and running it in more detail: [docs/RUNNING.md](docs/RUNNING.md).

## Licence

GPL version 3, as RTLSDR-Airband is. See [LICENSE](LICENSE). The receiver patches are
in [engine/patches](engine/patches).

## Acknowledgements

- [sdr-enthusiasts/docker-rtlsdrairband](https://github.com/sdr-enthusiasts/docker-rtlsdrairband),
  the original project this one began as a fork of.
- [RTLSDR-Airband](https://github.com/rtl-airband/RTLSDR-Airband), the receiver at its
  heart.
- [OurAirports](https://ourairports.com/), for the public-domain airport and
  frequency data.
