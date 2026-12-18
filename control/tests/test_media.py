import array
import socket
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from airband_control import generator
from airband_control.app import create_app
from airband_control.audio import to_pcm16
from airband_control.config import default_config
from airband_control.engine import EngineLink, Hub


def test_float_audio_becomes_clamped_16_bit() -> None:
    floats = array.array("f", [0.0, 0.5, 2.0, -2.0]).tobytes()
    assert array.array("h", to_pcm16(floats)).tolist() == [0, 16383, 32767, -32767]


def test_low_delay_audio_is_relayed_to_a_listener_on_this_site(tmp_path: Path) -> None:
    with TestClient(create_app(tmp_path / "data", tmp_path / "run")) as client:
        mount = "airband-follow.mp3"
        with (
            pytest.raises(WebSocketDisconnect),
            client.websocket_connect(
                f"/ws/audio/{mount}", headers={"origin": "https://evil.example"}
            ) as ws,
        ):
            ws.receive_json()
        port = generator.pcm_ports(default_config())[mount]
        with client.websocket_connect(f"/ws/audio/{mount}") as ws:
            assert ws.receive_json() == {"rate": 8000}
            sender = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            sender.sendto(array.array("f", [0.5] * 100).tobytes(), ("127.0.0.1", port))
            sender.close()
            assert len(ws.receive_bytes()) == 200


def test_spectrum_refuses_another_site(tmp_path: Path) -> None:
    evil = {"origin": "https://evil.example"}
    with TestClient(create_app(tmp_path / "data", tmp_path / "run")) as client:
        with (
            pytest.raises(WebSocketDisconnect),
            client.websocket_connect("/ws/spectrum", headers=evil) as ws,
        ):
            ws.receive_json()


def test_an_oversized_request_is_refused(tmp_path: Path) -> None:
    with TestClient(create_app(tmp_path / "data", tmp_path / "run")) as client:
        body = {"notes": "y" * 300_000}
        assert client.post("/api/channel", json=body).status_code == 413


def test_spectrum_lines_are_passed_on_as_sent() -> None:
    link = EngineLink(Path("/nonexistent"), Hub())
    queue = link.spectrum.subscribe()
    line = b'{"bins":[-60,-58],"centre_hz":120000000,"dev":0,"type":"spectrum"}\n'
    link.receive(line)
    assert queue.get_nowait() == line.decode().strip()
