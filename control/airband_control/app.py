"""HTTP and WebSocket API, audio proxy and static UI."""

import asyncio
import contextlib
import logging
import os
import time
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from dataclasses import asdict
from pathlib import Path
from typing import Annotated, Any, Literal
from urllib.parse import urlsplit

import httpx
from fastapi import FastAPI, HTTPException, Query, Request, Response, WebSocket
from fastapi.responses import JSONResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field, ValidationError

from . import generator
from .airports import Airports
from .apply import Applier, restart_needed
from .audio import RATE, AudioTaps
from .autogain import SweepError
from .config import (
    BANDWIDTH_HZ,
    R820T_GAINS_DB,
    AutoGain,
    Channel,
    Config,
    Device,
    default_config,
    snap_gain,
)
from .controller import Controller
from .engine import EngineError, EngineLink, Hub
from .events import Events
from .limits import LimitBody
from .planner import plan
from .store import Store


class ReceiverChange(BaseModel):
    dev: int = Field(default=0, ge=0, le=3)
    gain_mode: Literal["manual", "auto"] | None = None
    tuner_agc: bool | None = None
    rtl_agc: bool | None = None
    gain_db: float | None = Field(default=None, ge=0, le=50)
    correction_ppm: int | None = Field(default=None, ge=-200, le=200)
    auto_correction: bool | None = None
    carrier_normalise: bool | None = None
    # The filter before the AM detector, for every channel at once.
    bandwidth: Literal["full", "narrow", "tight"] | None = None


class ChannelChange(BaseModel):
    dev: int = Field(default=0, ge=0, le=3)
    freq_hz: int
    mute: bool | None = None
    # Sending null restores the engine default, leaving it out changes nothing.
    squelch_snr_db: float | None = Field(default=None, ge=0, le=60)
    bandwidth: Literal["full", "narrow", "tight"] | None = None


class PpmReference(BaseModel):
    dev: int = Field(default=0, ge=0, le=3)
    freq_hz: int | None = Field(default=None, ge=24_000_000, le=1_766_000_000)


class RestartChange(BaseModel):
    dev: int = Field(default=0, ge=0, le=3)
    sample_rate: Literal[1_024_000, 1_536_000, 2_048_000, 2_400_000, 2_560_000]
    fft_size: Literal[256, 512, 1024, 2048, 4096, 8192]


class AutoGainChange(BaseModel):
    dev: int = Field(default=0, ge=0, le=3)
    settings: AutoGain


class SweepRequest(BaseModel):
    dev: int = Field(default=0, ge=0, le=3)


class ChannelList(BaseModel):
    dev: int = Field(default=0, ge=0, le=3)
    channels: list[Channel] = Field(min_length=1, max_length=64)
    window_dwell_s: float = Field(default=1.0, ge=0.5, le=30)


class Restore(BaseModel):
    version: str = Field(pattern=r"^[0-9]{1,24}$")


def same_origin(headers: Any) -> bool:
    origin = headers.get("origin")
    return origin is None or urlsplit(origin).netloc == headers.get("host")


def create_app(
    data_dir: Path,
    run_dir: Path,
    ui_dir: Path | None = None,
    icecast_url: str = "",
    serial: str = "",
    apply_timeout: float = 30.0,
    airports_db: Path | None = None,
) -> FastAPI:
    store = Store(data_dir, run_dir)
    airports = Airports(data_dir, airports_db)
    hub = Hub()
    taps = AudioTaps()
    engine = EngineLink(run_dir / "engine.sock", hub)
    events = Events(data_dir / "events.db")
    controller = Controller(store, engine, events)
    applier = Applier(store, engine, hub, events, controller, apply_timeout)

    @asynccontextmanager
    async def lifespan(_: FastAPI) -> AsyncIterator[None]:
        config = store.load()
        # The deployment says which dongle to use, so that it can be set without a shell.
        if serial and config.devices[0].serial != serial:
            config.devices[0].serial = serial
            store.save(Config.model_validate(config.model_dump()))
        store.render(config)
        queue = hub.subscribe()
        tasks = [asyncio.create_task(engine.run()), asyncio.create_task(controller.run(queue))]
        try:
            yield
        finally:
            await applier.close()
            for task in tasks:
                task.cancel()
                with contextlib.suppress(asyncio.CancelledError):
                    await task
            events.close()

    app = FastAPI(title="AirbandStudio", lifespan=lifespan, docs_url=None, redoc_url=None,
                  openapi_url=None)  # fmt: skip
    app.state.hub, app.state.store = hub, store
    app.state.engine, app.state.controller = engine, controller
    app.state.applier = applier
    app.state.airports = airports
    app.add_middleware(LimitBody)

    @app.middleware("http")
    async def guard(request: Request, call_next: Any) -> Response:
        if request.method not in ("GET", "HEAD") and not same_origin(request.headers):
            return JSONResponse({"detail": "Cross-origin request refused"}, 403)
        response: Response = await call_next(request)
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["X-Frame-Options"] = "DENY"
        response.headers["Referrer-Policy"] = "no-referrer"
        if request.url.path.startswith("/api/"):
            response.headers["Cache-Control"] = "no-store"
        return response

    @app.get("/api/health")
    async def health() -> dict[str, Any]:
        return {"ok": True, "engine": hub.healthy()}

    @app.get("/api/state")
    async def state() -> dict[str, Any]:
        config = store.load()
        return {
            "config": config.model_dump(),
            "plans": [asdict(plan(d)) for d in config.devices],
            "mounts": [asdict(m) for m in generator.mounts(config)],
            "gains_db": R820T_GAINS_DB,
        }

    @app.put("/api/config", status_code=204)
    async def put_config(body: Config) -> None:
        async with controller.lock:
            await apply_config(body, "Config saved")
        logging.getLogger("airband.audit").info("config saved")

    def not_busy() -> None:
        if applier.busy():
            raise HTTPException(409, "A change is still being checked. Wait a moment.")

    async def apply_config(config: Config, reason: str) -> bool:
        """The caller holds the controller lock."""
        not_busy()
        current_config = store.load()
        for dev in range(len(current_config.devices)):
            not_sweeping(dev)
        if len(config.devices) != len(current_config.devices):
            raise HTTPException(422, "The number of devices cannot be changed here")
        try:
            return await applier.apply(config, reason)
        except ValueError as error:
            raise HTTPException(422, str(error)) from None

    def with_channels(body: ChannelList) -> Config:
        config = store.load()
        device = pick(config, body.dev).model_dump()
        device["channels"] = [c.model_dump() for c in body.channels]
        device["window_dwell_s"] = body.window_dwell_s
        data = config.model_dump()
        data["devices"][body.dev] = device
        try:
            return Config.model_validate(data)
        except ValidationError as error:
            raise HTTPException(422, error.errors()[0]["msg"]) from None

    @app.post("/api/channels/preview")
    async def preview_channels(body: ChannelList) -> dict[str, Any]:
        config = with_channels(body)
        return {
            "plan": asdict(plan(config.devices[body.dev])),
            "restart": restart_needed(store.load(), config, store),
        }

    @app.post("/api/channels")
    async def save_channels(body: ChannelList) -> dict[str, bool]:
        async with controller.lock:
            restart = await apply_config(with_channels(body), "Channels changed")
        logging.getLogger("airband.audit").info("channels saved count=%d", len(body.channels))
        return {"restart": restart}

    @app.get("/api/apply")
    async def apply_status() -> dict[str, Any]:
        return applier.status

    @app.get("/api/preset")
    async def preset() -> list[dict[str, Any]]:
        return [c.model_dump() for c in default_config().devices[0].channels]

    @app.get("/api/airports")
    async def airport_status() -> dict[str, Any]:
        return await asyncio.to_thread(airports.status)

    @app.get("/api/airports/search")
    async def airport_search(q: Annotated[str, Query(max_length=60)]) -> list[dict[str, Any]]:
        return await asyncio.to_thread(airports.search, q)

    @app.get("/api/airports/{ident}")
    async def airport_frequencies(ident: str) -> list[dict[str, Any]]:
        found = await asyncio.to_thread(airports.frequencies, ident)
        if found is None:
            raise HTTPException(404, "No such airport")
        return found

    @app.post("/api/airports/refresh")
    async def airport_refresh() -> dict[str, Any]:
        try:
            status = await airports.refresh()
        except (OSError, ValueError, KeyError) as error:
            # urllib's errors are OSErrors; a changed file layout shows as a missing column.
            raise HTTPException(502, f"Could not update the airport list: {error}") from error
        logging.getLogger("airband.audit").info("airports refreshed %s", status)
        return status

    @app.get("/api/versions")
    async def versions() -> list[dict[str, Any]]:
        def settings(device: Device) -> tuple[Any, ...]:
            return (device.channels, device.window_dwell_s, device.sample_rate, device.fft_size)

        # Only versions that differ in something this screen shows, newest first.
        out: list[dict[str, Any]] = []
        shown = settings(store.load().devices[0])
        for name in store.history():
            device = store.version(name).devices[0]
            if settings(device) == shown:
                continue
            shown = settings(device)
            out.append(
                {
                    "version": name,
                    "ts": int(name) / 1e9,
                    "channels": len(device.channels),
                    "labels": [c.label for c in device.channels],
                }
            )
            if len(out) == 20:
                break
        return out

    @app.post("/api/versions/restore")
    async def restore(body: Restore) -> dict[str, bool]:
        async with controller.lock:
            try:
                old = store.version(body.version)
            except KeyError:
                raise HTTPException(404, "No such version") from None
            restart = await apply_config(old, "Earlier settings restored")
        logging.getLogger("airband.audit").info("config restored")
        return {"restart": restart}

    @app.exception_handler(EngineError)
    async def engine_error(_: Request, error: EngineError) -> JSONResponse:
        return JSONResponse({"detail": str(error)}, 503 if error.code == "offline" else 422)

    def pick(config: Config, dev: int) -> Device:
        if dev >= len(config.devices):
            raise HTTPException(404, "No such device")
        return config.devices[dev]

    def not_sweeping(dev: int) -> None:
        if controller.sweeping(dev):
            raise HTTPException(409, "A gain sweep is running. Stop it first.")

    def tuner_gain(dev: int, fallback: float) -> float:
        readings = (hub.latest or {}).get("devices", []) if hub.healthy() else []
        found = next((r.get("tuner_gain_db") for r in readings if r["dev"] == dev), None)
        return fallback if found is None else snap_gain(found)

    @app.get("/api/receiver")
    async def receiver_state(dev: int = 0) -> dict[str, Any]:
        config = store.load()
        device = pick(config, dev)
        sweep = controller.sweeps.get(dev)
        return {
            "ppm": controller.ppm.state(
                dev, device.correction_ppm, device.auto_correction, device.ppm_reference_hz
            ),
            "sweep": sweep.state() if sweep else None,
            "result": controller.result(dev),
            "error": controller.errors.get(dev),
            "events": events.recent(),
        }

    @app.get("/api/calls")
    async def calls() -> list[dict[str, Any]]:
        """The last calls that ended, newest first."""
        fields = ("ts", "dev", "freq", "duration_s", "peak_snr_db")
        return [{key: call.get(key) for key in fields} for call in reversed(hub.calls)]

    @app.get("/api/ppm")
    async def ppm_history(dev: int = 0, hours: Annotated[int, Query(ge=1, le=720)] = 24) -> Any:
        pick(store.load(), dev)
        return events.ppm_history(dev, time.time() - hours * 3600)

    @app.post("/api/ppm/reference")
    async def ppm_reference(body: PpmReference) -> dict[str, bool]:
        """Measure on one frequency, or on every transmission (null). A frequency that is not
        a channel yet is added as a muted one, which restarts the receiver."""
        async with controller.lock:
            not_busy()
            config = store.load()
            device = pick(config, body.dev)
            restart = False
            if body.freq_hz is not None and all(c.freq_hz != body.freq_hz for c in device.channels):
                device.channels.append(
                    Channel(
                        freq_hz=body.freq_hz,
                        label="Frequency reference",
                        colour="#8e8e93",
                        group="Reference",
                        mute=True,
                        notes="Muted. The frequency correction is measured here.",
                    )
                )
                device.ppm_reference_hz = body.freq_hz
                restart = await apply_config(
                    Config.model_validate(config.model_dump()), "Frequency reference added"
                )
            else:
                device.ppm_reference_hz = body.freq_hz
                store.save(config)
        logging.getLogger("airband.audit").info("ppm reference freq=%s", body.freq_hz)
        return {"restart": restart}

    @app.get("/api/plan")
    async def preview(sample_rate: int, dev: int = 0) -> dict[str, Any]:
        config = store.load()
        device = pick(config, dev).model_copy(update={"sample_rate": sample_rate})
        if not 960_000 <= sample_rate <= 2_560_000:
            raise HTTPException(422, "Sample rate out of range")
        return asdict(plan(device))

    @app.post("/api/receiver", status_code=204)
    async def receiver(body: ReceiverChange) -> None:
        async with controller.lock:
            config = store.load()
            device = pick(config, body.dev)
            not_sweeping(body.dev)
            not_busy()
            tuner = device.tuner_agc if body.tuner_agc is None else body.tuner_agc
            rtl = device.rtl_agc if body.rtl_agc is None else body.rtl_agc
            mode = body.gain_mode or ("manual" if body.gain_db is not None else None)
            if mode is not None and body.tuner_agc is None:
                tuner = False  # choosing a gain takes the tuner out of AGC
            if mode == "auto":
                result = controller.result(body.dev)
                if result is None:
                    raise HTTPException(409, "Run a gain sweep first")
                tuner = False
                await controller.apply(
                    body.dev, result["chosen_db"], "Automatic gain on", rtl_agc=rtl
                )
                device.gain_mode, device.gain_db = "auto", result["chosen_db"]
            elif mode == "manual" or (tuner, rtl) != (device.tuner_agc, device.rtl_agc):
                if body.gain_db is not None:
                    wanted = snap_gain(body.gain_db)
                elif device.tuner_agc:
                    wanted = device.gain_db  # telemetry has no gain while the tuner is in AGC
                else:
                    wanted = tuner_gain(body.dev, device.gain_db)
                await controller.apply(
                    body.dev,
                    wanted,
                    "AGC switched" if mode is None else "Set by hand",
                    mode="tuner_agc" if tuner else "manual",
                    rtl_agc=rtl,
                )
                if mode == "manual" or tuner:
                    device.gain_mode = "manual"
                device.gain_db = wanted
            device.tuner_agc, device.rtl_agc = tuner, rtl
            if body.correction_ppm is not None:
                await engine.request("set_correction", dev=body.dev, ppm=body.correction_ppm)
                device.correction_ppm = body.correction_ppm
                device.auto_correction = False  # a hand-set value is not to be overruled
            if body.auto_correction is not None:
                device.auto_correction = body.auto_correction
                controller.ppm.rearm(body.dev)
            if body.carrier_normalise is not None:
                await engine.request(
                    "set_audio", dev=body.dev, carrier_normalise=body.carrier_normalise
                )
                device.carrier_normalise = body.carrier_normalise
            wanted_filter = body.bandwidth
            try:
                for channel in device.channels if wanted_filter else []:
                    if wanted_filter and channel.bandwidth != wanted_filter:
                        await engine.request(
                            "set_channel",
                            dev=body.dev,
                            freq=channel.freq_hz,
                            bandwidth_hz=BANDWIDTH_HZ[wanted_filter],
                        )
                        channel.bandwidth = wanted_filter
            finally:
                # Keep what the receiver took, even if a later channel was refused.
                store.save(config)
        audit = logging.getLogger("airband.audit")
        audit.info("receiver changed %s", body.model_dump(exclude_none=True))

    @app.post("/api/receiver/restart", status_code=204)
    async def restart(body: RestartChange) -> None:
        async with controller.lock:
            config = store.load()
            config = config.model_copy(deep=True)
            pick(config, body.dev).sample_rate = body.sample_rate
            for every in config.devices:  # the engine has one FFT size
                every.fft_size = body.fft_size
            await apply_config(config, "Sample rate or FFT size changed")
        logging.getLogger("airband.audit").info("receiver restart %s", body.model_dump())

    @app.post("/api/autogain", status_code=204)
    async def autogain(body: AutoGainChange) -> None:
        async with controller.lock:
            config = store.load()
            pick(config, body.dev).auto = body.settings
            not_sweeping(body.dev)
            store.save(config)
        logging.getLogger("airband.audit").info("auto gain settings")

    @app.post("/api/sweep", status_code=204)
    async def sweep(body: SweepRequest) -> None:
        async with controller.lock:
            config = store.load()
            device = pick(config, body.dev)
            not_sweeping(body.dev)
            not_busy()
            if not hub.healthy():
                raise HTTPException(503, "The receiver is not connected")
            # In manual mode the stored gain is the truth; telemetry can be a moment behind.
            previous = device.gain_db
            if device.gain_mode == "auto":
                previous = tuner_gain(body.dev, device.gain_db)
            try:
                await controller.start_sweep(body.dev, device, previous)
            except SweepError as error:
                raise HTTPException(422, str(error)) from None
        logging.getLogger("airband.audit").info("sweep started")

    @app.post("/api/sweep/stop", status_code=204)
    async def stop_sweep(body: SweepRequest) -> None:
        async with controller.lock:
            await controller.stop_sweep(body.dev, "Sweep stopped")

    @app.post("/api/channel", status_code=204)
    async def channel(body: ChannelChange) -> None:
        async with controller.lock:
            not_busy()
            config = store.load()
            found = next(
                (
                    c
                    for dev, d in enumerate(config.devices)
                    for c in d.channels
                    if (dev, c.freq_hz) == (body.dev, body.freq_hz)
                ),
                None,
            )
            if found is None:
                raise HTTPException(404, "No such channel")
            args: dict[str, Any] = {}
            if body.mute is not None:
                args["mute"] = found.mute = body.mute
            if "squelch_snr_db" in body.model_fields_set:
                args["squelch_snr_threshold_db"] = found.squelch_snr_db = body.squelch_snr_db
            if body.bandwidth is not None:
                found.bandwidth = body.bandwidth
                args["bandwidth_hz"] = BANDWIDTH_HZ[body.bandwidth]
            await engine.request("set_channel", dev=body.dev, freq=body.freq_hz, **args)
            store.save(config)
        logging.getLogger("airband.audit").info(
            "channel changed %s", body.model_dump(exclude_unset=True)
        )

    @app.get("/audio/{mount}")
    async def audio(mount: str) -> StreamingResponse:
        if mount not in {m.name for m in generator.mounts(store.load())} or not icecast_url:
            raise HTTPException(404, "No such stream")
        upstream = httpx.AsyncClient(timeout=httpx.Timeout(10, read=30))
        try:
            reply = await upstream.send(
                upstream.build_request("GET", f"{icecast_url}/{mount}"), stream=True
            )
        except httpx.HTTPError:
            await upstream.aclose()
            raise HTTPException(502, "Stream server unavailable") from None
        if reply.status_code != 200:
            await reply.aclose()
            await upstream.aclose()
            raise HTTPException(503, "Stream not live yet")

        async def body() -> AsyncIterator[bytes]:
            try:
                async for chunk in reply.aiter_raw():
                    yield chunk
            finally:
                await reply.aclose()
                await upstream.aclose()

        return StreamingResponse(body(), media_type="audio/mpeg",
                                 headers={"Cache-Control": "no-store"})  # fmt: skip

    async def stream(socket: WebSocket, send_next: Callable[[], Awaitable[None]]) -> None:
        """Sends until the client leaves."""

        async def send() -> None:
            while True:
                await send_next()

        sender = asyncio.create_task(send())
        try:
            while (await socket.receive())["type"] != "websocket.disconnect":
                pass
        finally:
            sender.cancel()

    async def json_feed(socket: WebSocket, queue: asyncio.Queue[Any]) -> None:
        async def send_next() -> None:
            item = await queue.get()
            await (socket.send_text(item) if isinstance(item, str) else socket.send_json(item))

        await stream(socket, send_next)

    @app.websocket("/ws/live")
    async def live(socket: WebSocket) -> None:
        if not same_origin(socket.headers):
            await socket.close(code=4403)
            return
        await socket.accept()
        queue = hub.subscribe()
        try:
            await json_feed(socket, queue)
        finally:
            hub.unsubscribe(queue)

    @app.websocket("/ws/spectrum")
    async def spectrum(socket: WebSocket) -> None:
        if not same_origin(socket.headers):
            await socket.close(code=4403)
            return
        await socket.accept()
        queue = engine.spectrum.subscribe()
        try:
            await engine.want_spectrum()
            await json_feed(socket, queue)
        finally:
            engine.spectrum.unsubscribe(queue)
            await engine.want_spectrum()

    @app.websocket("/ws/audio/{mount}")
    async def low_delay(socket: WebSocket, mount: str) -> None:
        port = generator.pcm_ports(store.load()).get(mount)
        if not same_origin(socket.headers) or port is None:
            await socket.close(code=4404 if port is None else 4403)
            return
        await socket.accept()
        queue = await taps.subscribe(port)

        async def send_next() -> None:
            await socket.send_bytes(await queue.get())

        try:
            await socket.send_json({"rate": RATE})
            await stream(socket, send_next)
        finally:
            await taps.unsubscribe(port, queue)

    if ui_dir and ui_dir.is_dir():
        app.mount("/", StaticFiles(directory=ui_dir, html=True), name="ui")
    return app


def main() -> None:
    import uvicorn

    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s %(message)s")
    ui = os.environ.get("AIRBAND_UI")
    app = create_app(
        Path(os.environ.get("AIRBAND_DATA", "/data")),
        Path(os.environ.get("AIRBAND_RUN", "/run/airband")),
        Path(ui) if ui else None,
        os.environ.get("AIRBAND_ICECAST", "http://127.0.0.1:8000"),
        os.environ.get("AIRBAND_SERIAL", ""),
        airports_db=Path(os.environ.get("AIRBAND_AIRPORTS", "/app/airports.db")),
    )
    uvicorn.run(app, host="0.0.0.0", port=int(os.environ.get("AIRBAND_PORT", "8080")),
                timeout_graceful_shutdown=3)  # fmt: skip


if __name__ == "__main__":
    main()
