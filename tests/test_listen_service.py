from __future__ import annotations

from typer.testing import CliRunner

from trt.cli import app
from trt.commands import listen as listen_command
from trt.transport.frame_reader import EVENT_HEARTBEAT, ReceivedFrame


def test_listen_shows_one_live_row_per_board(monkeypatch) -> None:
    class FakeListenService:
        ports = ["COM1"]

        def listen(self, on_frame, stop, board_id=None, on_error=None) -> int:
            on_frame(
                "COM1",
                ReceivedFrame(
                    board_id=201,
                    sequence_id=23,
                    command=EVENT_HEARTBEAT,
                    flags=0x02,
                    payload=b"\x00\x02",
                ),
            )
            on_frame(
                "COM1",
                ReceivedFrame(
                    board_id=201,
                    sequence_id=24,
                    command=EVENT_HEARTBEAT,
                    flags=0x02,
                    payload=b"",
                ),
            )
            on_frame(
                "COM1",
                ReceivedFrame(
                    board_id=101,
                    sequence_id=23,
                    command=EVENT_HEARTBEAT,
                    flags=0x02,
                    payload=b"",
                )
            )
            return 1

    class FakeLive:
        instances = []

        def __init__(self, renderable, **_kwargs) -> None:
            self.final_table = renderable
            self.instances.append(self)

        def __enter__(self):
            return self

        def __exit__(self, *_args) -> None:
            return None

        def update(self, renderable, **_kwargs) -> None:
            self.final_table = renderable

    monkeypatch.setattr(listen_command, "ListenService", FakeListenService)
    monkeypatch.setattr(listen_command, "Live", FakeLive)
    result = CliRunner().invoke(app, ["listen"])

    assert result.exit_code == 0, result.output
    table = FakeLive.instances[-1].final_table
    assert len(table.rows) == 2
    assert table.columns[0]._cells == ["101", "201"]
    assert table.columns[2]._cells == ["----", "0010"]
    assert [cell.plain for cell in table.columns[3]._cells] == [
        "HEARTBEAT",
        "HEARTBEAT",
    ]
    assert [column.width for column in table.columns] == [5, 9, 4, 18]
    power_on_table = listen_command._heartbeat_table(
        {
            201: listen_command.BoardHeartbeat(
                hwid="0010", message="HEARTBEAT POWER-ON", last_heartbeat=10.0
            )
        },
        10.0,
    )
    assert [column.width for column in power_on_table.columns] == [5, 9, 4, 18]


def test_power_on_uses_heartbeat_sequence_reset_and_hwid_is_retained() -> None:
    boards = {}

    def heartbeat(sequence_id: int, payload: bytes = b"") -> None:
        listen_command._update_board_status(
            boards,
            ReceivedFrame(
                board_id=201,
                sequence_id=sequence_id,
                command=EVENT_HEARTBEAT,
                flags=0x02,
                payload=payload,
            ),
            now=float(sequence_id),
        )

    heartbeat(8, b"\x00\x02")
    assert boards[201].message == "HEARTBEAT"
    assert boards[201].hwid == "0010"

    heartbeat(9)
    assert boards[201].message == "HEARTBEAT"
    assert boards[201].hwid == "0010"

    heartbeat(1)
    assert boards[201].message == "HEARTBEAT POWER-ON"
    heartbeat(2)
    assert boards[201].message == "HEARTBEAT"

    fresh_board = {}
    listen_command._update_board_status(
        fresh_board,
        ReceivedFrame(
            board_id=202,
            sequence_id=1,
            command=EVENT_HEARTBEAT,
            flags=0x02,
            payload=b"",
        ),
        now=10.0,
    )
    assert fresh_board[202].message == "HEARTBEAT POWER-ON"


def test_heartbeat_table_pulses_red_and_stale_boards_expire() -> None:
    now = 10.0
    boards = {
        201: listen_command.BoardHeartbeat(
            hwid="0010", message="HEARTBEAT", last_seen=now, last_heartbeat=now
        ),
        101: listen_command.BoardHeartbeat(
            hwid="0000", message="HEARTBEAT", last_seen=now - 6, last_heartbeat=now - 6
        ),
    }

    table = listen_command._heartbeat_table(boards, now)
    assert table.columns[3]._cells[1].style == "bright_red"

    listen_command._remove_stale_boards(boards, now)
    assert list(boards) == [201]


def test_heartbeat_returns_to_dark_red_after_pulse() -> None:
    status = listen_command.BoardHeartbeat(
        hwid="0010", message="HEARTBEAT", last_seen=10.4, last_heartbeat=10.0
    )
    table = listen_command._heartbeat_table({201: status}, 10.4)
    assert table.columns[3]._cells[0].style == "dark_red"


def test_hwid_change_while_running_is_shown() -> None:
    boards = {}

    def heartbeat(sequence_id: int, hwid: int) -> None:
        listen_command._update_board_status(
            boards,
            ReceivedFrame(board_id=201, sequence_id=sequence_id, command=EVENT_HEARTBEAT, flags=0x02,
                          payload=hwid.to_bytes(2, "big")),
            now=float(sequence_id),
        )

    heartbeat(5, 0)
    assert boards[201].message == "HEARTBEAT"  # first HWID seen: not a change
    heartbeat(6, 2)
    assert (boards[201].hwid, boards[201].message) == ("0010", "HWID CHANGED")
    heartbeat(7, 2)
    assert boards[201].message == "HEARTBEAT"
    heartbeat(1, 0)  # a reboot with another HWID reports the reboot
    assert boards[201].message == "HEARTBEAT POWER-ON"


def test_listen_and_event_text_use_the_pin_pattern() -> None:
    from trt.services.listen_service import describe_frame

    frame = ReceivedFrame(board_id=201, sequence_id=4, command=EVENT_HEARTBEAT, flags=0x02, payload=b"\x00\x02")
    assert describe_frame(frame) == "HEARTBEAT HWID=0010"
    boards = {}
    listen_command._update_board_status(boards, frame, now=1.0)
    assert boards[201].hwid == "0010"
    odd = ReceivedFrame(board_id=201, sequence_id=5, command=EVENT_HEARTBEAT, flags=0x02, payload=b"\x00\x2a")
    listen_command._update_board_status(boards, odd, now=2.0)
    assert boards[201].hwid == "0x2A"  # outside the 4 ID pins: hex, never a misleading pattern


def test_listen_shows_the_transport_each_board_is_reached_on() -> None:
    boards = {}
    frame = ReceivedFrame(board_id=201, sequence_id=4, command=EVENT_HEARTBEAT, flags=0x02, payload=b"\x00\x08")
    listen_command._update_board_status(boards, frame, now=1.0, port="COM9")
    assert boards[201].transport == "COM9"
    table = listen_command._heartbeat_table(boards, now=1.0)
    assert [column.header for column in table.columns] == ["Board", "Transport", "HWID", "Message"]
    assert table.columns[1]._cells == ["COM9"]
    assert table.columns[2]._cells == ["1000"]
