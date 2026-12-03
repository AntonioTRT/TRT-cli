"""A saved connection whose COM port no longer exists triggers a new discovery instead of an error."""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from trt.services import board_service
from trt.transport.serial_transport import SerialTransport


class FakeDiscovery:
    runs = 0

    def __init__(self) -> None:
        board = SimpleNamespace(transport=SimpleNamespace(port="COM10", baudrate=115200))
        self.repository = SimpleNamespace(get_by_id=lambda board_id: board if board_id == "202" else None)

    def discover_serial(self) -> list[object]:
        FakeDiscovery.runs += 1
        return []


@pytest.fixture(autouse=True)
def saved_on_com9(monkeypatch: pytest.MonkeyPatch) -> None:
    FakeDiscovery.runs = 0
    monkeypatch.setattr(
        board_service, "load_serial_connections", lambda: {"202": {"port": "COM9", "baudrate": 115200}}
    )
    monkeypatch.setattr(board_service, "BoardDiscoveryService", FakeDiscovery)


def test_saved_port_still_present_is_used(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(SerialTransport, "available_ports", staticmethod(lambda: ["COM9", "COM10"]))
    assert board_service.resolve_serial_connection("202") == ("202", "COM9", 115200)
    assert FakeDiscovery.runs == 0


def test_saved_port_gone_rediscovers(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(SerialTransport, "available_ports", staticmethod(lambda: ["COM10"]))
    assert board_service.resolve_serial_connection("202") == ("202", "COM10", 115200)
    assert FakeDiscovery.runs == 1


def test_explicit_port_is_never_second_guessed(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(SerialTransport, "available_ports", staticmethod(list))
    assert board_service.resolve_serial_connection("202", port="COM9") == ("202", "COM9", 115200)
    assert FakeDiscovery.runs == 0
