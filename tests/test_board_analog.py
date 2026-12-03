"""`trt board read <address> A0` (ANALOG_READ 0x000C) and the address-first form of board commands."""

from __future__ import annotations

import pytest
from typer.testing import CliRunner

from trt.cli import app
from trt.services import board_query_service
from trt.services.board_query_service import (
    BoardQueryService,
    QueryRejectedError,
    QueryUnsupportedError,
    parse_analog_input,
)
from trt.transport.serial_transport import SerialTransport

runner = CliRunner()
DATA = 0x8003
NACK = 0x8002


class FakeTransport:
    """Answers like the Arduino runtime: ANALOG_READ input 0 -> the mode's analog_a0_value."""

    Frame = SerialTransport.Frame
    requests: list[tuple[int, str, bytes]] = []
    published: dict[int, int] | None = {0: 512}  # None: the mode publishes no analog input
    mode = b"mode_0008_analog_read"

    def __init__(self, port: str, baudrate: int = 115200, timeout: float = 1.0) -> None:
        self.port = port

    def exchange_command(self, command: int, board_id: str | int, payload: bytes = b"") -> SerialTransport.Frame:
        FakeTransport.requests.append((command, str(board_id), payload))
        if command == 0x000C:
            if FakeTransport.published is None:
                return self._reply(NACK, b"\x00\x02")  # ERROR_UNSUPPORTED_COMMAND
            if len(payload) != 1 or payload[0] not in FakeTransport.published:
                return self._reply(NACK, b"\x00\x03")  # ERROR_INVALID_ARGUMENT
            return self._reply(DATA, FakeTransport.published[payload[0]].to_bytes(2, "big"))
        if command == 0x000A:
            return self._reply(DATA, FakeTransport.mode)
        return self._reply(NACK, b"\x00\x02")

    def _reply(self, command: int, payload: bytes) -> SerialTransport.Frame:
        return self.Frame(board_id=101, sequence_id=1, command=command, payload=payload)

    def close(self) -> None:
        pass


@pytest.fixture(autouse=True)
def fake_board(monkeypatch: pytest.MonkeyPatch) -> None:
    FakeTransport.requests = []
    FakeTransport.published = {0: 512}
    monkeypatch.setattr(board_query_service, "SerialTransport", FakeTransport)
    monkeypatch.setattr(
        board_query_service,
        "resolve_serial_connection",
        lambda board_id, port=None: (str(int(board_id, 0)), port or "COM6", 115200),
    )


def test_request_frame_carries_the_input_number() -> None:
    frame = SerialTransport(port="COM1")._encode_frame(board_id=101, sequence_id=1, command=0x000C, payload=b"\x00")
    assert frame == bytes.fromhex("AA55 0100 0065 0001 000C 0001 00 0000")
    no_payload = SerialTransport(port="COM1")._encode_frame(board_id=2, sequence_id=1, command=1)
    assert no_payload == bytes.fromhex("AA55010000020001000100000000")  # unchanged for every other command


@pytest.mark.parametrize(("text", "number"), [("A0", 0), ("a0", 0), (" A5 ", 5), ("A7", 7)])
def test_analog_input_names(text: str, number: int) -> None:
    assert parse_analog_input(text) == number


@pytest.mark.parametrize("text", ["", "A", "B0", "0", "A8", "A-1", "AA0"])
def test_invalid_analog_input_names_are_rejected_before_sending(text: str) -> None:
    with pytest.raises(ValueError, match="analog input"):
        BoardQueryService().read_analog("101", text)
    assert FakeTransport.requests == []


def test_read_analog_returns_the_published_value() -> None:
    reading = BoardQueryService().read_analog("101", "a0")
    assert (reading.board_id, reading.input_name, reading.value) == ("101", "A0", 512)
    assert FakeTransport.requests == [(0x000C, "101", b"\x00")]


def test_unpublished_input_and_mode_without_analog_are_reported() -> None:
    with pytest.raises(QueryRejectedError, match="A1 is not published"):
        BoardQueryService().read_analog("101", "A1")
    FakeTransport.published = None
    with pytest.raises(QueryUnsupportedError, match="does not publish analog readings"):
        BoardQueryService().read_analog("101", "A0")


@pytest.mark.parametrize("words", [["board", "read", "101", "A0"], ["board", "101", "read", "A0"]])
def test_cli_read_a0_both_word_orders(words: list[str]) -> None:
    result = runner.invoke(app, words)
    assert result.exit_code == 0, result.output
    assert "101  A0: 512" in result.output


def test_cli_read_reports_unsupported_and_unpublished_inputs() -> None:
    result = runner.invoke(app, ["board", "101", "read", "A3"])
    assert result.exit_code == 2
    assert "not available" in result.output and "A3 is not published" in result.output
    FakeTransport.published = None
    result = runner.invoke(app, ["board", "101", "read", "A0"])
    assert result.exit_code == 2
    assert "unsupported" in result.output


def test_cli_read_rejects_a_bad_input_name() -> None:
    result = runner.invoke(app, ["board", "101", "read", "B0"])
    assert result.exit_code == 1
    assert "not an analog input" in result.output
    assert FakeTransport.requests == []


@pytest.mark.parametrize("words", [["board", "mode", "101"], ["board", "101", "mode"]])
def test_cli_mode_both_word_orders(words: list[str]) -> None:
    result = runner.invoke(app, words)
    assert result.exit_code == 0, result.output
    assert "101  mode: mode_0008_analog_read" in result.output
    assert FakeTransport.requests == [(0x000A, "101", b"")]


def test_address_first_is_not_applied_to_command_groups() -> None:
    # `adc` is a (simulated) command group: "trt board 101 adc ..." must not be rewritten to "adc 101 ...".
    result = runner.invoke(app, ["board", "101", "adc", "list"])
    assert result.exit_code != 0
    assert FakeTransport.requests == []
