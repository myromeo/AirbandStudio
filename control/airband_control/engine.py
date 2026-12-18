"""The engine's control socket (engine/patches): telemetry in, commands out."""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import time
from collections import deque
from pathlib import Path
from typing import Any

log = logging.getLogger("airband.engine")
MAX_LINE = 64 * 1024
KEEP_CALLS = 50
STALE_SECONDS = 5.0
REPLY_SECONDS = 5.0

Message = dict[str, Any]


class EngineError(Exception):
    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code


class Hub:
    """Fans messages out to WebSocket clients. Slow clients lose the oldest messages."""

    def __init__(self) -> None:
        self.queues: set[asyncio.Queue[Any]] = set()
        self.latest: Message | None = None
        self.latest_at = 0.0
        # The calls that have ended, so that a screen opened later can show them.
        self.calls: deque[Message] = deque(maxlen=KEEP_CALLS)

    def publish(self, message: Message | str) -> None:
        """A message, or for the spectrum the line as the engine sent it, ready to pass on."""
        if isinstance(message, dict) and message.get("type") == "telemetry":
            self.latest, self.latest_at = message, time.monotonic()
        elif isinstance(message, dict) and message.get("type") == "tx":
            if message.get("event") == "close":
                self.calls.append(message)
        for queue in self.queues:
            if queue.full():
                queue.get_nowait()
            queue.put_nowait(message)

    def subscribe(self) -> asyncio.Queue[Any]:
        queue: asyncio.Queue[Any] = asyncio.Queue(maxsize=50)
        if self.latest:
            queue.put_nowait(self.latest)
        self.queues.add(queue)
        return queue

    def unsubscribe(self, queue: asyncio.Queue[Any]) -> None:
        self.queues.discard(queue)

    def healthy(self) -> bool:
        return self.latest is not None and time.monotonic() - self.latest_at < STALE_SECONDS


class EngineLink:
    """Keeps a connection to the engine and matches replies to requests."""

    def __init__(self, path: Path, hub: Hub) -> None:
        self.path, self.hub = path, hub
        self.writer: asyncio.StreamWriter | None = None
        self.pending: dict[int, asyncio.Future[Message]] = {}
        self.next_id = 0
        # Counts connections, so that a restarted engine can be told from the old one.
        self.generation = 0
        # Spectrum frames are asked for only while someone is watching.
        self.spectrum = Hub()
        self.spectrum_task: asyncio.Task[None] | None = None

    async def request(self, cmd: str, **args: Any) -> Message:
        if self.writer is None:
            raise EngineError("offline", "The receiver is not connected")
        self.next_id += 1
        ident = self.next_id
        future: asyncio.Future[Message] = asyncio.get_running_loop().create_future()
        self.pending[ident] = future
        try:
            self.writer.write(json.dumps({"id": ident, "cmd": cmd, **args}).encode() + b"\n")
            reply = await asyncio.wait_for(future, REPLY_SECONDS)
        except TimeoutError:
            raise EngineError("offline", "The receiver did not answer") from None
        finally:
            self.pending.pop(ident, None)
        if not reply.get("ok"):
            error = reply.get("error", {})
            raise EngineError(error.get("code", "device_error"), error.get("message", "refused"))
        result: Message = reply.get("result", {})
        return result

    def receive(self, line: bytes) -> None:
        try:
            message = json.loads(line)
        except ValueError:
            log.warning("ignoring a malformed line from the engine")
            return
        if message.get("type") in ("telemetry", "tx"):
            self.hub.publish(message)
        elif message.get("type") == "spectrum":
            # Viewers get the line itself: no need to encode it again for each of them.
            self.spectrum.publish(line.decode().rstrip())
        elif message.get("type") == "reply":
            future = self.pending.get(message.get("id"))
            if future and not future.done():
                future.set_result(message)

    async def want_spectrum(self) -> None:
        """Tells the engine whether anyone is watching. A missed command is sent again
        when the engine reconnects."""
        try:
            await self.request("set_spectrum", enabled=bool(self.spectrum.queues))
        except EngineError as error:
            log.debug("spectrum: %s", error)

    async def run(self) -> None:
        while True:
            try:
                reader, writer = await asyncio.open_unix_connection(str(self.path), limit=MAX_LINE)
            except OSError:
                await asyncio.sleep(1)
                continue
            self.writer = writer
            self.generation += 1
            if self.spectrum.queues:
                # Not awaited: the reply is read by the loop below.
                self.spectrum_task = asyncio.create_task(self.want_spectrum())
            try:
                while line := await reader.readline():
                    self.receive(line)
            except (OSError, ValueError) as error:
                log.warning("engine socket: %s", error)
            finally:
                self.writer = None
                for future in self.pending.values():
                    with contextlib.suppress(asyncio.InvalidStateError):
                        future.set_exception(EngineError("offline", "Connection lost"))
                writer.close()
            await asyncio.sleep(1)
