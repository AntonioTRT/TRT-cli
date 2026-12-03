from __future__ import annotations

from typer.testing import CliRunner

from trt.cli import app
from trt.commands import listen as listen_command
from trt.transport.frame_reader import EVENT_HEARTBEAT, ReceivedFrame


def _styles(message) -> dict[str, str]:
    """Message part -> its colour: {'HEARTBEAT': 'dark_red', 'A0=2048': 'cyan'}."""
    return {message.plain[span.start:span.end]: str(span.style) for span in message.spans}


def test_listen_shows_one_live_row_per_board(monkeypatch) -> None:
    class FakeListenService:
        ports = ["COM1"]

        def listen(self, on_frame, stop, board_id=None, on_error=None, **_kwargs) -> int:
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
    assert [column.width for column in table.columns] == [5, 9, 4, 40]
    power_on_table = listen_command._heartbeat_table(
        {
            (201, "COM9"): listen_command.BoardHeartbeat(
                hwid="0010", beat="HEARTBEAT", system="POWER-ON", system_at=10.0, last_heartbeat=10.0
            )
        },
        10.0,
    )
    assert [column.width for column in power_on_table.columns] == [5, 9, 4, 40]
    assert power_on_table.columns[3]._cells[0].plain == "HEARTBEAT  POWER-ON"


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
    assert (boards[201, "-"].beat, boards[201, "-"].system) == ("HEARTBEAT", "")
    assert boards[201, "-"].hwid == "0010"

    heartbeat(9)
    assert (boards[201, "-"].beat, boards[201, "-"].system) == ("HEARTBEAT", "")
    assert boards[201, "-"].hwid == "0010"

    heartbeat(1)
    assert (boards[201, "-"].beat, boards[201, "-"].system, boards[201, "-"].system_at) == ("HEARTBEAT", "POWER-ON", 1.0)
    heartbeat(2)
    assert (boards[201, "-"].beat, boards[201, "-"].system_at) == ("HEARTBEAT", 1.0)  # still the same POWER-ON

    fresh_board = {}
    listen_command._update_board_status(
        fresh_board,
        ReceivedFrame(
            board_id=301,
            sequence_id=1,
            command=EVENT_HEARTBEAT,
            flags=0x02,
            payload=b"",
        ),
        now=10.0,
    )
    assert (fresh_board[301, "-"].beat, fresh_board[301, "-"].system) == ("HEARTBEAT", "POWER-ON")


def test_heartbeat_table_pulses_red_and_stale_boards_expire() -> None:
    now = 10.0
    boards = {
        (201, "COM9"): listen_command.BoardHeartbeat(
            hwid="0010", beat="HEARTBEAT", last_seen=now, last_heartbeat=now
        ),
        (101, "COM6"): listen_command.BoardHeartbeat(
            hwid="0000", beat="HEARTBEAT", last_seen=now - 6, last_heartbeat=now - 6
        ),
    }

    table = listen_command._heartbeat_table(boards, now)
    assert _styles(table.columns[3]._cells[1]) == {"HEARTBEAT": "bright_red"}

    listen_command._remove_stale_boards(boards, now)
    assert list(boards) == [(201, "COM9")]


def test_heartbeat_returns_to_dark_red_after_pulse() -> None:
    status = listen_command.BoardHeartbeat(
        hwid="0010", beat="HEARTBEAT", last_seen=10.4, last_heartbeat=10.0
    )
    table = listen_command._heartbeat_table({(201, "COM9"): status}, 10.4)
    assert _styles(table.columns[3]._cells[0]) == {"HEARTBEAT": "dark_red"}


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
    assert boards[201, "-"].system == ""  # first HWID seen: not a change
    heartbeat(6, 2)
    assert (boards[201, "-"].hwid, boards[201, "-"].system) == ("0010", "HWID CHANGED")
    heartbeat(7, 2)
    assert boards[201, "-"].beat == "HEARTBEAT"
    heartbeat(1, 0)  # a reboot with another HWID reports the reboot
    assert boards[201, "-"].system == "POWER-ON"


def test_listen_and_event_text_use_the_pin_pattern() -> None:
    from trt.services.listen_service import describe_frame

    frame = ReceivedFrame(board_id=201, sequence_id=4, command=EVENT_HEARTBEAT, flags=0x02, payload=b"\x00\x02")
    assert describe_frame(frame) == "HEARTBEAT HWID=0010"
    boards = {}
    listen_command._update_board_status(boards, frame, now=1.0)
    assert boards[201, "-"].hwid == "0010"
    odd = ReceivedFrame(board_id=201, sequence_id=5, command=EVENT_HEARTBEAT, flags=0x02, payload=b"\x00\x2a")
    listen_command._update_board_status(boards, odd, now=2.0)
    assert boards[201, "-"].hwid == "0x2A"  # outside the 4 ID pins: hex, never a misleading pattern


def test_listen_shows_the_transport_each_board_is_reached_on() -> None:
    boards = {}
    frame = ReceivedFrame(board_id=201, sequence_id=4, command=EVENT_HEARTBEAT, flags=0x02, payload=b"\x00\x08")
    listen_command._update_board_status(boards, frame, now=1.0, port="COM9")
    assert boards[201, "COM9"].transport == "COM9"
    table = listen_command._heartbeat_table(boards, now=1.0)
    assert [column.header for column in table.columns] == ["Board", "Transport", "HWID", "Message"]
    assert table.columns[1]._cells == ["COM9"]
    assert table.columns[2]._cells == ["1000"]


def test_two_boards_with_the_same_address_on_two_ports_stay_two_rows() -> None:
    boards = {}
    for port in ("COM9", "COM10"):
        frame = ReceivedFrame(board_id=201, sequence_id=3, command=EVENT_HEARTBEAT, flags=0x02, payload=b"")
        listen_command._update_board_status(boards, frame, now=1.0, port=port)
    table = listen_command._heartbeat_table(boards, now=1.0)
    assert table.columns[0]._cells == ["201", "201"]
    assert table.columns[1]._cells == ["COM10", "COM9"]


def test_chain_link_events_are_decoded_and_kept_out_of_the_table() -> None:
    from trt.services.listen_service import describe_frame
    from trt.transport.frame_reader import EVENT_CHAIN_LINK

    def link(payload: bytes) -> ReceivedFrame:
        return ReceivedFrame(board_id=201, sequence_id=7, command=EVENT_CHAIN_LINK, flags=0x02, payload=payload)

    ping_nack = link(bytes([0, 0, 1, 1, 0xFF, 0xFF, 0x00, 0x01]))
    assert describe_frame(ping_nack) == (
        "I2C master port 1 sent PING board broadcast: NO ACK (nothing answers I2C address 0x10)"
    )
    ack = link(bytes([0, 1, 0, 1, 0x00, 0xCA, 0x80, 0x01]))
    assert describe_frame(ack) == "I2C master port 1 received ACK board 202: ok"
    assign = link(bytes([1, 1, 0, 0, 0xFF, 0xFF, 0x00, 0x20]))
    assert describe_frame(assign) == "I2C slave received CHAIN_ASSIGN_ID board broadcast: ok"
    timeout = link(bytes([0, 1, 2, 1, 0, 0, 0, 0]))
    assert describe_frame(timeout) == "I2C master port 1 received -: NO REPLY (timeout)"

    boards = {}
    heartbeat = ReceivedFrame(board_id=201, sequence_id=3, command=EVENT_HEARTBEAT, flags=0x02, payload=b"")
    listen_command._update_board_status(boards, heartbeat, now=1.0, port="COM9")
    listen_command._update_board_status(boards, ping_nack, now=2.0, port="COM9")
    assert (boards[201, "COM9"].beat, boards[201, "COM9"].system) == ("HEARTBEAT", "")
    assert boards[201, "COM9"].last_seen == 2.0


def test_listen_verbose_prints_one_plain_line_per_frame(monkeypatch) -> None:
    from trt.transport.frame_reader import EVENT_CHAIN_LINK

    class FakeListenService:
        ports = ["COM9", "COM10"]

        def listen(self, on_frame, stop, board_id=None, on_error=None, **_kwargs) -> int:
            on_frame("COM9", ReceivedFrame(201, 1, EVENT_HEARTBEAT, 0x02, b""))
            on_frame("COM9", ReceivedFrame(201, 2, EVENT_CHAIN_LINK, 0x02, bytes([0, 0, 0, 1, 0xFF, 0xFF, 0, 1])))
            on_frame("COM10", ReceivedFrame(202, 3, EVENT_CHAIN_LINK, 0x02, bytes([1, 0, 0, 0, 0, 0xCA, 0x80, 1])))
            return 2

    monkeypatch.setattr(listen_command, "ListenService", FakeListenService)
    result = CliRunner().invoke(app, ["listen-verbose"])

    assert result.exit_code == 0, result.output
    lines = [line for line in result.output.splitlines() if line.strip()]
    assert lines[0] == "Listening to all boards on COM9, COM10 (Ctrl+C to stop)"
    assert "COM9" in lines[2] and "201" in lines[2] and lines[2].endswith("HEARTBEAT")
    assert lines[3].endswith("I2C master port 1 sent PING board broadcast: ok")
    assert "COM10" in lines[4] and lines[4].endswith("I2C slave sent ACK board 202: ok")


def test_chained_board_heartbeat_shows_i2c_through_the_masters_port() -> None:
    boards = {}
    for board_id in (201, 202):
        frame = ReceivedFrame(board_id=board_id, sequence_id=4, command=EVENT_HEARTBEAT, flags=0x02, payload=b"\x00\x00")
        listen_command._update_board_status(boards, frame, now=1.0, port="COM9")
    table = listen_command._heartbeat_table(boards, now=1.0)
    assert table.columns[0]._cells == ["201", "202"]
    assert table.columns[1]._cells == ["COM9", "I2C 0x10"]
    assert [cell.plain for cell in table.columns[3]._cells] == ["HEARTBEAT", "BEAT"]


def test_beat_is_bright_then_dark_red_then_fades_to_grey() -> None:
    from trt.services.listen_service import describe_frame

    beat = ReceivedFrame(board_id=202, sequence_id=1, command=EVENT_HEARTBEAT, flags=0x02, payload=bytes(2))
    assert describe_frame(beat) == "BEAT HWID=0000"
    boards = {}
    listen_command._update_board_status(boards, beat, now=10.0, port="COM9")
    assert (boards[202, "COM9"].beat, boards[202, "COM9"].system) == ("BEAT", "POWER-ON")  # (re)assigned

    def color(now: float) -> str:
        return _styles(listen_command._heartbeat_table(boards, now).columns[3]._cells[0])["BEAT"]

    assert color(10.1) == "bright_red"
    assert color(11.0) == "dark_red"
    assert color(13.0) == "grey30"  # two beats missed


def test_mode_values_have_their_own_column_raw_and_fade() -> None:
    from trt.services.listen_service import describe_frame
    from trt.transport.frame_reader import EVENT_MODE_VALUE

    a0 = ReceivedFrame(board_id=201, sequence_id=9, command=EVENT_MODE_VALUE, flags=0x02, payload=bytes([1, 0, 0x08, 0x00]))
    assert describe_frame(a0) == "MODE A0=2048"
    boards = {}
    heartbeat = ReceivedFrame(board_id=201, sequence_id=5, command=EVENT_HEARTBEAT, flags=0x02, payload=bytes([0, 8]))
    listen_command._update_board_status(boards, heartbeat, now=1.0, port="COM9")
    listen_command._update_board_status(boards, a0, now=1.1, port="COM9")
    status = boards[201, "COM9"]
    assert (status.beat, status.system, status.mode_values) == ("HEARTBEAT", "", {"A0": 2048})

    table = listen_command._heartbeat_table(boards, now=1.2)
    row = [column._cells[0] for column in table.columns]
    assert [row[0], row[1], row[2]] == ["201", "COM9", "1000"]
    assert row[3].plain == "HEARTBEAT  A0=2048"  # one Message: beat, then the mode's raw value

    def mode_style(now: float) -> str | None:
        return _styles(listen_command._heartbeat_table(boards, now=now).columns[3]._cells[0]).get("A0=2048")

    assert mode_style(1.2) == "bright_cyan"  # just arrived
    assert mode_style(2.0) == "cyan"
    assert mode_style(5.0) == "grey30"  # no new value for 2.5 s
    assert mode_style(6.2) is None  # gone after 5 s

    # Unknown kinds are not guessed at: listen-verbose shows the raw payload, the table ignores them.
    odd = ReceivedFrame(board_id=201, sequence_id=10, command=EVENT_MODE_VALUE, flags=0x02, payload=bytes([7, 0, 0, 1]))
    assert describe_frame(odd) == "MODE payload=07000001"
    listen_command._update_board_status(boards, odd, now=1.3, port="COM9")
    assert status.mode_values == {"A0": 2048}


def test_system_message_clears_after_its_hold_time() -> None:
    boards = {}
    first = ReceivedFrame(board_id=201, sequence_id=1, command=EVENT_HEARTBEAT, flags=0x02, payload=b"")
    listen_command._update_board_status(boards, first, now=0.0, port="COM9")
    assert listen_command._heartbeat_table(boards, now=1.0).columns[3]._cells[0].plain == "HEARTBEAT  POWER-ON"
    assert listen_command._heartbeat_table(boards, now=6.0).columns[3]._cells[0].plain == "POWER-ON"  # beat gone
    assert listen_command._heartbeat_table(boards, now=11.0).columns[3]._cells[0].plain == ""


def test_message_holds_beat_system_and_mode_together() -> None:
    from trt.transport.frame_reader import EVENT_MODE_VALUE

    boards = {}
    listen_command._update_board_status(boards, ReceivedFrame(201, 1, EVENT_HEARTBEAT, 0x02, bytes([0, 8])), 0.0, "COM9")
    listen_command._update_board_status(
        boards, ReceivedFrame(201, 1, EVENT_MODE_VALUE, 0x02, bytes([1, 0, 0x0D, 0x53])), 0.1, "COM9"
    )
    message = listen_command._heartbeat_table(boards, now=0.2).columns[3]._cells[0]
    assert message.plain == "HEARTBEAT  POWER-ON  A0=3411"
    assert _styles(message) == {"HEARTBEAT": "bright_red", "POWER-ON": "bright_yellow", "A0=3411": "bright_cyan"}

    later = listen_command._heartbeat_table(boards, now=1.5).columns[3]._cells[0]
    assert _styles(later) == {"HEARTBEAT": "dark_red", "POWER-ON": "yellow", "A0=3411": "cyan"}
    faded = listen_command._heartbeat_table(boards, now=4.0).columns[3]._cells[0]
    assert _styles(faded) == {"HEARTBEAT": "grey30", "POWER-ON": "grey30", "A0=3411": "grey30"}
    gone = listen_command._heartbeat_table(boards, now=6.0).columns[3]._cells[0]
    assert gone.plain == "POWER-ON"  # beat and value gone after 5 s; the system message stays 10 s
    assert listen_command._heartbeat_table(boards, now=10.5).columns[3]._cells[0].plain == ""


def test_a_chained_board_shows_the_same_message_as_a_board_on_its_own_port() -> None:
    from trt.transport.frame_reader import EVENT_MODE_VALUE

    boards = {}
    for board_id, port in ((201, "COM9"), (202, "COM9")):  # 202: BEAT and A0 sent by its master 201
        listen_command._update_board_status(boards, ReceivedFrame(board_id, 5, EVENT_HEARTBEAT, 0x02, bytes([0, 8])), 0.0, port)
        listen_command._update_board_status(
            boards, ReceivedFrame(board_id, 5, EVENT_MODE_VALUE, 0x02, bytes([1, 0, 0x0D, 0x53])), 0.0, port
        )
    table = listen_command._heartbeat_table(boards, now=1.0)
    assert table.columns[1]._cells == ["COM9", "I2C 0x10"]
    assert [cell.plain for cell in table.columns[3]._cells] == ["HEARTBEAT  A0=3411", "BEAT  A0=3411"]
