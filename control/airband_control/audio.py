"""Low delay audio: the engine sends each stream as raw samples over loopback UDP, and
they are passed on to whoever is listening. A port is only open while someone listens."""

from __future__ import annotations

import array
import asyncio
import sys

RATE = 8000  # the engine's AM audio rate
QUEUE_BLOCKS = 8  # about a second; a listener that falls further behind loses the oldest


def to_pcm16(data: bytes) -> bytes:
    """32-bit float samples, as the engine sends them, to 16-bit little endian."""
    floats = array.array("f")
    floats.frombytes(data[: len(data) - len(data) % 4])
    if sys.byteorder == "big":
        floats.byteswap()
    ints = array.array("h", (int(max(-1.0, min(1.0, s)) * 32767) for s in floats))
    if sys.byteorder == "big":
        ints.byteswap()
    return ints.tobytes()


class _Tap(asyncio.DatagramProtocol):
    def __init__(self) -> None:
        self.queues: set[asyncio.Queue[bytes]] = set()
        self.transport: asyncio.BaseTransport | None = None

    def connection_made(self, transport: asyncio.BaseTransport) -> None:
        self.transport = transport

    def datagram_received(self, data: bytes, addr: object) -> None:
        block = to_pcm16(data)
        for queue in self.queues:
            if queue.full():
                queue.get_nowait()
            queue.put_nowait(block)


class AudioTaps:
    def __init__(self) -> None:
        self.taps: dict[int, _Tap] = {}
        self.lock = asyncio.Lock()

    async def subscribe(self, port: int) -> asyncio.Queue[bytes]:
        async with self.lock:
            tap = self.taps.get(port)
            if tap is None:
                loop = asyncio.get_running_loop()
                _, tap = await loop.create_datagram_endpoint(_Tap, ("127.0.0.1", port))
                self.taps[port] = tap
            queue: asyncio.Queue[bytes] = asyncio.Queue(maxsize=QUEUE_BLOCKS)
            tap.queues.add(queue)
            return queue

    async def unsubscribe(self, port: int, queue: asyncio.Queue[bytes]) -> None:
        async with self.lock:
            tap = self.taps.get(port)
            if tap is None:
                return
            tap.queues.discard(queue)
            if not tap.queues and tap.transport:
                tap.transport.close()
                del self.taps[port]
