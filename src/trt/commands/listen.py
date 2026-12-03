"""Listen command - show live heartbeat status for connected TRT boards."""

from __future__ import annotations

import threading
import time
from dataclasses import dataclass

import typer
from rich.console import Console
from rich.live import Live
from rich.table import Table
from rich.text import Text

from trt.commands.console_io import discard_stdout, stdout_closed
from trt.core.modes import format_hwid
from trt.services.listen_service import ListenService, describe_frame
from trt.transport.frame_reader import EVENT_CHAIN_LINK, EVENT_HEARTBEAT, ReceivedFrame

console = Console()
_BOARD_TIMEOUT_S = 5.0
_PULSE_BRIGHT_S = 0.25


@dataclass
class BoardHeartbeat:
    transport: str = "-"  # serial port the frames arrive on (COM9); chained boards will show I2C
    hwid: str = "----"
    message: str = ""
    last_seen: float = 0.0
    last_heartbeat: float = 0.0
    last_heartbeat_sequence: int | None = None


# One row per board *and* port: two boards that both report 201 (e.g. two unchained STM32 boards) must
# stay two rows, not overwrite each other.
BoardKey = tuple[int, str]


def _heartbeat_table(boards: dict[BoardKey, BoardHeartbeat], now: float) -> Table:
    table = Table(title="TRT heartbeat monitor")
    table.add_column("Board", width=5, min_width=5, max_width=5, no_wrap=True)
    table.add_column("Transport", width=9, min_width=9, max_width=12, no_wrap=True, overflow="ellipsis")
    table.add_column("HWID", width=4, min_width=4, max_width=4, no_wrap=True)
    table.add_column("Message", width=18, min_width=18, max_width=18, no_wrap=True)
    for (board_id, _port), status in sorted(boards.items()):
        color = "bright_red" if now - status.last_heartbeat < _PULSE_BRIGHT_S else "dark_red"
        table.add_row(str(board_id), status.transport, status.hwid, Text(status.message, style=color))
    return table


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
        status.transport = port
    if frame.is_event and frame.command == EVENT_CHAIN_LINK:
        status.last_seen = now  # I2C diagnostics: shown by `trt listen-verbose`, not in the table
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
            status.message = "HEARTBEAT POWER-ON"
        elif hwid_changed:
            status.message = "HWID CHANGED"
        else:
            status.message = "HEARTBEAT"
        status.last_heartbeat_sequence = frame.sequence_id
        status.last_heartbeat = now
    else:
        status.message = describe_frame(frame)
    status.last_seen = now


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
    if not service.ports:
        console.print("\n  [yellow]No serial ports found.[/yellow]\n")
        raise typer.Exit(1)

    boards: dict[BoardKey, BoardHeartbeat] = {}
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

    def listen_worker() -> None:
        try:
            opened_ports.append(service.listen(on_frame, stop, board_id=wanted, on_error=on_error))
        except (OSError, RuntimeError, ValueError) as error:
            worker_errors.append(error)
        finally:
            worker_done.set()

    target = f"board {wanted}" if wanted is not None else "all boards"
    console.print(f"\n  Listening to {target} on {', '.join(service.ports)}  [dim](Ctrl+C to stop)[/dim]\n")

    worker = threading.Thread(target=listen_worker, daemon=True)
    worker.start()
    try:
        with Live(_heartbeat_table(boards, time.monotonic()), console=console, refresh_per_second=10) as live:
            while not worker_done.wait(0.1):
                with lock:
                    _remove_stale_boards(boards, time.monotonic())
                    live.update(_heartbeat_table(boards, time.monotonic()), refresh=True)
            worker.join()
            with lock:
                _remove_stale_boards(boards, time.monotonic())
                live.update(_heartbeat_table(boards, time.monotonic()), refresh=True)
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
    if opened_ports and opened_ports[0] == 0:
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
    if not service.ports:
        console.print("\n  [yellow]No serial ports found.[/yellow]\n")
        raise typer.Exit(1)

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

    target = f"board {wanted}" if wanted is not None else "all boards"
    typer.echo(f"Listening to {target} on {', '.join(service.ports)} (Ctrl+C to stop)")
    typer.echo(f"{'time [s]':>9}  {'port':<6} {'board':>5}  {'seq':<6} frame")
    try:
        opened = service.listen(on_frame, stop, board_id=wanted, on_error=on_error)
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
    if opened == 0:
        console.print("  [red]Could not open any serial port.[/red]\n")
        raise typer.Exit(1)
