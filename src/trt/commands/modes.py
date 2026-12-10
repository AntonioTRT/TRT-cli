"""Mode discovery commands: `trt list-modes <platform> [HWID]`."""

from __future__ import annotations

from pathlib import Path

import typer

from trt.commands.build import (
    arduino_mode_description,
    list_arduino_modes,
    list_modes,
    mode_description,
    resolve_arduino_core,
    resolve_cubeide_dir,
)
from trt.core.modes import format_hwid, mode_id, parse_hwid_selector

app = typer.Typer(help="List the modes that can be built for a platform", no_args_is_help=True)

_ACRONYMS = {"i2c", "spi", "led", "lcd", "adc", "dac", "pwm", "usb"}


def _display_name(mode: str) -> str:
    """mode_0005_display_i2c -> 'Display I2C' (derived from the registry name, never typed twice)."""
    words = mode.split("_")[2:]
    return " ".join(word.upper() if word in _ACRONYMS else word.capitalize() for word in words)


@app.command(
    "stm32",
    help=(
        "List STM32 modes (Sources/modes/mode_<ID>_<name>.c) with their HWID. Give a HWID to see what that "
        "mode does: 0x02, 0b0010, 0010 (pin pattern) or 0002 (mode number)."
    ),
)
def list_modes_stm32(
    hwid: str | None = typer.Argument(
        None, metavar="[HWID]", help="Show one mode: 0x02 (hex), 0b0010 or 0010 (pins), 0002 (mode number)"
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
    cube_dir = resolve_cubeide_dir(project_dir)
    modes = list_modes(cube_dir)
    if not modes:
        typer.echo("No STM32 modes found in Sources/modes.", err=True)
        raise typer.Exit(1)
    if hwid is None:
        typer.echo(f"{'MODE':<6} {'HWID':<8} {'HEX':<5} NAME")
        typer.echo("-" * 40)
        for mode in modes:
            number = mode_id(mode) or 0
            typer.echo(f"{number:04d}   {format_hwid(number):<6}   0x{number:02X}  {_display_name(mode)}")
        return
    try:
        number = parse_hwid_selector(hwid)
    except ValueError as error:
        typer.echo(str(error), err=True)
        raise typer.Exit(2) from error
    found = next((name for name in modes if mode_id(name) == number), None)
    if found is None:
        typer.echo(f"No mode for HWID {format_hwid(number)} (0x{number:02X}). Run: trt list-modes stm32", err=True)
        raise typer.Exit(1)
    typer.echo(f"Mode: {found}")
    typer.echo(f"HWID: {format_hwid(number)}")
    typer.echo(f"Hex : 0x{number:02X}")
    typer.echo()
    typer.echo("Description:")
    typer.echo(mode_description(cube_dir, found) or "(no description: define 'const char mode_description[] = \"...\";' in the mode file)")


@app.command(
    "arduino",
    help="List Arduino modes (TRT-arduino/modes/mode_<ID>_<name>.ino) with their HWID.",
)
def list_modes_arduino(
    hwid: str | None = typer.Argument(
        None, metavar="[HWID]", help="Show one mode: 0x00, 0b0000, 0000 (pin pattern) or 0000 (mode number)"
    ),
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
    modes = list_arduino_modes(core_dir)
    if not modes:
        typer.echo("No Arduino modes found in TRT-arduino/modes.", err=True)
        raise typer.Exit(1)
    if hwid is None:
        typer.echo(f"{'MODE':<6} {'HWID':<8} {'HEX':<5} NAME")
        typer.echo("-" * 40)
        for mode in modes:
            number = mode_id(mode) or 0
            typer.echo(f"{number:04d}   {format_hwid(number):<6}   0x{number:02X}  {_display_name(mode)}")
        return
    try:
        number = parse_hwid_selector(hwid)
    except ValueError as error:
        typer.echo(str(error), err=True)
        raise typer.Exit(2) from error
    found = next((name for name in modes if mode_id(name) == number), None)
    if found is None:
        typer.echo(f"No mode for HWID {format_hwid(number)} (0x{number:02X}). Run: trt list-modes arduino", err=True)
        raise typer.Exit(1)
    typer.echo(f"Mode: {found}")
    typer.echo(f"HWID: {format_hwid(number)}")
    typer.echo(f"Hex : 0x{number:02X}")
    typer.echo()
    typer.echo("Description:")
    typer.echo(
        arduino_mode_description(core_dir, found)
        or "(no description: define 'const char mode_description[] = \"...\";' in the mode sketch)"
    )
