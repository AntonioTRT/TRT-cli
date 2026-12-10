"""`trt help` - the full TRT reference: concepts, status, workflow, heartbeat and commands.

Plain ASCII on purpose: Windows consoles without UTF-8 print non-ASCII punctuation as '?'.
"""

from typing import Any

import typer
import typer.main
from rich.console import Console
from rich.markup import escape
from rich.padding import Padding
from rich.table import Table

from trt.commands.build import list_modes, mode_description, resolve_cubeide_dir
from trt.commands.quickstart import WORKFLOW
from trt.core.modes import format_hwid, mode_id

console = Console()

_INDENT = (0, 0, 0, 2)


def _section(title: str) -> None:
    console.print()
    console.print(f"[bold cyan]{title}[/bold cyan]")
    console.print("[dim]" + "-" * len(title) + "[/dim]")


def _text(text: str) -> None:
    console.print(Padding(text, _INDENT), highlight=False)


def _rows(rows: list[tuple[str, str]], key_style: str = "cyan") -> None:
    table = Table(show_header=False, box=None, padding=(0, 2), pad_edge=False)
    table.add_column(style=key_style, no_wrap=True)
    table.add_column()
    for key, value in rows:
        table.add_row(escape(key), value)  # keys are literal: [mode] is not markup
    console.print(Padding(table, _INDENT), highlight=False)


def show_help() -> None:
    console.print()
    console.print("[bold cyan]TRT - Tool Runtime Terminal[/bold cyan]")
    _text(
        "Discover TRT boards, check that the mode matches the connected hardware,\n"
        "update it, and monitor the board. Workflow:\n"
        f"[bold]{WORKFLOW}[/bold]"
    )
    _text(
        "Only the available modes, their HWIDs and the board commands (with options\n"
        "such as update --force): [cyan]trt help boards[/cyan]"
    )

    _section("Concepts")
    _text("[bold]Board Address[/bold]  How TRT talks to a board: the number in every command.")
    _text("  Examples: 101, 201, 301.  Used as [cyan]trt board info <address>[/cyan].")
    _text("  Shown by [cyan]trt boards[/cyan]. It is NOT a hardware identifier.")
    console.print()
    _text("[bold]Board ID[/bold]  Identifies the carrier board, to select its board profile.")
    _text("  Not implemented yet (planned: ADC resistor-divider identification).")
    _text("  Today the carrier shows as name, type and revision in [cyan]trt board info[/cyan].")
    console.print()
    _text("[bold]HWID[/bold]  Identifies the daughter board connected to the carrier, read from")
    _text("  the ID pins at boot. It decides which mode the board needs.")
    _text("  Shown as the pin pattern D6 D5 D4 D3 (VCC = 1, GND or open = 0).")
    console.print()
    _text("[bold]Mode[/bold]  What the firmware does with the daughter board: mode_<ID>_<name>.")
    _text("  The mode ID is the HWID it is written for, the same on every platform:")
    _rows(
        [
            ("  HWID 0000", "mode_0000_base         Base Mode: no daughter board"),
            ("  HWID 0010", "mode_0002_analog       Analog"),
            ("  HWID 0011", "mode_0003_keypad       Keypad"),
            ("  HWID 0100", "mode_0004_encoder      Encoder"),
            ("  HWID 0101", "mode_0005_display_i2c  Display (I2C, OLED)"),
            ("  HWID 0110", "mode_0006_display_spi  Display (SPI, TFT)"),
            ("  HWID 0111", "mode_0007_led          LED (rings, strips)"),
            ("  HWID 1100", "mode_0012_blink        Blink / test (never production)"),
        ]
    )
    _text("  Reserved: 0001 self-describing module, 1110 factory test, 1111 fault.")
    _text("  Base Mode is the recovery / maintenance runtime (TRT-Core, discovery,")
    _text("  information, HWID, update, heartbeat). Every firmware image contains it.")
    console.print()
    _text("Address  != Board ID  how to reach the board  vs  which carrier it is")
    _text("Board ID != HWID      the carrier             vs  the daughter board")
    _text("HWID     != Mode      the connected hardware  vs  the installed firmware")

    _section("Reading the board status")
    _text("[cyan]trt boards[/cyan] and [cyan]trt board info[/cyan] show, for every board:")
    _rows(
        [
            ("HWID", "read from the hardware / expected by the installed mode"),
            ("Status", "[bold green]MATCH[/bold green] mode fits the hardware, nothing to do"),
            ("", "[bold red]MISMATCH[/bold red] mode is for other hardware: run trt board update"),
            ("", "[yellow]NO HWID[/yellow] firmware too old to read the HWID: run trt board update"),
            ("", "[yellow]NO MODE[/yellow] firmware declares no mode_<ID>_* mode"),
        ]
    )
    console.print()
    _text("Example MATCH                      Example MISMATCH")
    _text("  HWID read      0010                HWID read      0010")
    _text("  HWID expected  0010                HWID expected  0000")
    _text("  Status         [bold green]MATCH[/bold green]               Status         [bold red]MISMATCH[/bold red]")
    _text("  analog board + analog mode         analog board + base mode: update!")
    console.print()
    _text("[cyan]trt boards[/cyan] shows it as  [bold]0010 / 0010  MATCH[/bold]  or  [bold]0010 / 0000  MISMATCH[/bold]")

    _section("Typical workflow")
    _rows(
        [
            ("1. trt discover", "find the boards on the serial ports"),
            ("2. trt boards", "address, mode, HWID, status"),
            ("3. trt board info 201", "check one board in detail"),
            ("4. trt board hwid 201", "which daughter board is connected"),
            ("5. trt board mode 201", "which mode is installed"),
            ("6. trt board update 201", "if MISMATCH: build, flash, reboot, verify"),
            ("7. trt boards", "confirm the board now shows MATCH"),
            ("8. trt listen", "monitor the running board (Ctrl+C)"),
        ]
    )
    _text("[dim]trt board update 201 --check only reports: exit 0 = MATCH, 1 = MISMATCH.[/dim]")

    _section("Installing firmware")
    _rows(
        [
            ("Flash", "trt flash stm32"),
            ("", "Install Base Mode (mode_0000_base) over ST-LINK. First"),
            ("", "programming, manufacturing, recovery: safe on any HWID."),
            ("Update", "trt board update <address>"),
            ("", "Running board: read its HWID, install the matching mode."),
            ("Flash + Upgrade", "trt flash stm32 --upgrade"),
            ("", "Install Base Mode, read the HWID, then install and verify"),
            ("", "the matching mode. Quickest path for a development board."),
            ("Flash mode", escape("trt flash stm32 [mode]")),
            ("", "Install one named STM32 mode (development)."),
        ]
    )
    _rows(
        [
            ("Arduino build", "trt build arduino mode_0000_base"),
            ("", "Step 1: build the Arduino Base Mode (no upload)."),
            ("Arduino flash", "trt flash arduino uno mode_0000_base --port COM6"),
            ("", "Step 2: upload that build. It does not rebuild: run step 1"),
            ("", "after every code change. Give --port when several boards are"),
            ("", "connected; stop trt listen first (it holds the port)."),
            ("", "Arduino board update is not implemented."),
        ]
    )
    _text("Before flashing, trt shows the detected HWID, the selected mode and")
    _text("whether they will MATCH; afterwards it reads the board back. Nothing is")
    _text("blocked: a MISMATCH is reported, and Base Mode is always a safe state.")

    _section("Heartbeat")
    _text("Every running TRT board sends a HEARTBEAT about once per second.")
    _text("A heartbeat confirms that:")
    _text("  - the firmware is running (the board is powered and not stuck),")
    _text("  - TRT-Core is running (its main loop is being polled),")
    _text("  - the board-to-PC link works (USB/serial port and baud rate).")
    _rows(
        [
            ("trt listen", "print heartbeats and events from all boards"),
            ("trt board listen <address>", "print them from one board"),
            ("trt listen-verbose", "every frame as one plain line, incl. I2C chain traffic"),
        ]
    )
    _text("Output: a table, one row per board. Message: [bold]HEARTBEAT[/bold] (flashes red once per")
    _text("second), system messages (POWER-ON, HWID CHANGED), raw values the mode sends (A0=3409).")
    _text("Use it after flashing or rewiring: a row that turns grey and disappears")
    _text("means the board stopped or was unplugged. It keeps running without boards")
    _text("and picks up boards plugged in later.")
    _text("A board chained over I2C behind a master (e.g. 202) shows [bold]BEAT[/bold], Transport")
    _text("[bold]I2C 0x10[/bold]: the master checks it once per second and reports each answer.")
    _text("Heartbeats only prove the board -> PC direction. If they arrive but commands")
    _text("time out, the board is not receiving: reset it or run [cyan]trt board update[/cyan].")
    _text("Stop listening (Ctrl+C) before other commands: a serial port can be open")
    _text("in one program only.")

    _section("Commands")
    console.print("[bold]  Board discovery[/bold]")
    _rows(
        [
            ("  trt discover", "Scan serial ports and discover TRT boards"),
            ("  trt boards", "Show discovered boards and their MATCH status"),
        ]
    )
    console.print("[bold]  Board management[/bold]")
    _rows(
        [
            ("  trt board info <address>", "Status (mode, HWID, MATCH) + details"),
            ("  trt board hwid <address>", "HWID of the daughter board"),
            ("  trt board mode <address>", "Mode installed in the firmware"),
            ("  trt board update <address>", "Install the mode matching the HWID"),
            ("  trt board update <address> --check", "Report MATCH / MISMATCH only"),
            ("  trt board <query> <address>", "One value. <query>: name, type,"),
            ("", "revision, version, build-id,"),
            ("", "runtime, uptime, id, transport,"),
            ("", "capabilities"),
        ]
    )
    console.print("[bold]  Monitoring[/bold]")
    _rows(
        [
            ("  trt listen", "Heartbeat and events from all boards"),
            ("  trt board listen <address>", "Heartbeat and events from one board"),
            ("  trt listen-verbose", "Every frame as a plain line, incl. I2C chain traffic"),
        ]
    )
    console.print("[bold]  Development[/bold]  [dim](STM32 and Arduino firmware)[/dim]")
    _rows(
        [
            ("  trt list-modes stm32 [hwid]", "Modes that can be built; add a HWID (0x02) for details"),
            ("  trt build stm32 <mode>", "Build one mode, no flashing"),
            ("  trt flash stm32 [--upgrade]", "Base Mode (+ the HWID's mode), see above"),
            ("  trt flash stm32 <mode>", "Install one named mode (development)"),
            ("  trt flash stm32 --platformio", "Legacy PlatformIO build and upload"),
            ("  trt list-modes arduino", "List Arduino modes"),
            ("  trt build arduino <mode>", "Build an Arduino mode, no upload"),
            ("  trt flash arduino uno [mode] -p COMx", "Upload the last build (build first)"),
            ("  trt stm32 test", "Protocol self-test of an STM32 board"),
        ]
    )
    console.print("[bold]  Information[/bold]")
    _rows(
        [
            ("  trt", "Quick Start"),
            ("  trt --help", "All commands, grouped"),
            ("  trt help", "This reference"),
            ("  trt help boards", "Only the modes (with HWID) and the board commands"),
            ("  trt version", "TRT CLI version"),
            ("  trt update", "Update the TRT CLI itself (not a board)"),
        ]
    )
    console.print()
    for line in (
        "Not listed: simulated commands that do not talk to hardware yet (LCD, LED,",
        "board peripheral commands) and an outdated protocol placeholder.",
        "Options of any command: trt <command> --help.",
        "Hardware details: TRT-core docs/hwid-and-firmware-update.md",
    ):
        _text(f"[dim]{line}[/dim]")
    console.print()


# ---------------------------------------------------------------------------
# trt help boards
# ---------------------------------------------------------------------------
# Nothing here is typed twice: modes come from TRT-core (the same files and `mode_description` constants
# as `trt list-modes stm32`), commands from the live command tree (the same descriptions and
# examples as `trt --help` / `trt board --help`; hidden commands stay hidden).


def _usage(path: str, command: Any) -> str:
    """`trt board info` + its arguments -> 'trt board info <address>' (optional ones in [ ])."""
    words = [path]
    for param in command.params:
        if param.param_type_name == "argument":
            name = (param.metavar or param.name or "").strip("[]").lower()
            words.append(f"<{name}>" if param.required else f"[{name}]")
    return " ".join(words)


def _description(command: Any) -> str:
    """The description `trt --help` shows, first line only (the top-level example line is dropped)."""
    return (command.short_help or command.help or "").split("\n")[0].strip()


def _board_commands() -> list[tuple[str, str]]:
    """(usage, description) of the discovery commands and every visible `trt board` command."""
    from trt.cli import DISCOVERY, app  # trt.cli imports this module

    # Typer >= 0.16 bundles its own click; only Typer's API is used so both kinds work.
    root: Any = typer.main.get_command(app)
    context = typer.Context(root)
    rows = []
    for name in root.list_commands(context):
        command = root.get_command(context, name)
        if command is not None and not command.hidden and getattr(command, "rich_help_panel", None) == DISCOVERY:
            rows.append((_usage(f"trt {name}", command), _description(command)))
    board = root.get_command(context, "board")
    board_context = typer.Context(board)
    commands = [(name, board.get_command(board_context, name)) for name in board.list_commands(board_context)]
    visible = [(name, cmd) for name, cmd in commands if cmd is not None and not cmd.hidden]
    panels = list(dict.fromkeys(getattr(cmd, "rich_help_panel", None) for _, cmd in visible))
    for panel in panels:  # grouped as in `trt board --help`
        for name, cmd in visible:
            if getattr(cmd, "rich_help_panel", None) == panel:
                rows.append((_usage(f"trt board {name}", cmd), _description(cmd)))
    return rows


def show_boards_help() -> None:
    """`trt help boards`: the modes TRT-core can build, with their HWID, then the board commands."""
    _section("Available modes")
    try:
        cube_dir = resolve_cubeide_dir(None)
        modes = list_modes(cube_dir)
    except (typer.BadParameter, OSError):
        modes = []
    if modes:
        table = Table(box=None, padding=(0, 2), pad_edge=False, header_style="bold")
        table.add_column("MODE", style="cyan", no_wrap=True)
        table.add_column("HWID", no_wrap=True)
        table.add_column("DESCRIPTION")
        for mode in modes:
            table.add_row(mode, format_hwid(mode_id(mode)), escape(mode_description(cube_dir, mode) or "-"))
        console.print(Padding(table, _INDENT), highlight=False)
        _text("[dim]STM32 modes in TRT-core. Details of one mode: trt list-modes stm32 <hwid>[/dim]")
    else:
        _text("[yellow]TRT-core not found: modes cannot be listed.[/yellow]")
        _text("[dim]Clone TRT-core next to TRT-CLI, or see: trt list-modes stm32 --project-dir <dir>[/dim]")

    _section("Board commands")
    _rows(_board_commands())
    _text("[dim]<address>: the board address shown by trt boards, e.g. 201. Options: trt board <command> --help[/dim]")
    console.print()
