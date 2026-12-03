"""Listen command - show live heartbeat status for connected TRT boards."""

from __future__ import annotations

import threading
import time
from dataclasses import dataclass, field

import typer
from rich.console import Console
from rich.live import Live
from rich.table import Table
from rich.text import Text

from trt.commands.console_io import discard_stdout, stdout_closed
from trt.core.modes import format_hwid
from trt.core.node import CHAIN_LINK_I2C_ADDRESS, is_chained_address
from trt.services.listen_service import ListenService, decode_mode_value, describe_frame, pulse_word
from trt.transport.frame_reader import (
    EVENT_CHAIN_LINK,
    EVENT_HEARTBEAT,
    EVENT_MODE_VALUE,
    ReceivedFrame,
)

console = Console()
_BOARD_TIMEOUT_S = 5.0
_PULSE_BRIGHT_S = 0.25
# No (heart)beat for this long (about two missed beats): the message fades from dark red to dark grey.
_FADE_S = 2.5
# How long a system message (POWER-ON, HWID CHANGED, ...) stays in its column.
_SYSTEM_HOLD_S = 10.0


@dataclass
class BoardHeartbeat:
    transport: str = "-"  # serial port the frames arrive on (COM9); a chained board: its I2C address
    hwid: str = "----"
    beat: str = ""  # HEARTBEAT (the board itself) or BEAT (a chained board, reported by its master)
    system: str = ""  # latest system message: POWER-ON, HWID CHANGED, other events
    system_at: float = 0.0
    mode_values: dict[str, int] = field(default_factory=dict)  # raw values the mode sends: {"A0": 2048}
    mode_at: float = 0.0
    last_seen: float = 0.0
    last_heartbeat: float = 0.0
    last_heartbeat_sequence: int | None = None


# One row per board *and* port: two boards that both report 201 (e.g. two unchained STM32 boards) must
# stay two rows, not overwrite each other.
BoardKey = tuple[int, str]


def _heartbeat_table(
    boards: dict[BoardKey, BoardHeartbeat], now: float, ports: list[str] | None = None
) -> Table:
    caption = None
    if ports is not None:
        caption = f"open: {', '.join(sorted(ports))}" if ports else "waiting for a board (no serial port open)"
    table = Table(title="TRT heartbeat monitor", caption=caption)
    table.add_column("Board", width=5, min_width=5, max_width=5, no_wrap=True)
    table.add_column("Transport", width=9, min_width=9, max_width=12, no_wrap=True, overflow="ellipsis")
    table.add_column("HWID", width=4, min_width=4, max_width=4, no_wrap=True)
    table.add_column("Message", width=40, min_width=18, max_width=48, no_wrap=True, overflow="ellipsis")
    for (board_id, _port), status in sorted(boards.items()):
        table.add_row(str(board_id), status.transport, status.hwid, _message(status, now))
    return table


def _message(status: BoardHeartbeat, now: float) -> Text:
    """One Message cell: beat (HEARTBEAT / BEAT), system message (POWER-ON, HWID CHANGED, ...) and the raw
    values the mode sends (A0=3411), separated by two spaces. Every part follows the same life: bright when
    it arrives, its colour while it keeps coming, dark grey once it stops (2.5 s), then it disappears."""
    mode = " ".join(f"{name}={value}" for name, value in sorted(status.mode_values.items()))
    parts = (
        (status.beat, now - status.last_heartbeat, "bright_red", "dark_red", _BOARD_TIMEOUT_S),
        (status.system, now - status.system_at, "bright_yellow", "yellow", _SYSTEM_HOLD_S),
        (mode, now - status.mode_at, "bright_cyan", "cyan", _BOARD_TIMEOUT_S),
    )
    message = Text()
    for text, age, bright, normal, gone_after in parts:
        style = _part_style(age, bright, normal, gone_after)
        if text and style is not None:
            if message.plain:
                message.append("  ")
            message.append(text, style=style)
    return message


def _part_style(age: float, bright: str, normal: str, gone_after: float) -> str | None:
    """Colour of one Message part ``age`` seconds after it last arrived; None once it has disappeared."""
    if age >= gone_after:
        return None
    if age < _PULSE_BRIGHT_S:
        return bright
    return normal if age < _FADE_S else "grey30"


def _pulse_color(silence_s: float) -> str:
    """Colour of the beat: bright red right after a (heart)beat, then dark red; dark grey after about two
    missed beats."""
    return _part_style(silence_s, "bright_red", "dark_red", float("inf")) or "grey30"


def _remove_stale_boards(boards: dict[BoardKey, BoardHeartbeat], now: float) -> None:
    stale = [key for key, status in boards.items() if now - status.last_seen >= _BOARD_TIMEOUT_S]
    for key in stale:
        del boards[key]


def _update_board_status(
    boards: dict[BoardKey, BoardHeartbeat], frame: ReceivedFrame, now: float, port: str | None = None
) -> None:
    key = (frame.board_id, port or "-")
    status = boards.get(key)
    if status is None:
        status = BoardHeartbeat()
        boards[key] = status
    if port:
        # A chained board (202) is heard through its master's port, but it is reached over I2C: show its
        # I2C address. Its BEAT is sent by the master each time it answers over I2C.
        chained = is_chained_address(frame.board_id)
        status.transport = f"I2C 0x{CHAIN_LINK_I2C_ADDRESS:02X}" if chained else port
    if frame.is_event and frame.command == EVENT_CHAIN_LINK:
        status.last_seen = now  # I2C diagnostics: shown by `trt listen-verbose`, not in the table
        return
    if frame.is_event and frame.command == EVENT_MODE_VALUE:
        value = decode_mode_value(frame.payload)
        if value is not None:
            status.mode_values[value[0]] = value[1]  # raw, as the board sent it
            status.mode_at = now
        status.last_seen = now
        return

    is_heartbeat = frame.is_event and frame.command == EVENT_HEARTBEAT
    if is_heartbeat:
        hwid_changed = False
        if len(frame.payload) >= 2:
            hwid = format_hwid(int.from_bytes(frame.payload[:2], byteorder="big"))
            # The firmware re-reads the HWID while running and sends a heartbeat at once on a change.
            hwid_changed = status.hwid != format_hwid(None) and hwid != status.hwid
            status.hwid = hwid
        # HeartbeatService starts its sequence at 1 on firmware boot.
        is_power_on = frame.sequence_id == 1 and status.last_heartbeat_sequence not in (0, 1)
        if is_power_on:
            _system(status, "POWER-ON", now)
        elif hwid_changed:
            _system(status, "HWID CHANGED", now)
        status.beat = pulse_word(frame.board_id)
        status.last_heartbeat_sequence = frame.sequence_id
        status.last_heartbeat = now
    else:
        _system(status, describe_frame(frame), now)
    status.last_seen = now


def _system(status: BoardHeartbeat, message: str, now: float) -> None:
    status.system = message
    status.system_at = now


def run_listen(board_id: str | None = None) -> None:
    """Show one live row per board until Ctrl+C."""
    wanted: int | None = None
    if board_id is not None:
        try:
            wanted = int(board_id, 0)
        except ValueError:
            console.print(f"\n  [red]Listening needs a numeric board address, got {board_id!r}.[/red]\n")
            raise typer.Exit(1) from None

    service = ListenService()
    following = getattr(service, "follow", False)

    boards: dict[BoardKey, BoardHeartbeat] = {}
    open_ports: list[str] = []
    errors: list[tuple[str, Exception]] = []
    lock = threading.Lock()
    stop = threading.Event()
    worker_done = threading.Event()
    opened_ports: list[int] = []
    worker_errors: list[Exception] = []

    def on_frame(port: str, frame: ReceivedFrame) -> None:
        now = time.monotonic()
        with lock:
            _update_board_status(boards, frame, now, port)

    def on_error(port: str, error: Exception) -> None:
        with lock:
            errors.append((port, error))

    def on_port(port: str, is_open: bool) -> None:
        with lock:
            if is_open and port not in open_ports:
                open_ports.append(port)
            elif not is_open and port in open_ports:
                open_ports.remove(port)  # unplugged: its rows fade and leave the table on their own

    def listen_worker() -> None:
        try:
            opened_ports.append(
                service.listen(on_frame, stop, board_id=wanted, on_error=on_error, on_port=on_port)
            )
        except (OSError, RuntimeError, ValueError) as error:
            worker_errors.append(error)
        finally:
            worker_done.set()

    target = f"board {wanted}" if wanted is not None else "all boards"
    where = "every serial port (boards plugged in later are picked up)" if following else ", ".join(service.ports)
    console.print(f"\n  Listening to {target} on {where}  [dim](Ctrl+C to stop)[/dim]\n")

    def table() -> Table:
        return _heartbeat_table(boards, time.monotonic(), open_ports if following else None)

    worker = threading.Thread(target=listen_worker, daemon=True)
    worker.start()
    try:
        with Live(table(), console=console, refresh_per_second=10) as live:
            while not worker_done.wait(0.1):
                with lock:
                    _remove_stale_boards(boards, time.monotonic())
                    live.update(table(), refresh=True)
            worker.join()
            with lock:
                _remove_stale_boards(boards, time.monotonic())
                live.update(table(), refresh=True)
    except KeyboardInterrupt:
        stop.set()
        worker.join(timeout=1.0)
        console.print("\n  Stopped.\n")
        return
    except OSError:
        if not stdout_closed():
            raise
        stop.set()
        worker.join(timeout=1.0)
        discard_stdout()
        raise typer.Exit(0) from None
    finally:
        stop.set()
        worker.join(timeout=1.0)

    if worker_errors:
        raise RuntimeError(f"Heartbeat listener failed: {worker_errors[0]}") from worker_errors[0]
    for port, error in errors:
        console.print(f"  [dim]{port}: {error}[/dim]")
    if not following and opened_ports and opened_ports[0] == 0:
        console.print("  [red]Could not open any serial port.[/red]\n")
        raise typer.Exit(1)


def _parse_board_filter(board_id: str | None) -> int | None:
    if board_id is None:
        return None
    try:
        return int(board_id, 0)
    except ValueError:
        console.print(f"\n  [red]Listening needs a numeric board address, got {board_id!r}.[/red]\n")
        raise typer.Exit(1) from None


def format_verbose_line(elapsed_s: float, port: str, frame: ReceivedFrame) -> str:
    """One plain line per frame: time since start, port, board address, sequence, decoded frame."""
    return f"{elapsed_s:9.3f}  {port:<6} {frame.board_id:>5}  #{frame.sequence_id:<5} {describe_frame(frame)}"


def run_listen_verbose(board_id: str | None = None) -> None:
    """Print every frame from every board as one line (no table) until Ctrl+C. Includes the I2C
    chain-link diagnostics (CHAIN_LINK events) the firmware reports for each frame on the link."""
    wanted = _parse_board_filter(board_id)
    service = ListenService()
    following = getattr(service, "follow", False)

    lock = threading.Lock()
    stop = threading.Event()
    start = time.monotonic()

    def emit(line: str) -> None:
        with lock:
            typer.echo(line)

    def on_frame(port: str, frame: ReceivedFrame) -> None:
        emit(format_verbose_line(time.monotonic() - start, port, frame))

    def on_error(port: str, error: Exception) -> None:
        emit(f"{time.monotonic() - start:9.3f}  {port:<6}  ERROR  {error}")

    def on_port(port: str, is_open: bool) -> None:
        state = "opened" if is_open else "closed (disconnected)"
        emit(f"{time.monotonic() - start:9.3f}  {port:<6}  ---    port {state}")

    target = f"board {wanted}" if wanted is not None else "all boards"
    where = "every serial port (boards plugged in later are picked up)" if following else ", ".join(service.ports)
    typer.echo(f"Listening to {target} on {where} (Ctrl+C to stop)")
    typer.echo(f"{'time [s]':>9}  {'port':<6} {'board':>5}  {'seq':<6} frame")
    try:
        opened = service.listen(on_frame, stop, board_id=wanted, on_error=on_error, on_port=on_port)
    except KeyboardInterrupt:
        stop.set()
        typer.echo("Stopped.")
        return
    except OSError:
        if not stdout_closed():
            raise
        stop.set()
        discard_stdout()
        raise typer.Exit(0) from None
    if not following and opened == 0:
        console.print("  [red]Could not open any serial port.[/red]\n")
        raise typer.Exit(1)
