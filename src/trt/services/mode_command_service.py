"""Mode-specific commands: MODE_COMMAND (0x0030) to the installed mode of a real board.

Payload = mode ID (1 byte) + mode-defined bytes. Today only mode_0013_ledctl (LED control) defines
commands; TRT-Core hands the frame to the installed mode and the mode answers ACK, DATA or NACK.
"""

from __future__ import annotations

from dataclasses import dataclass

from trt.services.board_service import resolve_serial_connection
from trt.transport.serial_transport import SerialTransport

CMD_MODE_COMMAND = 0x0030
RESP_ACK = 0x8001
RESP_NACK = 0x8002
RESP_DATA = 0x8003

LED_MODE_ID = 13  # mode_0013_ledctl
LED_ON, LED_OFF, LED_PWM, LED_STATUS, LED_RESET = 1, 2, 3, 4, 5

ERROR_UNSUPPORTED = 0x0002
ERROR_INVALID_ARGUMENT = 0x0003


class ModeCommandError(RuntimeError):
    """The board refused the command (NACK) or answered something unexpected."""


@dataclass(frozen=True)
class ModeCommandResult:
    board_id: str
    data: bytes  # DATA payload; empty for ACK


def nack_message(payload: bytes, mode_id: int) -> str:
    code = int.from_bytes(payload[:2], "big") if len(payload) >= 2 else None
    if code == ERROR_UNSUPPORTED:
        return (f"not executed: the board does not run a matching mode {mode_id:04d} "
                "(no mode command, wrong mode, or HWID MISMATCH - check: trt board info ADDRESS)")
    if code == ERROR_INVALID_ARGUMENT:
        return "invalid command or argument (the board rejected it)"
    return f"the board refused the command (NACK 0x{code:04X})" if code is not None else "the board refused the command"


def send_mode_command(
    board_id: str, mode_id: int, op: int, argument: int | None = None, port: str | None = None
) -> ModeCommandResult:
    resolved_id, port, baudrate = resolve_serial_connection(board_id, port)
    payload = bytes([mode_id, op] + ([argument] if argument is not None else []))
    transport = SerialTransport(port=port, baudrate=baudrate)
    try:
        frame = transport.exchange_command(CMD_MODE_COMMAND, resolved_id, payload)
    finally:
        transport.close()
    if frame.command == RESP_NACK:
        raise ModeCommandError(nack_message(frame.payload, mode_id))
    if frame.command not in (RESP_ACK, RESP_DATA):
        raise ModeCommandError(f"unexpected response 0x{frame.command:04X}")
    return ModeCommandResult(str(frame.board_id), frame.payload if frame.command == RESP_DATA else b"")
