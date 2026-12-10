"""Firmware flashing: `trt flash stm32` installs Base Mode; `--upgrade` adds the HWID-matching mode.

Flash            Install Base Mode (mode_0000_base): manufacturing, first programming, recovery.
Flash + Upgrade  Install Base Mode, read the HWID, then install and verify the matching mode.
Update           `trt board update <address>`: select the mode from the HWID of a running board.

Before programming the target board is read over the TRT serial link (when it answers) and its HWID,
installed mode and the outcome are shown. Nothing is blocked: Base Mode is safe on any hardware.
"""

from __future__ import annotations

import re
import shutil
import subprocess
import sys
from pathlib import Path

import typer
from rich.console import Console
from rich.markup import escape
from rich.table import Table

from trt.commands.build import (
    BOARDS,
    DEFAULT_BOARD,
    board_option,
    ensure_built,
    ensure_stm32_tools,
    list_arduino_modes,
    list_modes,
    mode_for_hwid,
    resolve_arduino_core,
    resolve_cubeide_dir,
    run_checked,
)
from trt.core.modes import HwidMatch, format_hwid, hwid_match, mode_id
from trt.services.board_summary import BoardSummary
from trt.services.flash_service import BASE_MODE, AmbiguousTargetError, find_target, wait_for_target

console = Console()
app = typer.Typer(help="Flash firmware to supported boards", no_args_is_help=True)

_STYLE = {
    HwidMatch.MATCH: "bold green",
    HwidMatch.MISMATCH: "bold red",
    HwidMatch.NO_HWID: "yellow",
    HwidMatch.NO_MODE: "yellow",
}


@app.command(
    "stm32",
    help=(
        "Flash an STM32 board over ST-LINK. Without a mode: install Base Mode (mode_0000_base), the "
        "manufacturing, first-programming and recovery image. --upgrade: install Base Mode, read the HWID, "
        "then install and verify the matching mode. With a mode name: install that mode (development). "
        "Builds the image first when it is missing or older than its sources."
    ),
)
def flash_stm32(
    program: str | None = typer.Argument(
        None, metavar="[MODE]", help="Mode to install, e.g. mode_0002_analog (default: mode_0000_base)"
    ),
    upgrade: bool = typer.Option(
        False, "--upgrade", help="After Base Mode, install and verify the mode that matches the board's HWID"
    ),
    port: str | None = typer.Option(
        None, "--port", "-p", help="Serial port of the board (ST-LINK virtual COM port), e.g. COM9"
    ),
    project_dir: Path | None = typer.Option(
        None,
        "--project-dir",
        help="Path to the TRT-stm32 directory (or the CubeIDE project; the PlatformIO project with --platformio)",
        exists=True,
        file_okay=False,
        dir_okay=True,
        readable=True,
    ),
    platformio: bool = typer.Option(
        False, "--platformio", help="Build and upload the legacy PlatformIO project instead"
    ),
    board: str | None = typer.Option(
        None,
        "--board",
        callback=board_option,
        help=f"Target board: {', '.join(BOARDS)}. Default: detected from the ST-LINK target, else {DEFAULT_BOARD}",
    ),
) -> None:
    if platformio:
        if program or upgrade:
            raise typer.BadParameter("--platformio cannot be combined with a mode or --upgrade.")
        _flash_platformio(port, project_dir)
        return
    if program and upgrade:
        raise typer.BadParameter("--upgrade always starts from Base Mode; do not give a mode name.")

    cube_dir = resolve_cubeide_dir(project_dir)
    selected = program or BASE_MODE
    available = list_modes(cube_dir)
    if selected not in available:
        raise typer.BadParameter(f"Unknown mode '{selected}'. Available: {', '.join(available) or 'none'}.")

    board = board or _detect_board()
    before = _locate(port)
    target_port = before.port if before else port
    _print_target(before, selected, cube_dir if upgrade else None, board)

    _install(cube_dir, selected, board)
    after = _after_flash(target_port, selected)
    if not upgrade:
        _print_next_step(after)
        console.print()
        return
    _upgrade(cube_dir, after, target_port, board)


@app.command(
    "arduino",
    help="Upload a previously built Arduino mode with PlatformIO (default: mode_0000_base).",
)
def flash_arduino(
    board: str = typer.Argument(..., metavar="BOARD", help="PlatformIO board ID, e.g. uno"),
    program: str = typer.Argument(
        "mode_0000_base", metavar="[MODE]", help="Mode to upload (default: mode_0000_base)"
    ),
    port: str | None = typer.Option(None, "--port", "-p", help="Serial upload port"),
    project_dir: Path | None = typer.Option(
        None,
        "--project-dir",
        help="Path to the TRT-core repository",
        exists=True,
        file_okay=False,
        dir_okay=True,
        readable=True,
    ),
) -> None:
    core_dir = resolve_arduino_core(project_dir)
    available = list_arduino_modes(core_dir)
    if program not in available:
        raise typer.BadParameter(f"Unknown Arduino mode '{program}'. Available: {', '.join(available) or 'none'}.")

    command = [
        sys.executable,
        str(core_dir / "tools" / "upload.py"),
        "--mode",
        program,
        "--board",
        board,
        "--upload-existing",
    ]
    if port:
        command.extend(("--port", port))
    console.print(f"  [cyan]Building and uploading[/cyan] {program} to {board}")
    run_checked(command, "Arduino build/upload failed")
    console.print(f"\n  [bold green]{program} uploaded successfully.[/bold green]\n")


def _locate(port: str | None) -> BoardSummary | None:
    try:
        return find_target(port)
    except AmbiguousTargetError as error:
        console.print(f"\n  [red]{error}.[/red]\n")
        raise typer.Exit(1) from error


def _install(cube_dir: Path, mode: str, board: str = DEFAULT_BOARD) -> None:
    elf = ensure_built(cube_dir, mode, board)
    flash_stm32_elf(elf, mode)


def _after_flash(port: str | None, mode: str) -> BoardSummary | None:
    """Wait for the reboot and show what the board reports now."""
    console.print("  [cyan]Waiting for the board to start...[/cyan]")
    after = wait_for_target(port)
    if after is None:
        console.print(
            f"  [yellow]{mode} is flashed, but no TRT board answered on the serial link.[/yellow] "
            "Check the USB cable / port (trt discover)."
        )
        return None
    console.print(_status_table(after))
    return after


def _upgrade(cube_dir: Path, after: BoardSummary | None, port: str | None, board: str = DEFAULT_BOARD) -> None:
    if after is None or after.hwid_read is None:
        console.print("\n  [red]Upgrade stopped: the board did not report its HWID after Base Mode was flashed.[/red]\n")
        raise typer.Exit(1)
    try:
        required = mode_for_hwid(cube_dir, after.hwid_read)
    except ValueError as error:
        console.print(f"\n  [red]{error}[/red]\n")
        raise typer.Exit(1) from error
    if required is None:
        console.print(
            f"\n  [yellow]No mode for HWID {format_hwid(after.hwid_read)}: the board stays in Base Mode.[/yellow] "
            "Check the daughter board (trt list-modes stm32).\n"
        )
        raise typer.Exit(1)
    if required == BASE_MODE:
        console.print(f"\n  [bold green]MATCH[/bold green] - HWID {format_hwid(after.hwid_read)}: Base Mode is the matching mode.\n")
        return

    console.print(f"\n  [cyan]Upgrade:[/cyan] HWID {format_hwid(after.hwid_read)} -> {required}")
    _install(cube_dir, required, board)
    final = _after_flash(port or after.port, required)
    if final is None or final.match is not HwidMatch.MATCH or final.active_mode != required:
        reported = final.active_mode if final else "nothing"
        console.print(f"\n  [red]Verification failed: board reports {reported}, expected {required}.[/red]\n")
        raise typer.Exit(1)
    console.print(f"\n  [bold green]Upgraded and verified:[/bold green] {required} is active.\n")


def _hwid(value: int | None) -> str:
    return "unknown" if value is None else format_hwid(value)


def _print_target(
    before: BoardSummary | None, selected: str, cube_dir: Path | None, board: str = DEFAULT_BOARD
) -> None:
    """Show the target board, the mode to install and what the result will be (information only)."""
    table = Table(show_header=False, box=None, padding=(0, 2))
    table.add_column(style="cyan", no_wrap=True)
    table.add_column()
    detected = before.hwid_read if before else None
    table.add_row("MCU board", BOARDS[board][1])
    if before is None:
        table.add_row("Target board", "[yellow]no TRT board answered[/yellow] (blank chip or no TRT firmware)")
    else:
        table.add_row("Target board", f"{before.board_id}  {escape(before.name)} ({before.family or '?'}, {before.port})")
    table.add_row("Detected HWID", _hwid(detected))
    if before is not None:
        installed = before.active_mode or "none declared"
        table.add_row("Installed mode", f"{installed}  [dim](expects {_hwid(mode_id(before.active_mode))})[/dim]")
    table.add_row("Selected mode", f"{selected}  [dim](expects {_hwid(mode_id(selected))})[/dim]")
    if detected is not None:
        result = hwid_match(detected, mode_id(selected))
        style = _STYLE[result]
        note = " - Base Mode is safe on any hardware" if selected == BASE_MODE and result is not HwidMatch.MATCH else ""
        table.add_row("After flashing", f"[{style}]{result.value}[/{style}][dim]{note}[/dim]")
    if cube_dir is not None:
        then = mode_for_hwid(cube_dir, detected) if detected is not None else None
        table.add_row("Then (--upgrade)", then or "the mode that matches the HWID read after Base Mode")
    console.print()
    console.print(table)
    console.print()


def _status_table(summary: BoardSummary) -> Table:
    table = Table(show_header=False, box=None, padding=(0, 2))
    table.add_column(style="cyan", no_wrap=True)
    table.add_column()
    style = _STYLE[summary.match]
    table.add_row("Board", f"{summary.board_id} ({summary.family or '?'}, {summary.port})")
    table.add_row("Mode", summary.active_mode or "none declared")
    table.add_row(
        "HWID",
        f"{_hwid(summary.hwid_read)} / {_hwid(summary.hwid_expected)}  [{style}]{summary.match.value}[/{style}]"
        "  [dim](read / expected)[/dim]",
    )
    return table


def _print_next_step(after: BoardSummary | None) -> None:
    if after is not None and after.match is HwidMatch.MISMATCH:
        running = "Base Mode is running" if after.active_mode == BASE_MODE else f"{after.active_mode} does not match the HWID"
        console.print(
            f"  {running}. Install the matching mode: [cyan]trt board update {after.board_id}[/cyan] "
            "(or [cyan]trt flash stm32 --upgrade[/cyan])"
        )


def stlink_for_port(port: str) -> str | None:
    """Serial number of the ST-LINK whose virtual COM port is `port`, or None.

    An on-board ST-LINK reports its own serial number on its virtual COM port, so the probe that
    programs a board is the one behind that board's serial port: with several boards connected,
    detection and flashing then reach this board, not whichever probe STM32_Programmer_CLI finds first.
    None (port not found, no serial number, or no such probe listed) keeps the plain `port=SWD`.
    """
    from serial.tools import list_ports

    serial = next((info.serial_number for info in list_ports.comports() if info.device == port), None)
    programmer = shutil.which("STM32_Programmer_CLI")
    if not serial or programmer is None:
        return None
    try:
        probes = subprocess.check_output([programmer, "-l", "st-link"], stderr=subprocess.STDOUT, text=True, timeout=30)
    except (OSError, subprocess.SubprocessError):
        return None
    return serial if serial.upper() in probes.upper() else None


def _swd(serial: str | None) -> list[str]:
    """STM32_Programmer_CLI connection: the first probe, or the probe with this serial number."""
    return ["-c", "port=SWD"] if serial is None else ["-c", "port=SWD", f"sn={serial}"]


def _detect_board(serial: str | None = None) -> str:
    """Board name from the DEV_ID the ST-LINK reads from the target (L073 0x447, L476 0x415).

    Falls back to the default board when nothing can be read (no programmer, no probe): the flash step that
    follows then reports the real problem. A chip that is neither supported board is refused.
    """
    ensure_stm32_tools(("STM32_Programmer_CLI",))
    programmer = shutil.which("STM32_Programmer_CLI")
    if programmer is None:
        return DEFAULT_BOARD
    try:
        output = subprocess.check_output(
            [programmer, *_swd(serial)], stderr=subprocess.STDOUT, text=True, timeout=30
        )
    except (OSError, subprocess.SubprocessError):
        return DEFAULT_BOARD
    match = re.search(r"Device ID\s*:\s*0x([0-9A-Fa-f]+)", output)
    if match is None:
        return DEFAULT_BOARD
    device_id = int(match.group(1), 16)
    for name, (known_id, label) in BOARDS.items():
        if known_id == device_id:
            console.print(f"  [cyan]Detected[/cyan] {label} over ST-LINK")
            return name
    console.print(
        f"\n  [red]Unsupported STM32 (device ID 0x{device_id:03X}).[/red] "
        f"Supported boards: {', '.join(BOARDS)}.\n"
    )
    raise typer.Exit(1)


def flash_stm32_elf(elf: Path, name: str, serial: str | None = None) -> None:
    """Flash an .elf over SWD, verify it and reset the board (-rst) so the new image starts."""
    ensure_stm32_tools(("STM32_Programmer_CLI",))
    programmer = shutil.which("STM32_Programmer_CLI")
    if programmer is None:
        console.print(
            "\n  [red]STM32_Programmer_CLI not found on PATH.[/red] "
            "Install STM32CubeProgrammer and add it to PATH "
            f"(or flash {elf} with STM32CubeIDE).\n"
        )
        raise typer.Exit(1)

    console.print(f"  [cyan]Flashing[/cyan] {name}: {elf}")
    run_checked([programmer, *_swd(serial), "-w", str(elf), "-v", "-rst"], "Flashing failed")
    console.print(f"\n  [bold green]{name} flashed successfully.[/bold green]")


def _flash_platformio(port: str | None, project_dir: Path | None) -> None:
    directory = _resolve_platformio_dir(project_dir)
    command = [sys.executable, "-m", "platformio", "run", "-d", str(directory), "-t", "upload"]
    if port:
        command.extend(["--upload-port", port])

    console.print(f"  [cyan]Uploading STM32 firmware from[/cyan] {directory}")
    try:
        result = subprocess.run(command, check=False)
    except OSError as error:
        console.print(f"\n  [red]Could not start PlatformIO:[/red] {error}\n")
        raise typer.Exit(1) from error

    if result.returncode:
        console.print(f"\n  [red]PlatformIO upload failed with exit code {result.returncode}.[/red]\n")
        raise typer.Exit(result.returncode)
    console.print("\n  [bold green]STM32 firmware uploaded successfully.[/bold green]\n")


def _resolve_platformio_dir(project_dir: Path | None) -> Path:
    if project_dir is not None:
        candidates = [project_dir.resolve()]
    else:
        roots = [Path.cwd(), Path(__file__).resolve().parents[4]]
        candidates = []
        for root in roots:
            candidates.extend((root / "TRT-stm32", root / "TRT-core" / "TRT-stm32"))

    for candidate in candidates:
        if (candidate / "platformio.ini").is_file():
            return candidate

    raise typer.BadParameter(
        "Could not locate TRT-stm32/platformio.ini. Use --project-dir to specify the PlatformIO project."
    )
