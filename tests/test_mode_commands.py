from __future__ import annotations

import pytest
from typer.testing import CliRunner

from trt.cli import app
from trt.commands import board as board_commands
from trt.services import board_query_service, mode_command_service
from trt.transport.serial_transport import SerialTransport

runner = CliRunner()
ACK, NACK, DATA = 0x8001, 0x8002, 0x8003


class FakeTransport:
    Frame = SerialTransport.Frame
    sent: list[tuple[int, bytes]] = []
    reply: tuple[int, bytes] = (ACK, b"")
    mode = b"mode_0013_ledctl"

    def __init__(self, port: str, baudrate: int = 115200, timeout: float = 1.0) -> None:
        pass

    def exchange_command(self, command: int, board_id: str | int, payload: bytes = b"") -> SerialTransport.Frame:
        FakeTransport.sent.append((command, payload))
        if command == 0x000A:
            return self.Frame(201, 1, DATA, FakeTransport.mode)
        return self.Frame(201, 1, *FakeTransport.reply)

    def close(self) -> None:
        pass


@pytest.fixture(autouse=True)
def fake_board(monkeypatch: pytest.MonkeyPatch) -> None:
    FakeTransport.sent = []
    FakeTransport.reply = (ACK, b"")
    FakeTransport.mode = b"mode_0013_ledctl"
    resolve = lambda board_id, port=None: (str(int(board_id, 0)), port or "COM8", 115200)  # noqa: E731
    for module in (mode_command_service, board_query_service):
        monkeypatch.setattr(module, "SerialTransport", FakeTransport)
        monkeypatch.setattr(module, "resolve_serial_connection", resolve)


def _mode_commands() -> list[bytes]:
    return [payload for command, payload in FakeTransport.sent if command == 0x0030]


def test_frame_carries_the_payload() -> None:
    frame = SerialTransport()._encode_frame(201, 7, 0x0030, b"\x0d\x03\x32")
    assert frame == bytes.fromhex("aa5501 00 00c9 0007 0030 0003 0d0332 0000".replace(" ", ""))
    assert SerialTransport()._encode_frame(201, 7, 0x0001)[10:12] == b"\x00\x00"  # queries unchanged


@pytest.mark.parametrize(
    ("args", "payload"),
    [
        (["led-on", "201"], b"\x0d\x01"),
        (["led-off", "201"], b"\x0d\x02"),
        (["led-pwm", "201", "50"], b"\x0d\x03\x32"),
        (["led-status", "201"], b"\x0d\x04"),
    ],
)
def test_led_commands_send_mode_command(args: list[str], payload: bytes) -> None:
    result = runner.invoke(app, ["board", *args])
    assert result.exit_code == 0, result.output
    assert "ACK" in result.output
    assert _mode_commands() == [payload]


def test_led_status_shows_level() -> None:
    FakeTransport.reply = (DATA, b"\x32")
    result = runner.invoke(app, ["board", "led-status", "201"])
    assert result.exit_code == 0
    assert "50 %" in result.output


def test_board_rejects_invalid_argument() -> None:
    FakeTransport.reply = (NACK, b"\x00\x03")
    result = runner.invoke(app, ["board", "led-pwm", "201", "101"])  # byte-sized, so it reaches the board
    assert result.exit_code == 2
    assert "invalid" in result.output


def test_mismatch_is_reported_as_not_executed() -> None:
    FakeTransport.reply = (NACK, b"\x00\x02")
    result = runner.invoke(app, ["board", "led-on", "201"])
    assert result.exit_code == 2
    assert "not executed" in result.output
    assert "MISMATCH" in result.output


def test_reset_on_led_mode_sends_reset_op() -> None:
    result = runner.invoke(app, ["board", "reset", "201"])
    assert result.exit_code == 0, result.output
    assert _mode_commands() == [b"\x0d\x05"]


def test_reset_on_other_mode_is_still_refused() -> None:
    FakeTransport.mode = b"mode_0012_blink"
    result = runner.invoke(app, ["board", "reset", "201"])
    assert result.exit_code == 2
    assert _mode_commands() == []
