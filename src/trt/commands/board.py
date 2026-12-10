"""Board command group - per-board sub-commands."""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
from typing import TYPE_CHECKING, Any

import typer
from rich.console import Console
from rich.panel import Panel
from rich.table import Table
from typer.core import TyperGroup

from trt.core.models import Board
from trt.core.modes import describe_hwid
from trt.core.platform_meta import DEFAULT_PLATFORM, hwid_pins, load_platform
from trt.repositories.board_repository import BoardRepository
from trt.services.board_discovery_service import BoardDiscoveryService
from trt.services.board_service import BoardActionResult, BoardService, RealBoardInfoResult
from trt.services.mode_command_service import LED_OFF, LED_ON, LED_PWM, LED_RESET, LED_STATUS

if TYPE_CHECKING:
    from trt.services.board_update_service import BoardState, UpdatePlan

console = Console()


class _BoardGroup(TyperGroup):
    """`trt board` also accepts the address first: `trt board 101 read A0` = `trt board read 101 A0`,
    `trt board 101 mode` = `trt board mode 101`. Only for commands that take the address as their first
    argument (not for command groups such as `adc`)."""

    def parse_args(self, ctx, args):  # type: ignore[no-untyped-def]  # same style as cli._WorkflowOrderGroup
        if len(args) >= 2 and _is_board_address(args[0]):
            command = self.commands.get(args[1])
            if command is not None and not hasattr(command, "commands"):  # a command, not a group
                args = [args[1], args[0], *args[2:]]
        return super().parse_args(ctx, args)


board_app = typer.Typer(
    cls=_BoardGroup,
    help=(
        "Inspect and update one board.  Usage: trt board <command> ADDRESS  (or trt board ADDRESS <command>)\n\n"
        "ADDRESS is the board address shown by trt boards (e.g. 201). "
        "Start with: trt board info ADDRESS"
    ),
    no_args_is_help=True,
    rich_markup_mode="rich",
)

# Help panels of `trt board --help`.
STATUS_PANEL = "Status and update"
QUERY_PANEL = "Single-value queries"
MONITOR_PANEL = "Monitoring"


@board_app.command(
    "info", rich_help_panel=STATUS_PANEL,
    help="Board status (mode, HWID read / expected, MATCH) and details",
)
def board_info(
    board_id: str = typer.Argument(..., metavar="ADDRESS", help="Board address shown by trt boards, e.g. 201"),
    port: str | None = typer.Option(None, "--port", "-p", help="Serial port, e.g. COM5"),
) -> None:
    numeric_board_id: int | None
    try:
        numeric_board_id = int(board_id, 0)
    except ValueError:
        numeric_board_id = int(board_id) if board_id.isdigit() else None
    if numeric_board_id is not None:
        service = BoardService(repository=BoardRepository())
        try:
            _render_real_board_info(service.real_board_info(str(numeric_board_id), port=port))
        except (OSError, RuntimeError, TimeoutError, ValueError) as error:
            console.print(f"\n  [red]Real TRT transaction failed:[/red] {error}\n")
            raise typer.Exit(1) from error
        return

    service = BoardService()
    board = service.board_info(board_id)
    console.print()
    if board is None:
        _board_not_found(board_id)
        raise typer.Exit(1)
    _render_board_info(board_id, board)


@board_app.command("status", hidden=True, help="Show current board status")
def board_status(
    board_id: str = typer.Argument(..., help="Board identifier"),
) -> None:
    service = BoardService()
    board = service.get_board(board_id)
    console.print()
    if board is None:
        _board_not_found(board_id)
        raise typer.Exit(1)
    style = "green" if board.is_ready() else "yellow"
    console.print(f"  [cyan]{board_id}[/cyan]  status: [{style}]{board.status.value}[/{style}]")
    console.print()


@board_app.command("reset", hidden=True, help="Reset the board")
def board_reset(
    board_id: str = typer.Argument(..., help="Board identifier"),
    port: str | None = typer.Option(None, "--port", "-p", help="Serial port, e.g. COM5"),
) -> None:
    # TRT-Core has no reset command yet. The only real implementation is the LED mode's (mode_0013_ledctl):
    # it clears its saved LED state and reboots. Any other board keeps the refusal below.
    if _is_board_address(board_id) and _installed_mode(board_id, port) == "mode_0013_ledctl":
        _led_command(board_id, port, LED_RESET, "reset: saved LED state cleared, LED off, board rebooting")
        return
    _render_action(_run_board_action(board_id, lambda service: service.reset(board_id), restart_hint=True))


@board_app.command("reboot", hidden=True, help="Reboot the board into normal firmware")
def board_reboot(
    board_id: str = typer.Argument(..., help="Board identifier"),
) -> None:
    _render_action(_run_board_action(board_id, lambda service: service.reboot(board_id), restart_hint=True))


LED_PANEL = "LED mode (mode_0013_ledctl)"


def _installed_mode(board_id: str, port: str | None) -> str | None:
    from trt.services.board_query_service import BoardQueryService

    try:
        return BoardQueryService().query(board_id, "mode", port=port).value
    except (OSError, RuntimeError, TimeoutError, ValueError):
        return None


def _led_command(board_id: str, port: str | None, op: int, done: str, argument: int | None = None) -> None:
    from trt.services.mode_command_service import LED_MODE_ID, ModeCommandError, send_mode_command

    console.print()
    try:
        result = send_mode_command(board_id, LED_MODE_ID, op, argument, port=port)
    except ModeCommandError as error:
        console.print(f"  [red]{board_id}  rejected:[/red] {error}\n")
        raise typer.Exit(2) from error
    except (OSError, RuntimeError, TimeoutError, ValueError) as error:
        console.print(f"  [red]Real TRT transaction failed:[/red] {error}\n")
        raise typer.Exit(1) from error
    if result.data:
        done = f"LED level {result.data[0]} % ({'on' if result.data[0] == 100 else 'off' if result.data[0] == 0 else 'pwm'})"
    console.print(f"  [cyan]{result.board_id}[/cyan]  [green]ACK[/green]  {done}\n", highlight=False)


_ADDRESS = typer.Argument(..., metavar="ADDRESS", help="Board address shown by trt boards, e.g. 201")
_PORT = typer.Option(None, "--port", "-p", help="Serial port, e.g. COM5")


@board_app.command("led-on", rich_help_panel=LED_PANEL, help="LED on (saved across software resets). Needs mode_0013_ledctl")
def board_led_on(board_id: str = _ADDRESS, port: str | None = _PORT) -> None:
    _led_command(board_id, port, LED_ON, "LED on")


@board_app.command("led-off", rich_help_panel=LED_PANEL, help="LED off (saved across software resets)")
def board_led_off(board_id: str = _ADDRESS, port: str | None = _PORT) -> None:
    _led_command(board_id, port, LED_OFF, "LED off")


@board_app.command(
    "led-pwm", rich_help_panel=LED_PANEL,
    help="LED brightness 0-100 %. Example: trt board led-pwm 201 50 (the board rejects values above 100)",
)
def board_led_pwm(
    board_id: str = _ADDRESS,
    percent: int = typer.Argument(..., min=0, max=255, metavar="PERCENT", help="Duty cycle, 0-100"),
    port: str | None = _PORT,
) -> None:
    _led_command(board_id, port, LED_PWM, f"LED pwm {percent} %", argument=percent)


@board_app.command("led-status", rich_help_panel=LED_PANEL, help="Read the LED level (0-100 %) from the board")
def board_led_status(board_id: str = _ADDRESS, port: str | None = _PORT) -> None:
    _led_command(board_id, port, LED_STATUS, "")


@board_app.command("capabilities", rich_help_panel=QUERY_PANEL, help="List the capabilities the board advertised at discovery")
def board_capabilities(
    board_id: str = typer.Argument(..., metavar="ADDRESS", help="Board address shown by trt boards, e.g. 201"),
) -> None:
    service = BoardService()
    if board_id.isdigit():
        discovery = BoardDiscoveryService()
        discovery.discover()
        board = discovery.repository.get_by_id(board_id)
        console.print()
        if board is None:
            _board_not_found(board_id)
            raise typer.Exit(1)
        _render_capabilities(board_id, board)
        return

    board = service.get_board(board_id)
    console.print()
    if board is None:
        _board_not_found(board_id)
        raise typer.Exit(1)
    _render_capabilities(board_id, board)


@board_app.command("listen", rich_help_panel=MONITOR_PANEL, help="Print heartbeat and events from this board (Ctrl+C to stop)")
def board_listen(
    board_id: str = typer.Argument(..., metavar="ADDRESS", help="Board address shown by trt boards, e.g. 201"),
) -> None:
    from trt.commands.listen import run_listen

    run_listen(board_id)


@board_app.command(
    "hwid-pins",
    rich_help_panel=QUERY_PANEL,
    help="Development: which pins carry the HWID and how it is read (no ADDRESS needed)",
)
def board_hwid_pins(
    platform: str = typer.Option(
        DEFAULT_PLATFORM, "--platform", help="stm32 (default), arduino, esp32, or any platform defined in TRT-core"
    ),
    core_dir: Path | None = typer.Option(
        None, "--core-dir", help="Path to the TRT-core checkout (default: found next to TRT-CLI)",
        exists=True, file_okay=False, dir_okay=True, readable=True,
    ),
) -> None:
    # The pins come from TRT-core (@hwid-pins in boards/<platform>/runtime/*_board_profile.h), never from this CLI.
    try:
        pins = hwid_pins(load_platform(platform, core_dir))
    except (FileNotFoundError, KeyError, ValueError) as error:
        typer.echo(str(error.args[0] if isinstance(error, KeyError) else error), err=True)
        raise typer.Exit(1) from error

    lines = [
        f"HWID Pins ({platform})",
        "",
        "Bit  Pin  MCU",
        "-" * 15,
        *(f"{bit:<4} {pin:<4} {mcu}" for bit, pin, mcu in pins),
        "",
        f"Read order: {' '.join(pin for _, pin, _ in pins)} (most significant bit first)",
        "Example:    0010 -> mode_0002_analog",
        "",
        "Rules:",
        "  VCC = 1, GND or open = 0 (internal pull-downs)",
        "  Read once at boot: 3 identical samples, before the mode touches any pin",
        "  A new daughter board needs a reset (or: trt board update ADDRESS)",
        "",
        "See: trt list-modes stm32 (HWID -> mode)",
    ]
    typer.echo("\n".join(lines))


# Read-only queries: each asks the board for one value it already knows (see BoardQueryService).
_QUERY_HELP = {
    "id": "Show the board address the board replies with",
    "name": "Show the board name",
    "type": "Show the board type (family: Arduino, STM32, ESP32, ...)",
    "revision": "Show the board hardware revision",
    "version": "Show the firmware version",
    "build-id": "Show the firmware build identifier",
    "runtime": "Show the TRT-Core runtime state",
    "hwid": "HWID of the connected daughter board (read from its ID pins)",
    "mode": "Mode installed in the firmware (mode_<ID>_<name>)",
    "uptime": "Show the board uptime since boot",
    "transport": "Show the serial port and baud rate used to reach the board",
}
# Shown with info/update: the two values that decide MATCH / MISMATCH.
_STATUS_QUERIES = ("hwid", "mode")


def _register_query(item: str, help_text: str, name: str | None = None, hidden: bool = False) -> None:
    def command(
        board_id: str = typer.Argument(..., metavar="ADDRESS", help="Board address shown by trt boards, e.g. 201"),
        port: str | None = typer.Option(None, "--port", "-p", help="Serial port, e.g. COM5"),
    ) -> None:
        from trt.services.board_query_service import BoardQueryService, QueryUnsupportedError

        console.print()
        try:
            result = BoardQueryService().query(board_id, item, port=port)
        except QueryUnsupportedError as error:
            console.print(f"  [yellow]{board_id}[/yellow]  {item}: [yellow]unsupported[/yellow] - {error}\n")
            raise typer.Exit(2) from error
        except (OSError, RuntimeError, TimeoutError, ValueError) as error:
            console.print(f"  [red]Real TRT transaction failed:[/red] {error}\n")
            raise typer.Exit(1) from error
        console.print(f"  [cyan]{result.board_id}[/cyan]  {item}: [bold]{result.value}[/bold]\n", highlight=False)

    command.__name__ = f"board_{(name or item).replace('-', '_')}"
    panel = STATUS_PANEL if item in _STATUS_QUERIES else QUERY_PANEL
    board_app.command(name or item, help=help_text, rich_help_panel=panel, hidden=hidden)(command)


for _item, _help in _QUERY_HELP.items():
    _register_query(_item, _help)
# Former name of `trt board mode`, kept as a hidden alias.
_register_query("mode", "Alias of: trt board mode", name="active-program", hidden=True)


@board_app.command(
    "update",
    rich_help_panel=STATUS_PANEL,
    short_help=(
        "Install the mode that matches the HWID. --check: report only. --force <mode>: install that mode "
        "instead (it runs only on its own HWID)"
    ),
    help=(
        "Compare the HWID read from the hardware with the HWID the installed mode expects. "
        "MATCH: nothing to do. MISMATCH: build the matching mode, flash it, wait for the "
        "reboot and verify MATCH. --check only reports (exit 0 = MATCH, 1 = MISMATCH). "
        "--force MODE installs MODE instead of the HWID's mode (e.g. trt board update 201 --force "
        "mode_0013_ledctl) and reports MATCH / MISMATCH; on a MISMATCH the board keeps the mode "
        "suspended and runs Base Mode only. STM32 only today."
    ),
)
def board_update(
    board_id: str = typer.Argument(..., metavar="ADDRESS", help="Board address shown by trt boards, e.g. 201"),
    port: str | None = typer.Option(None, "--port", "-p", help="Serial port, e.g. COM9"),
    check: bool = typer.Option(False, "--check", help="Only report; exit 1 on mismatch, never build or flash"),
    force: str | None = typer.Option(
        None, "--force", metavar="MODE",
        help="Install MODE (e.g. mode_0013_ledctl) instead of the mode the HWID selects; the board runs it "
        "only on its own HWID",
    ),
    project_dir: Path | None = typer.Option(
        None,
        "--project-dir",
        help="Path to the TRT-stm32 directory or the STM32CubeIDE project",
        exists=True,
        file_okay=False,
        dir_okay=True,
        readable=True,
    ),
) -> None:
    from trt.commands.build import build_stm32_mode, list_modes, resolve_cubeide_dir
    from trt.commands.flash import _detect_board, flash_stm32_elf, stlink_for_port
    from trt.core.modes import HWID_BITS, mode_id
    from trt.core.node import is_chained_address
    from trt.services.board_update_service import (
        SUPPORTED_FAMILIES,
        HwidUnsupportedError,
        plan_update,
        read_board_state,
        wait_for_board,
    )

    if force is not None and check:
        console.print("\n  [red]--check only reports; it cannot be combined with --force.[/red]\n")
        raise typer.Exit(2)
    console.print()
    try:
        state = read_board_state(board_id, port)
    except HwidUnsupportedError as error:
        console.print(
            f"  [yellow]{error}.[/yellow] It predates HWID support, so TRT cannot choose its mode.\n"
            "  Install any HWID-aware image once, then run trt discover and retry:\n"
            "    trt build stm32 mode_0000_base\n    trt flash stm32\n"
        )
        raise typer.Exit(2) from error
    except (OSError, RuntimeError, TimeoutError, ValueError) as error:
        console.print(f"  [red]Could not read board {board_id}:[/red] {error}\n")
        raise typer.Exit(1) from error

    if state.family not in SUPPORTED_FAMILIES:
        console.print(f"  [red]Board {state.board_id} is {state.family or 'of unknown family'}; "
                      f"update supports {', '.join(SUPPORTED_FAMILIES)} only.[/red]\n")
        raise typer.Exit(1)

    cube_dir = resolve_cubeide_dir(project_dir)
    try:
        plan = plan_update(state, cube_dir)
    except ValueError as error:
        console.print(f"  [red]{error}[/red]\n")
        raise typer.Exit(1) from error
    _print_update_plan(plan)

    def install(mode: str) -> BoardState:
        """Build `mode` for the board behind this address, flash it over its own ST-LINK, wait for it."""
        if is_chained_address(int(state.board_id)):
            console.print(f"  [red]Board {state.board_id} is chained over I2C: it cannot be flashed through "
                          "its master.[/red] Connect its own ST-LINK and use trt flash stm32.\n")
            raise typer.Exit(1)
        serial = stlink_for_port(state.port)
        elf = build_stm32_mode(cube_dir, mode, _detect_board(serial))  # board profile read from the chip
        flash_stm32_elf(elf, mode, serial)
        console.print("  [cyan]Waiting for the board to reboot...[/cyan]")
        try:
            return wait_for_board(state.board_id, state.port)
        except TimeoutError as error:
            console.print(f"\n  [red]{error}[/red]\n")
            raise typer.Exit(1) from error

    if force is not None:
        available = list_modes(cube_dir)
        if force not in available:
            console.print(f"  [red]Unknown mode '{force}'.[/red] Available: {', '.join(available) or 'none'}.\n")
            raise typer.Exit(2)
        console.print(f"  [yellow]--force:[/yellow] installing {force} instead of the HWID's mode "
                      f"({plan.required or 'none'}).\n")
        after = install(force)
        _print_update_plan(plan_update(after, cube_dir))
        if after.installed != force:
            console.print(f"  [red]Verification failed: board reports {after.installed or 'no mode'}, "
                          f"expected {force}.[/red]\n")
            raise typer.Exit(1)
        forced_id = mode_id(force)
        if forced_id == after.hwid:
            console.print(f"  [bold green]MATCH[/bold green] - {force} installed, verified and running.\n")
        elif forced_id is not None and forced_id >= 1 << HWID_BITS:
            console.print(f"  {force} installed and verified. Its ID is outside the HWID range, so it runs "
                          "without a HWID check (installed by name only).\n")
        else:
            console.print(f"  [bold red]MISMATCH[/bold red] - {force} installed and verified, but the hardware "
                          f"is HWID {describe_hwid(after.hwid)}: the mode is suspended and the board runs "
                          f"Base Mode only.\n  Back to the HWID's mode: trt board update {state.board_id}\n")
        return

    if plan.required is None:
        console.print(f"  [red]No mode for HWID {describe_hwid(state.hwid)}.[/red] "
                      f"Available: {', '.join(list_modes(cube_dir)) or 'none'}.\n")
        raise typer.Exit(1)
    if plan.matches:
        console.print("  [bold green]MATCH[/bold green] - the installed mode matches the hardware. "
                      "No update required.\n")
        return
    console.print(f"  [bold red]MISMATCH[/bold red] - update required: "
                  f"{state.installed or 'no mode'} -> {plan.required}.\n")
    if check:
        console.print(f"  Update with: trt board update {state.board_id}\n")
        raise typer.Exit(1)

    after = install(plan.required)
    verified = plan_update(after, cube_dir)
    _print_update_plan(verified)
    if not verified.matches:
        console.print(f"  [red]Verification failed: board reports {after.installed or 'no mode'}, "
                      f"expected {plan.required}.[/red]\n")
        raise typer.Exit(1)
    console.print(f"  [bold green]Updated and verified:[/bold green] {plan.required} is active.\n")


def _print_update_plan(plan: UpdatePlan) -> None:
    from trt.commands.board_view import hwid_pair, match_text
    from trt.services.board_summary import BoardSummary

    state = plan.state
    summary = BoardSummary(
        board_id=state.board_id, name="", family=state.family, firmware="", build_id="",
        active_mode=state.installed, hwid_read=state.hwid, port=state.port,
    )
    table = Table(show_header=False, box=None, padding=(0, 2))
    table.add_column(style="cyan", no_wrap=True)
    table.add_column()
    table.add_row("Board", f"{state.board_id} ({state.family}, {state.port})")
    table.add_row("HWID", f"{hwid_pair(summary)}  {match_text(summary)}  [dim](read / expected)[/dim]")
    table.add_row("Installed mode", state.installed or "[yellow]none declared[/yellow]")
    table.add_row("Required mode", plan.required or "[red]none for this HWID[/red]")
    console.print(table)
    console.print()


@board_app.command(
    "read", rich_help_panel=QUERY_PANEL,
    help="Latest reading of an analog input published by the board's mode.  Example: trt board read 101 A0",
)
def board_read(
    board_id: str = typer.Argument(..., metavar="ADDRESS", help="Board address shown by trt boards, e.g. 101"),
    input_name: str = typer.Argument(..., metavar="INPUT", help="Analog input: A0..A7"),
    port: str | None = typer.Option(None, "--port", "-p", help="Serial port, e.g. COM5"),
) -> None:
    from trt.services.board_query_service import (
        BoardQueryService,
        QueryRejectedError,
        QueryUnsupportedError,
    )

    console.print()
    try:
        reading = BoardQueryService().read_analog(board_id, input_name, port=port)
    except QueryUnsupportedError as error:
        console.print(f"  [yellow]{board_id}[/yellow]  read {input_name}: [yellow]unsupported[/yellow] - {error}\n")
        raise typer.Exit(2) from error
    except QueryRejectedError as error:
        console.print(f"  [yellow]{board_id}[/yellow]  read {input_name}: [yellow]not available[/yellow] - {error}\n")
        raise typer.Exit(2) from error
    except (OSError, RuntimeError, TimeoutError, ValueError) as error:
        console.print(f"  [red]Real TRT transaction failed:[/red] {error}\n")
        raise typer.Exit(1) from error
    console.print(
        f"  [cyan]{reading.board_id}[/cyan]  {reading.input_name}: [bold]{reading.value}[/bold]  "
        "[dim](raw reading from the board's mode)[/dim]\n",
        highlight=False,
    )


@board_app.command("modules", hidden=True, help="List loaded modules on the board")
def board_modules(
    board_id: str = typer.Argument(..., help="Board identifier"),
) -> None:
    result = _run_board_action(board_id, lambda service: service.list_modules(board_id))
    payload = _payload(result)
    console.print()
    console.print(f"  [bold cyan]Modules - [yellow]{board_id}[/yellow][/bold cyan]")
    console.print(f"  [dim]{payload.get('message', '')}[/dim]")
    _hardware_note(payload)


gpio_app = typer.Typer(help="GPIO control", no_args_is_help=True)
board_app.add_typer(gpio_app, name="gpio", hidden=True)  # simulated


@gpio_app.command("list", help="List all GPIO pins and their current state")
def gpio_list(
    board_id: str = typer.Argument(..., help="Board identifier"),
) -> None:
    result = _run_board_action(board_id, lambda service: service.list_gpio(board_id))
    rows = _payload(result).get("pins", [])
    console.print()
    console.print(f"  [bold cyan]GPIO pins on [yellow]{board_id}[/yellow][/bold cyan]")
    _render_table(["Pin", "Direction", "Value"], rows, ["pin", "direction", "value"])
    _hardware_note(_payload(result))


@gpio_app.command("read", help="Read a GPIO pin value.  Example: trt board gpio read board0 PA5")
def gpio_read(
    board_id: str = typer.Argument(..., help="Board identifier"),
    pin: str = typer.Argument(..., help="Pin name (e.g. PA5)"),
) -> None:
    result = _run_board_action(board_id, lambda service: service.read_gpio(board_id, pin))
    payload = _payload(result)
    console.print()
    console.print(
        f"  [cyan]{board_id}[/cyan]  gpio read  [yellow]{payload.get('pin')}[/yellow]  ->  "
        f"[green]{payload.get('value')}[/green]  [dim](mock)[/dim]"
    )
    console.print()


@gpio_app.command("write", help="Write a GPIO pin value.  Example: trt board gpio write board0 PA5 1")
def gpio_write(
    board_id: str = typer.Argument(..., help="Board identifier"),
    pin: str = typer.Argument(..., help="Pin name (e.g. PA5)"),
    value: int = typer.Argument(..., min=0, max=1, help="Value to write: 0 or 1"),
) -> None:
    result = _run_board_action(board_id, lambda service: service.write_gpio(board_id, pin, value))
    payload = _payload(result)
    console.print()
    console.print(
        f"  [cyan]{board_id}[/cyan]  gpio write  [yellow]{payload.get('pin')}[/yellow]  <-  "
        f"[green]{payload.get('value')}[/green]  [dim](mock)[/dim]"
    )
    console.print()


pwm_app = typer.Typer(help="PWM control", no_args_is_help=True)
board_app.add_typer(pwm_app, name="pwm", hidden=True)  # simulated


@pwm_app.command("list", help="List all PWM channels")
def pwm_list(
    board_id: str = typer.Argument(..., help="Board identifier"),
) -> None:
    result = _run_board_action(board_id, lambda service: service.list_pwm(board_id))
    rows = _payload(result).get("channels", [])
    console.print()
    console.print(f"  [bold cyan]PWM channels on [yellow]{board_id}[/yellow][/bold cyan]")
    _render_table(["Channel", "Frequency (Hz)", "Duty (%)", "State"], rows, ["channel", "frequency", "duty", "state"])
    _hardware_note(_payload(result))


@pwm_app.command("start", help="Start PWM output on a channel")
def pwm_start(
    board_id: str = typer.Argument(..., help="Board identifier"),
    channel: int = typer.Argument(..., help="PWM channel number"),
) -> None:
    _render_action(_run_board_action(board_id, lambda service: service.start_pwm(board_id, channel)))


@pwm_app.command("stop", help="Stop PWM output on a channel")
def pwm_stop(
    board_id: str = typer.Argument(..., help="Board identifier"),
    channel: int = typer.Argument(..., help="PWM channel number"),
) -> None:
    _render_action(_run_board_action(board_id, lambda service: service.stop_pwm(board_id, channel)))


@pwm_app.command("set", help="Set PWM frequency and duty.  Example: trt board pwm set board0 1 1000 50")
def pwm_set(
    board_id: str = typer.Argument(..., help="Board identifier"),
    channel: int = typer.Argument(..., help="PWM channel number"),
    frequency: float = typer.Argument(..., help="Frequency in Hz"),
    duty: float = typer.Argument(..., min=0.0, max=100.0, help="Duty cycle 0-100 %"),
) -> None:
    result = _run_board_action(board_id, lambda service: service.set_pwm(board_id, channel, frequency, duty))
    payload = _payload(result)
    _render_action(
        result,
        f"pwm set  ch=[yellow]{payload.get('channel')}[/yellow]  "
        f"freq=[cyan]{payload.get('frequency')}Hz[/cyan]  duty=[green]{payload.get('duty')}%[/green]",
    )


adc_app = typer.Typer(help="ADC (Analog-to-Digital) control", no_args_is_help=True)
board_app.add_typer(adc_app, name="adc", hidden=True)  # simulated


@adc_app.command("list", help="List all ADC channels")
def adc_list(
    board_id: str = typer.Argument(..., help="Board identifier"),
) -> None:
    result = _run_board_action(board_id, lambda service: service.list_adc(board_id))
    rows = _payload(result).get("channels", [])
    console.print()
    console.print(f"  [bold cyan]ADC channels on [yellow]{board_id}[/yellow][/bold cyan]")
    _render_table(["Channel", "Resolution (bits)", "Reference", "Last Value"], rows, ["channel", "resolution", "reference", "last_value"])
    _hardware_note(_payload(result))


@adc_app.command("read", help="Read an ADC channel value.  Example: trt board adc read board0 3")
def adc_read(
    board_id: str = typer.Argument(..., help="Board identifier"),
    channel: int = typer.Argument(..., help="ADC channel number"),
) -> None:
    result = _run_board_action(board_id, lambda service: service.read_adc(board_id, channel))
    payload = _payload(result)
    console.print()
    console.print(
        f"  [cyan]{board_id}[/cyan]  adc read  ch=[yellow]{payload.get('channel')}[/yellow]  ->  "
        f"[green]{payload.get('value')} ({payload.get('millivolts')} mV)[/green]  [dim](mock)[/dim]"
    )
    console.print()


dac_app = typer.Typer(help="DAC (Digital-to-Analog) control", no_args_is_help=True)
board_app.add_typer(dac_app, name="dac", hidden=True)  # simulated


@dac_app.command("list", help="List all DAC channels")
def dac_list(
    board_id: str = typer.Argument(..., help="Board identifier"),
) -> None:
    result = _run_board_action(board_id, lambda service: service.list_dac(board_id))
    rows = _payload(result).get("channels", [])
    console.print()
    console.print(f"  [bold cyan]DAC channels on [yellow]{board_id}[/yellow][/bold cyan]")
    _render_table(["Channel", "Resolution (bits)", "Reference", "Current Value"], rows, ["channel", "resolution", "reference", "current_value"])
    _hardware_note(_payload(result))


@dac_app.command("read", help="Read a DAC channel value")
def dac_read(
    board_id: str = typer.Argument(..., help="Board identifier"),
    channel: int = typer.Argument(..., help="DAC channel number"),
) -> None:
    result = _run_board_action(board_id, lambda service: service.read_dac(board_id, channel))
    payload = _payload(result)
    console.print()
    console.print(
        f"  [cyan]{board_id}[/cyan]  dac read  ch=[yellow]{payload.get('channel')}[/yellow]  ->  "
        f"[green]{payload.get('value')} ({payload.get('millivolts')} mV)[/green]  [dim](mock)[/dim]"
    )
    console.print()


@dac_app.command("set", help="Set a DAC channel output value.  Example: trt board dac set board0 1 2048")
def dac_set(
    board_id: str = typer.Argument(..., help="Board identifier"),
    channel: int = typer.Argument(..., help="DAC channel number"),
    value: int = typer.Argument(..., help="Raw DAC value (0-4095 for 12-bit)"),
) -> None:
    result = _run_board_action(board_id, lambda service: service.set_dac(board_id, channel, value))
    payload = _payload(result)
    _render_action(result, f"dac set  ch=[yellow]{payload.get('channel')}[/yellow]  value=[green]{payload.get('value')}[/green]")


i2c_app = typer.Typer(help="I2C master interface", no_args_is_help=True)
board_app.add_typer(i2c_app, name="i2c", hidden=True)  # simulated


@i2c_app.command("scan", help="Scan the I2C bus for devices")
def i2c_scan(
    board_id: str = typer.Argument(..., help="Board identifier"),
) -> None:
    result = _run_board_action(board_id, lambda service: service.scan_i2c(board_id))
    payload = _payload(result)
    console.print()
    console.print(f"  [bold cyan]I2C scan on [yellow]{board_id}[/yellow][/bold cyan]")
    if not payload.get("devices"):
        console.print(f"  [dim]{payload.get('message', '')}[/dim]")
    console.print()
    _hardware_note(payload)


@i2c_app.command("read", help="Read bytes from an I2C device")
def i2c_read(
    board_id: str = typer.Argument(..., help="Board identifier"),
    address: str = typer.Option("0x48", "--addr", "-a", help="I2C device address (hex)"),
    register: str = typer.Option("0x00", "--reg", "-r", help="Register address (hex)"),
    length: int = typer.Option(1, "--len", "-n", help="Number of bytes to read"),
) -> None:
    result = _run_board_action(board_id, lambda service: service.read_i2c(board_id, address, register, length))
    payload = _payload(result)
    _render_action(
        result,
        f"i2c read  addr=[yellow]{payload.get('address')}[/yellow]  "
        f"reg=[cyan]{payload.get('register')}[/cyan]  len=[white]{payload.get('length')}[/white]",
    )


@i2c_app.command("write", help="Write bytes to an I2C device")
def i2c_write(
    board_id: str = typer.Argument(..., help="Board identifier"),
    address: str = typer.Option("0x48", "--addr", "-a", help="I2C device address (hex)"),
    register: str = typer.Option("0x00", "--reg", "-r", help="Register address (hex)"),
    data: str = typer.Option("0x00", "--data", "-d", help="Hex bytes to write"),
) -> None:
    result = _run_board_action(board_id, lambda service: service.write_i2c(board_id, address, register, data))
    payload = _payload(result)
    _render_action(
        result,
        f"i2c write  addr=[yellow]{payload.get('address')}[/yellow]  "
        f"reg=[cyan]{payload.get('register')}[/cyan]  data=[green]{payload.get('data')}[/green]",
    )


spi_app = typer.Typer(help="SPI master interface", no_args_is_help=True)
board_app.add_typer(spi_app, name="spi", hidden=True)  # simulated


@spi_app.command("transfer", help="Perform a full-duplex SPI transfer")
def spi_transfer(
    board_id: str = typer.Argument(..., help="Board identifier"),
    data: str = typer.Option("0x00", "--data", "-d", help="Hex bytes to transmit"),
) -> None:
    result = _run_board_action(board_id, lambda service: service.transfer_spi(board_id, data))
    payload = _payload(result)
    _render_action(result, f"spi transfer  tx=[green]{payload.get('tx')}[/green]  rx=[dim]{payload.get('rx')} (mock)[/dim]")


@spi_app.command("config", help="Configure SPI parameters")
def spi_config(
    board_id: str = typer.Argument(..., help="Board identifier"),
    baudrate: int = typer.Option(1_000_000, "--baud", "-b", help="Baudrate in Hz"),
    mode: int = typer.Option(0, "--mode", "-m", min=0, max=3, help="SPI mode (0-3)"),
    msb_first: bool = typer.Option(True, "--msb/--lsb", help="Bit order"),
) -> None:
    result = _run_board_action(board_id, lambda service: service.config_spi(board_id, baudrate, mode, msb_first))
    payload = _payload(result)
    order = "MSB" if payload.get("msb_first") else "LSB"
    _render_action(
        result,
        f"spi config  baud=[cyan]{payload.get('baudrate')}Hz[/cyan]  "
        f"mode=[yellow]{payload.get('mode')}[/yellow]  order=[white]{order}[/white]",
    )


debug_app = typer.Typer(help="Debug and diagnostics", no_args_is_help=True)
board_app.add_typer(debug_app, name="debug", hidden=True)  # simulated


@debug_app.command("logs", help="Stream firmware debug logs from the board")
def debug_logs(
    board_id: str = typer.Argument(..., help="Board identifier"),
    follow: bool = typer.Option(False, "--follow", "-f", help="Follow log output"),
) -> None:
    result = _run_board_action(board_id, lambda service: service.debug_logs(board_id, follow))
    _render_debug_result(board_id, "Debug logs", result)


@debug_app.command("monitor", help="Live system monitor (CPU, memory, tasks)")
def debug_monitor(
    board_id: str = typer.Argument(..., help="Board identifier"),
) -> None:
    result = _run_board_action(board_id, lambda service: service.debug_monitor(board_id))
    _render_debug_result(board_id, "System monitor", result)


@debug_app.command("shell", help="Open an interactive firmware debug shell")
def debug_shell(
    board_id: str = typer.Argument(..., help="Board identifier"),
) -> None:
    result = _run_board_action(board_id, lambda service: service.debug_shell(board_id))
    payload = _payload(result)
    console.print()
    console.print(f"  [bold cyan]Debug shell - [yellow]{board_id}[/yellow][/bold cyan]  [dim](mock - not connected)[/dim]")
    console.print(f"  [dim]{payload.get('message', '')}[/dim]")
    console.print()


def _is_board_address(board_id: str) -> bool:
    try:
        int(board_id, 0)
    except ValueError:
        return board_id.isdigit()
    return True


def _refuse_simulated_command(board_id: str, restart_hint: bool = False) -> None:
    """Simulated commands must never look like they acted on a real board."""
    import sys

    words = sys.argv[1:]
    if board_id in words:  # "trt board reset 201" -> "trt board reset"
        command = " ".join(["trt", *(word for word in words[: words.index(board_id)] if not word.startswith("-"))])
    else:
        command = "This command"
    console.print(
        f"\n  [yellow]{command} is not available on real boards:[/yellow] TRT-Core has no such command yet, "
        f"so nothing was sent to board {board_id}."
    )
    if restart_hint:
        console.print(
            "  To restart the board: press its reset button, power-cycle it, or run "
            "[cyan]trt flash stm32[/cyan] (the board restarts after programming)."
        )
    console.print()
    raise typer.Exit(2)


def _run_board_action(
    board_id: str, action: Callable[[BoardService], BoardActionResult], restart_hint: bool = False
) -> BoardActionResult:
    # Every caller is a simulated (mock-only) command. Mock board IDs such as "board0" still work for
    # tests and demos; a numeric board address means a real board, and the mock must not answer for it.
    if _is_board_address(board_id):
        _refuse_simulated_command(board_id, restart_hint)
    service = BoardService()
    try:
        return action(service)
    except ValueError as error:
        message = str(error)
        if "not found" in message:
            _board_not_found(board_id)
        else:
            console.print(f"\n  [yellow]{message}[/yellow]\n")
        raise typer.Exit(1) from error


def _payload(result: BoardActionResult) -> dict[str, Any]:
    return result.payload if isinstance(result.payload, dict) else {}


def _render_board_info(board_id: str, board: Board) -> None:
    ident = board.identity
    board_type = board.metadata.get("board_type", ident.board_type.value)
    build_id = board.metadata.get("build_id", ident.serial or "-")
    table = Table(show_header=False, box=None, padding=(0, 2))
    table.add_column("key", style="dim", min_width=18)
    table.add_column("value", style="bold white")
    table.add_row("Board ID", ident.board_id)
    table.add_row("Type", board_type)
    table.add_row("Revision", ident.revision)
    table.add_row("Firmware", ident.firmware)
    table.add_row("Build ID", build_id)
    table.add_row("Status", board.status.value)
    table.add_row("Transport", str(board.transport) if board.transport else "-")
    console.print(Panel(table, title=f"[bold cyan]{board_id}[/bold cyan]", border_style="bright_blue", expand=False))
    console.print()


def _render_real_board_info(result: RealBoardInfoResult) -> None:
    from trt.commands.board_view import render_next_steps, summary_table

    summary = result.summary()
    console.print()
    # Same values and wording as this board's row in `trt boards`.
    console.print(
        Panel(summary_table(summary), title=f"[bold cyan]Board {result.board_id}[/bold cyan]",
              border_style="bright_blue", expand=False)
    )
    # Detail only the single-board view shows.
    details = Table(show_header=False, box=None, padding=(0, 2))
    details.add_column("key", style="dim", no_wrap=True)
    details.add_column("value")
    details.add_row("Port", result.port)
    details.add_row("Revision", result.board_version or result.info.get("revision", "-"))
    details.add_row("Protocol", result.info.get("protocol", "-"))
    details.add_row("Serial", result.info.get("serial", "-"))
    details.add_row("Capabilities", ", ".join(result.capabilities) or "-")
    console.print(Panel(details, title="[dim]Details[/dim]", border_style="dim", expand=False))
    render_next_steps(console, [summary])
    console.print()


def _render_capabilities(board_id: str, board: Board) -> None:
    table = Table(show_header=True, header_style="bold bright_white", border_style="dim", box=None, padding=(0, 2))
    table.add_column("Capability", style="bold cyan", min_width=18)
    table.add_column("Supported", min_width=10)
    for capability, supported in board.capabilities.as_dict().items():
        table.add_row(capability, "[green]yes[/green]" if supported else "[dim]no[/dim]")
    console.print(f"  [bold cyan]Capabilities - [yellow]{board_id}[/yellow][/bold cyan]")
    console.print(table)
    console.print()


def _render_action(result: BoardActionResult, label: str | None = None) -> None:
    payload = _payload(result)
    console.print()
    console.print(f"  [cyan]{result.board_id}[/cyan]  [yellow]{label or payload.get('label', payload.get('operation', 'operation'))}[/yellow]  [dim](mock)[/dim]")
    console.print()


def _render_debug_result(board_id: str, title: str, result: BoardActionResult) -> None:
    payload = _payload(result)
    console.print()
    console.print(f"  [bold cyan]{title} - [yellow]{board_id}[/yellow][/bold cyan]")
    console.print(f"  [dim]{payload.get('message', '')}[/dim]")
    console.print()
    _hardware_note(payload)


def _render_table(headers: list[str], rows: object, keys: list[str]) -> None:
    table = Table(show_header=True, header_style="bold bright_white", border_style="dim", box=None, padding=(0, 2))
    for header in headers:
        table.add_column(header)
    if isinstance(rows, list):
        for row in rows:
            if isinstance(row, dict):
                table.add_row(*(str(row.get(key, "")) for key in keys))
    console.print(table)


def _board_not_found(board_id: str) -> None:
    console.print(f"  [red]Board [bold]{board_id}[/bold] not found.[/red]")
    console.print("  Run [cyan]trt boards[/cyan] to see available boards.\n")


def _hardware_note(payload: dict[str, Any]) -> None:
    console.print(f"  [dim]{payload.get('note', '')}[/dim]\n")
