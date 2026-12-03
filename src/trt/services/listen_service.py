"""Passive monitoring of asynchronous TRT messages (heartbeat and future events)."""

from __future__ import annotations

import threading
from collections.abc import Callable
from typing import Any

from trt.core.modes import format_hwid
from trt.transport.frame_reader import EVENT_CHAIN_LINK, EVENT_HEARTBEAT, FrameReader, ReceivedFrame
from trt.transport.serial_transport import SerialTransport, serial

BAUDRATE = 115200
_READ_TIMEOUT_S = 0.2


# Names of the frames that cross the chain link (firmware core/protocol/identifiers.h).
_LINK_FRAME_NAMES = {
    0x0001: "PING",
    0x0020: "CHAIN_ASSIGN_ID",
    0x0021: "CHAIN_TOPOLOGY",
    0x8001: "ACK",
    0x8002: "NACK",
    0x8003: "DATA",
}
_LINK_STATUS = {
    0: "ok",
    1: "NO ACK (nothing answers I2C address 0x10)",
    2: "NO REPLY (timeout)",
    3: "DAMAGED FRAME",
}


def describe_chain_link(payload: bytes) -> str:
    """Decode a CHAIN_LINK event: one TRT frame the board moved over its I2C link."""
    if len(payload) < 8:
        return f"I2C {payload.hex()}"
    side = "master" if payload[0] == 0 else "slave"
    direction = "sent" if payload[1] == 0 else "received"
    status = _LINK_STATUS.get(payload[2], f"status {payload[2]}")
    port = payload[3]
    board_id = int.from_bytes(payload[4:6], byteorder="big")
    command = int.from_bytes(payload[6:8], byteorder="big")
    if command == 0 and board_id == 0:
        frame = "-"
    else:
        name = _LINK_FRAME_NAMES.get(command, f"0x{command:04X}")
        target = "broadcast" if board_id == 0xFFFF else str(board_id)
        frame = f"{name} board {target}"
    where = f" port {port}" if side == "master" else ""
    return f"I2C {side}{where} {direction} {frame}: {status}"


def describe_frame(frame: ReceivedFrame) -> str:
    """Return a one-line description of a received frame."""
    if frame.is_event and frame.command == EVENT_CHAIN_LINK:
        return describe_chain_link(frame.payload)
    if frame.is_event and frame.command == EVENT_HEARTBEAT:
        if len(frame.payload) == 2:
            hwid = int.from_bytes(frame.payload, byteorder="big")
            return f"HEARTBEAT HWID={format_hwid(hwid)}"
        return "HEARTBEAT"
    kind = "EVENT" if frame.is_event else "FRAME"
    text = f"{kind} 0x{frame.command:04X}"
    if frame.payload:
        text += f" payload={frame.payload.hex()}"
    return text


class ListenService:
    """Read TRT frames from serial ports without sending anything."""

    def __init__(self, ports: list[str] | None = None, baudrate: int = BAUDRATE) -> None:
        self.ports = ports if ports is not None else SerialTransport.available_ports()
        self.baudrate = baudrate

    def listen(
        self,
        on_frame: Callable[[str, ReceivedFrame], None],
        stop: threading.Event,
        board_id: int | None = None,
        on_error: Callable[[str, Exception], None] | None = None,
    ) -> int:
        """Block until ``stop`` is set. Returns how many ports could be opened.

        ``on_frame`` is called from reader threads as ``on_frame(port, frame)``.
        When ``board_id`` is given, frames from other boards are ignored.
        """
        if serial is None:
            raise RuntimeError("pyserial is required to listen to TRT boards")

        opened: list[serial.Serial] = []
        for port in self.ports:
            try:
                opened.append(serial.Serial(port, self.baudrate, timeout=_READ_TIMEOUT_S))
            except (OSError, ValueError) as error:  # port busy / not accessible
                if on_error is not None:
                    on_error(port, error)

        threads = [
            threading.Thread(target=self._read_loop, args=(connection, on_frame, stop, board_id, on_error), daemon=True)
            for connection in opened
        ]
        for thread in threads:
            thread.start()
        try:
            for thread in threads:
                while thread.is_alive() and not stop.is_set():
                    thread.join(timeout=0.2)
        finally:
            stop.set()
            for thread in threads:
                thread.join(timeout=1.0)
            for connection in opened:
                connection.close()
        return len(opened)

    @staticmethod
    def _read_loop(
        connection: Any,
        on_frame: Callable[[str, ReceivedFrame], None],
        stop: threading.Event,
        board_id: int | None,
        on_error: Callable[[str, Exception], None] | None,
    ) -> None:
        reader = FrameReader()
        while not stop.is_set():
            try:
                data = connection.read(max(connection.in_waiting, 1))
            except (OSError, serial.SerialException) as error:
                if on_error is not None:
                    on_error(connection.port, error)
                return
            for frame in reader.feed(data):
                if board_id is None or frame.board_id == board_id:
                    on_frame(connection.port, frame)
