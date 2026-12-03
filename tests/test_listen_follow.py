"""`trt listen` keeps running without boards and follows serial ports that appear and disappear."""

from __future__ import annotations

import threading
import time

import pytest

from trt.services import listen_service
from trt.transport.frame_reader import EVENT_HEARTBEAT

HEARTBEAT_201 = bytes.fromhex("AA55 0102 00C9 0001 9001 0000 0000")


class FakeSerialModule:
    """pyserial stand-in: ports listed in ``present`` can be opened; ``unplug`` makes reads fail."""

    SerialException = OSError

    def __init__(self) -> None:
        self.present: list[str] = []
        self.unplugged: set[str] = set()
        self.opened: list[str] = []
        self.written: list[tuple[str, bytes]] = []

    def Serial(self, port: str, baudrate: int, timeout: float):  # noqa: N802 - pyserial's name
        if port not in self.present:
            raise OSError(f"{port} not present")
        self.opened.append(port)
        module = self

        class Connection:
            def __init__(self) -> None:
                self.port = port
                self.sent = False

            @property
            def in_waiting(self) -> int:
                return 0

            def read(self, size: int) -> bytes:
                time.sleep(0.01)
                if port in module.unplugged:
                    raise OSError("device disconnected")
                if not self.sent:
                    self.sent = True
                    return HEARTBEAT_201
                return b""

            def write(self, data: bytes) -> int:
                module.written.append((port, data))
                return len(data)

            def close(self) -> None:
                pass

        return Connection()


def test_listen_waits_for_ports_follows_plug_and_unplug(monkeypatch: pytest.MonkeyPatch) -> None:
    fake = FakeSerialModule()
    monkeypatch.setattr(listen_service, "serial", fake)
    monkeypatch.setattr(listen_service, "_RESCAN_S", 0.02)
    monkeypatch.setattr(listen_service.SerialTransport, "available_ports", staticmethod(lambda: list(fake.present)))

    service = listen_service.ListenService()
    assert service.follow and service.ports == []
    frames: list[tuple[str, int]] = []
    ports: list[tuple[str, bool]] = []
    stop = threading.Event()
    worker = threading.Thread(
        target=service.listen,
        args=(lambda port, frame: frames.append((port, frame.command)), stop),
        kwargs={"on_port": lambda port, is_open: ports.append((port, is_open))},
    )
    worker.start()

    def wait_until(condition) -> None:
        deadline = time.monotonic() + 2.0
        while not condition():
            assert time.monotonic() < deadline, (frames, ports)
            time.sleep(0.01)

    time.sleep(0.1)
    assert worker.is_alive() and frames == []  # no board: still listening

    fake.present.append("COM9")  # plugged in
    wait_until(lambda: ("COM9", EVENT_HEARTBEAT) in frames)
    assert ports == [("COM9", True)]

    fake.unplugged.add("COM9")  # unplugged: the port closes, listening goes on
    fake.present.remove("COM9")
    wait_until(lambda: ("COM9", False) in ports)
    assert worker.is_alive()

    fake.present.append("COM10")  # plugged into another port
    wait_until(lambda: ("COM10", EVENT_HEARTBEAT) in frames)
    assert worker.is_alive()

    stop.set()
    worker.join(timeout=2.0)
    assert not worker.is_alive()
    assert ports == [("COM9", True), ("COM9", False), ("COM10", True)]
    # One wake-up PING per opened port (and again after a heartbeat with SEQ 1: a restart).
    assert ("COM9", listen_service.WAKE_FRAME) in fake.written
    assert ("COM10", listen_service.WAKE_FRAME) in fake.written


def test_wake_reply_is_hidden_and_a_restart_wakes_the_board_again() -> None:
    written: list[bytes] = []
    chunks = [
        bytes.fromhex("AA55 0100 00C9 FFFF 8001 0000 0000"),  # ACK to the wake-up PING: hidden
        bytes.fromhex("AA55 0102 00C9 0001 9001 0000 0000"),  # heartbeat SEQ 1: board restarted
        bytes.fromhex("AA55 0102 00CA 0001 9001 0000 0000"),  # BEAT SEQ 1 of 202: not a USB board
    ]
    stop = threading.Event()

    class Connection:
        port = "COM9"
        in_waiting = 0

        def read(self, size: int) -> bytes:
            if chunks:
                return chunks.pop(0)
            stop.set()
            return b""

        def write(self, data: bytes) -> int:
            written.append(data)
            return len(data)

    seen: list[tuple[int, int]] = []
    listen_service.ListenService._read_loop(
        Connection(), lambda port, frame: seen.append((frame.board_id, frame.command)), stop, None,
        lambda port, error: None, True,
    )
    assert seen == [(201, EVENT_HEARTBEAT), (202, EVENT_HEARTBEAT)]
    assert written == [listen_service.WAKE_FRAME]


def test_listen_with_a_fixed_port_list_does_not_follow(monkeypatch: pytest.MonkeyPatch) -> None:
    fake = FakeSerialModule()
    monkeypatch.setattr(listen_service, "serial", fake)
    service = listen_service.ListenService(ports=["COM9"])
    assert not service.follow
    errors: list[str] = []
    stop = threading.Event()
    assert service.listen(lambda port, frame: None, stop, on_error=lambda port, error: errors.append(port)) == 0
    assert errors == ["COM9"]
