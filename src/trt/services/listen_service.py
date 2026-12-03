"""Passive monitoring of asynchronous TRT messages (heartbeat and future events)."""

from __future__ import annotations

import threading
from collections.abc import Callable
from typing import Any

from trt.core.modes import format_hwid
from trt.core.node import is_chained_address
from trt.transport.frame_reader import (
    EVENT_CHAIN_LINK,
    EVENT_HEARTBEAT,
    EVENT_MODE_VALUE,
    FrameReader,
    ReceivedFrame,
)
from trt.transport.serial_transport import SerialTransport, serial

BAUDRATE = 115200
_READ_TIMEOUT_S = 0.2
_RESCAN_S = 1.0  # following: how often new serial ports are looked for

# Wake-up PING sent when a port opens and when its board restarts: a NUCLEO starts its chain master (I2C
# checks of chained boards, their BEAT) only after the host talked to it. Same request as discovery's
# first probe (BOARD_ID 2); its own SEQ_ID so that the reply is recognised and not shown.
WAKE_SEQUENCE_ID = 0xFFFF
WAKE_FRAME = bytes.fromhex("AA55 0100 0002 FFFF 0001 0000 0000")


# Names of the frames that cross the chain link (firmware core/protocol/identifiers.h).
_LINK_FRAME_NAMES = {
    0x0001: "PING",
    0x000B: "HWID",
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


def pulse_word(board_id: int) -> str:
    """HEARTBEAT for a board that reports itself; BEAT for a chained board (202): its master sends it each
    time the board answers the master's once-per-second check over I2C, i.e. the I2C link is alive."""
    return "BEAT" if is_chained_address(board_id) else "HEARTBEAT"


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


MODE_VALUE_ANALOG_INPUT = 0x01  # MODE_VALUE kind: analog input (TRT-core core/services/mode_value_service.h)


def decode_mode_value(payload: bytes) -> tuple[str, int] | None:
    """MODE_VALUE payload -> (name, raw value): kind 0x01, input 0, value 2048 -> ("A0", 2048).
    None for a kind or length this CLI does not know. The value is shown as sent: never scaled."""
    if len(payload) != 4 or payload[0] != MODE_VALUE_ANALOG_INPUT:
        return None
    return f"A{payload[1]}", int.from_bytes(payload[2:4], byteorder="big")


def describe_frame(frame: ReceivedFrame) -> str:
    """Return a one-line description of a received frame."""
    if frame.is_event and frame.command == EVENT_MODE_VALUE:
        value = decode_mode_value(frame.payload)
        return f"MODE {value[0]}={value[1]}" if value else f"MODE payload={frame.payload.hex()}"
    if frame.is_event and frame.command == EVENT_CHAIN_LINK:
        return describe_chain_link(frame.payload)
    if frame.is_event and frame.command == EVENT_HEARTBEAT:
        word = pulse_word(frame.board_id)
        if len(frame.payload) == 2:
            hwid = int.from_bytes(frame.payload, byteorder="big")
            return f"{word} HWID={format_hwid(hwid)}"
        return word
    kind = "EVENT" if frame.is_event else "FRAME"
    text = f"{kind} 0x{frame.command:04X}"
    if frame.payload:
        text += f" payload={frame.payload.hex()}"
    return text


class ListenService:
    """Read TRT frames from serial ports. With ``wake`` (default) one PING is sent to each board when its
    port opens and when it restarts, so a chain master starts polling its I2C port; nothing else is sent.

    Without an explicit port list the service *follows* the serial ports: it keeps running with no port,
    opens ports that appear (checked every second) and drops ports that disappear, until stopped.
    """

    def __init__(self, ports: list[str] | None = None, baudrate: int = BAUDRATE, wake: bool = True) -> None:
        self.follow = ports is None
        self.wake = wake
        self.ports = ports if ports is not None else SerialTransport.available_ports()
        self.baudrate = baudrate

    def listen(
        self,
        on_frame: Callable[[str, ReceivedFrame], None],
        stop: threading.Event,
        board_id: int | None = None,
        on_error: Callable[[str, Exception], None] | None = None,
        on_port: Callable[[str, bool], None] | None = None,
    ) -> int:
        """Block until ``stop`` is set (fixed port list: also when every port closed). Returns how many
        ports were opened.

        ``on_frame`` is called from reader threads as ``on_frame(port, frame)``; ``on_port(port, True)``
        when a port was opened and ``on_port(port, False)`` when it closed (board unplugged).
        When ``board_id`` is given, frames from other boards are ignored.
        """
        if serial is None:
            raise RuntimeError("pyserial is required to listen to TRT boards")

        lock = threading.Lock()
        active: dict[str, Any] = {}
        threads: list[threading.Thread] = []
        opened_count = 0

        def closed(port: str, error: Exception | None) -> None:
            with lock:
                connection = active.pop(port, None)
            if connection is not None:
                try:
                    connection.close()
                except (OSError, serial.SerialException):
                    pass
            if error is not None and on_error is not None and not self.follow:
                on_error(port, error)
            if on_port is not None:
                on_port(port, False)

        def open_port(port: str) -> None:
            nonlocal opened_count
            try:
                connection = serial.Serial(port, self.baudrate, timeout=_READ_TIMEOUT_S)
            except (OSError, ValueError, serial.SerialException) as error:  # busy / not accessible
                if on_error is not None and not self.follow:  # following: retried on the next scan
                    on_error(port, error)
                return
            with lock:
                active[port] = connection
            opened_count += 1
            if on_port is not None:
                on_port(port, True)
            if self.wake:
                self._send_wake(connection)
            thread = threading.Thread(
                target=self._read_loop, args=(connection, on_frame, stop, board_id, closed, self.wake), daemon=True
            )
            threads.append(thread)
            thread.start()

        for port in self.ports:
            open_port(port)
        try:
            if self.follow:
                while not stop.wait(_RESCAN_S):
                    try:
                        present = SerialTransport.available_ports()
                    except OSError:
                        continue
                    with lock:
                        new_ports = [port for port in present if port not in active]
                    for port in new_ports:
                        open_port(port)
            else:
                for thread in list(threads):
                    while thread.is_alive() and not stop.is_set():
                        thread.join(timeout=0.2)
        finally:
            stop.set()
            for thread in threads:
                thread.join(timeout=1.0)
            with lock:
                remaining = list(active.values())
                active.clear()
            for connection in remaining:
                try:
                    connection.close()
                except (OSError, serial.SerialException):
                    pass
        return opened_count

    @staticmethod
    def _read_loop(
        connection: Any,
        on_frame: Callable[[str, ReceivedFrame], None],
        stop: threading.Event,
        board_id: int | None,
        closed: Callable[[str, Exception | None], None],
        wake: bool = False,
    ) -> None:
        reader = FrameReader()
        port = connection.port
        while not stop.is_set():
            try:
                data = connection.read(max(connection.in_waiting, 1))
            except (OSError, serial.SerialException) as error:  # unplugged
                closed(port, error)
                return
            for frame in reader.feed(data):
                if wake and not frame.is_event and frame.sequence_id == WAKE_SEQUENCE_ID:
                    continue  # the reply to our wake-up PING
                if (
                    wake
                    and frame.is_event
                    and frame.command == EVENT_HEARTBEAT
                    and frame.sequence_id == 1
                    and not is_chained_address(frame.board_id)
                ):
                    ListenService._send_wake(connection)  # the board restarted: wake it again
                if board_id is None or frame.board_id == board_id:
                    on_frame(port, frame)

    @staticmethod
    def _send_wake(connection: Any) -> None:
        try:
            connection.write(WAKE_FRAME)
        except (OSError, serial.SerialException):
            pass  # unplugged: the reader notices
