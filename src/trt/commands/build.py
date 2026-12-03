"""Firmware build commands (build only; flashing lives in trt flash)."""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
from datetime import UTC, datetime
from pathlib import Path

import typer
from rich.console import Console

from trt.core.modes import MODE_NAME as _MODE_NAME
from trt.core.modes import format_hwid, mode_id

console = Console()
app = typer.Typer(help="Build board firmware without flashing", no_args_is_help=True)

MODES_SUBDIR = Path("Sources") / "modes"
ARTIFACTS_SUBDIR = Path("artifacts")
LATEST_MANIFEST = "latest.json"

# The two supported STM32 boards. Name -> (ST-LINK DEV_ID of the chip, label). The first is the reference
# and the default; its build/artifact paths are unchanged, the other board's live under build/<board>/ and
# artifacts/<board>/. The name is also the firmware's CMake TRT_BOARD value.
DEFAULT_BOARD = "nucleo-l073rz"
BOARDS: dict[str, tuple[int, str]] = {
    "nucleo-l073rz": (0x447, "NUCLEO-L073RZ (STM32L073RZ)"),
    "nucleo-l476rg": (0x415, "NUCLEO-L476RG (STM32L476RG)"),
}


def board_option(value: str | None) -> str | None:
    if value is not None and value not in BOARDS:
        raise typer.BadParameter(f"Unknown board '{value}'. Supported: {', '.join(BOARDS)}.")
    return value
# Where STM32CubeIDE bundles its toolchain, searched when a tool is not on PATH.
# Where STM32CubeIDE bundles its toolchain: (install root, glob of the plugin tool folders).
# Windows: C:/ST/STM32CubeIDE_2.2.0/STM32CubeIDE/plugins/...; Linux: /opt/st/stm32cubeide_2.2.0/plugins/...;
# macOS: /Applications/STM32CubeIDE.app/Contents/Eclipse/plugins/...
CUBEIDE_LOCATIONS: tuple[tuple[Path, str], ...] = (
    (Path("C:/ST"), "STM32CubeIDE*/STM32CubeIDE/plugins/*/tools/bin"),
    (Path("C:/Program Files/STMicroelectronics"), "STM32CubeIDE*/STM32CubeIDE/plugins/*/tools/bin"),
    (Path("/opt/st"), "stm32cubeide*/plugins/*/tools/bin"),
    (Path.home() / "st", "stm32cubeide*/plugins/*/tools/bin"),
    (Path("/Applications"), "STM32CubeIDE.app/Contents/Eclipse/plugins/*/tools/bin"),
)


def list_modes(cube_dir: Path) -> list[str]:
    """Modes available in the CubeIDE project (Sources/modes/mode_<ID>_<name>.c)."""
    return sorted(
        path.stem for path in (cube_dir / MODES_SUBDIR).glob("mode_*.c") if _MODE_NAME.match(path.stem)
    )


MODE_DESCRIPTION_TAG = re.compile(r"^\s*//\s*@mode-description:\s*(.+?)\s*$", re.MULTILINE)


def mode_description(cube_dir: Path, mode: str) -> str | None:
    """What a mode does, from the `// @mode-description: ...` line in its own source file (None if absent)."""
    match = MODE_DESCRIPTION_TAG.search((cube_dir / MODES_SUBDIR / f"{mode}.c").read_text(encoding="utf-8"))
    return match.group(1) if match else None


def mode_macro(mode: str) -> str:
    """mode_0002_analog -> MODE_0002_ANALOG (the ID defined in mode_selector.h)."""
    return mode.upper()


def mode_for_hwid(cube_dir: Path, hwid: int) -> str | None:
    """The mode that matches a HWID, or None. Two files with the same mode ID are an error."""
    matches = [mode for mode in list_modes(cube_dir) if mode_id(mode) == hwid]
    if len(matches) > 1:
        raise ValueError(f"Several modes claim HWID {format_hwid(hwid)}: {', '.join(matches)}")
    return matches[0] if matches else None


def resolve_arduino_core(core_dir: Path | None) -> Path:
    if core_dir is not None:
        bases = [core_dir.resolve()]
    else:
        roots = [Path.cwd(), Path(__file__).resolve().parents[4]]
        bases = [candidate for root in roots for candidate in (root, root / "TRT-core")]

    for base in bases:
        if (base / "tools" / "upload.py").is_file() and (base / "TRT-arduino" / "modes").is_dir():
            return base

    raise typer.BadParameter(
        "Could not locate TRT-core's tools/upload.py and TRT-arduino/modes. "
        "Use --project-dir to specify the TRT-core repository."
    )


def list_arduino_modes(core_dir: Path) -> list[str]:
    """Arduino modes are sketches in TRT-arduino/modes named mode_<ID>_<name>.ino."""
    modes_dir = core_dir / "TRT-arduino" / "modes"
    return sorted(
        path.stem for path in modes_dir.glob("mode_*.ino") if _MODE_NAME.match(path.stem)
    )


def arduino_mode_description(core_dir: Path, mode: str) -> str | None:
    path = core_dir / "TRT-arduino" / "modes" / f"{mode}.ino"
    match = MODE_DESCRIPTION_TAG.search(path.read_text(encoding="utf-8"))
    return match.group(1) if match else None


def cubeide_tool_dirs() -> list[Path]:
    """tools/bin directories of the STM32CubeIDE plugins (toolchain, CMake, Ninja, CubeProgrammer)."""
    dirs: list[Path] = []
    for root, pattern in CUBEIDE_LOCATIONS:
        if root.is_dir():
            dirs.extend(sorted(root.glob(pattern), reverse=True))
    return dirs


def ensure_stm32_tools(tools: tuple[str, ...]) -> list[str]:
    """Put STM32CubeIDE's bundled tools on PATH when they are missing; return the tools still missing."""
    missing = [tool for tool in tools if shutil.which(tool) is None]
    if not missing:
        return []
    for directory in cubeide_tool_dirs():
        if any((directory / f"{tool}.exe").is_file() or (directory / tool).is_file() for tool in missing):
            os.environ["PATH"] = f"{directory}{os.pathsep}{os.environ.get('PATH', '')}"
    return [tool for tool in tools if shutil.which(tool) is None]


def resolve_cubeide_dir(project_dir: Path | None) -> Path:
    if project_dir is not None:
        bases = [project_dir.resolve()]
    else:
        roots = [Path.cwd(), Path(__file__).resolve().parents[4]]
        bases = []
        for root in roots:
            bases.extend((root, root / "TRT-stm32", root / "TRT-core" / "TRT-stm32"))

    for base in bases:
        for candidate in (base, base / "am modulation"):
            if (candidate / "CMakeLists.txt").is_file() and (candidate / MODES_SUBDIR).is_dir():
                return candidate

    raise typer.BadParameter(
        "Could not locate the STM32CubeIDE project (CMakeLists.txt and Sources/modes). "
        "Use --project-dir to specify it."
    )


def run_checked(command: list[str], failure: str) -> None:
    try:
        result = subprocess.run(command, check=False)
    except OSError as error:
        console.print(f"\n  [red]{failure}:[/red] {error}\n")
        raise typer.Exit(1) from error
    if result.returncode:
        console.print(f"\n  [red]{failure} (exit code {result.returncode}).[/red]\n")
        raise typer.Exit(result.returncode)


def artifact_path(cube_dir: Path, program: str, board: str = DEFAULT_BOARD) -> Path:
    root = cube_dir / ARTIFACTS_SUBDIR
    return (root if board == DEFAULT_BOARD else root / board) / program / f"{program}.elf"


# Everything compiled into an STM32 image, relative to the CubeIDE project (see its CMakeLists.txt).
_SOURCE_DIRS = ("Sources", "Startup", "../../trt-core/core", "../../trt-core/modules", "../../boards/stm32/runtime")
_SOURCE_FILES = ("CMakeLists.txt", "cubeide-gcc.cmake", "STM32L073RZTX_FLASH.ld", "STM32L476RGTX_FLASH.ld")
_SOURCE_SUFFIXES = {".c", ".h", ".cpp", ".hpp", ".s", ".S"}


def _newest_source_mtime(cube_dir: Path) -> float:
    newest = 0.0
    for name in _SOURCE_FILES:
        path = cube_dir / name
        if path.is_file():
            newest = max(newest, path.stat().st_mtime)
    for folder in _SOURCE_DIRS:
        root = cube_dir / folder
        if root.is_dir():
            for path in root.rglob("*"):
                if path.suffix in _SOURCE_SUFFIXES and path.is_file():
                    newest = max(newest, path.stat().st_mtime)
    return newest


def artifact_is_current(cube_dir: Path, mode: str, board: str = DEFAULT_BOARD) -> bool:
    """True when the stored build of ``mode`` exists and is newer than every source compiled into it."""
    elf = artifact_path(cube_dir, mode, board)
    return elf.is_file() and elf.stat().st_mtime >= _newest_source_mtime(cube_dir)


def ensure_built(cube_dir: Path, mode: str, board: str = DEFAULT_BOARD) -> Path:
    """Return the .elf of ``mode``, building it first when it is missing or older than its sources."""
    if artifact_is_current(cube_dir, mode, board):
        console.print(f"  [dim]Using the up-to-date build of {mode}.[/dim]")
        return artifact_path(cube_dir, mode, board)
    return build_stm32_mode(cube_dir, mode, board)


@app.command("stm32", help="Build an STM32 mode (with TRT-Core) without flashing")
def build_stm32(
    program: str = typer.Argument(..., metavar="MODE", help="Mode name, e.g. mode_0002_analog"),
    project_dir: Path | None = typer.Option(
        None,
        "--project-dir",
        help="Path to the TRT-stm32 directory or the STM32CubeIDE project",
        exists=True,
        file_okay=False,
        dir_okay=True,
        readable=True,
    ),
    board: str = typer.Option(
        DEFAULT_BOARD, "--board", callback=board_option, help=f"Target board: {', '.join(BOARDS)}"
    ),
) -> None:
    cube_dir = resolve_cubeide_dir(project_dir)
    available = list_modes(cube_dir)
    if not _MODE_NAME.match(program) or program not in available:
        raise typer.BadParameter(f"Unknown mode '{program}'. Available: {', '.join(available) or 'none'}.")
    build_stm32_mode(cube_dir, program, board)
    suffix = "" if board == DEFAULT_BOARD else f" --board {board}"
    console.print(f"  Flash it with: trt flash stm32 {program}{suffix}\n")


def build_stm32_mode(cube_dir: Path, program: str, board: str = DEFAULT_BOARD) -> Path:
    """Build one mode (TRT-Core and Base Mode included) and store it as an artifact; returns the stored .elf."""
    ensure_stm32_tools(("ninja",))
    missing = ensure_stm32_tools(("cmake", "arm-none-eabi-gcc"))
    if missing:
        console.print(
            f"\n  [red]Missing build tools on PATH:[/red] {', '.join(missing)}. "
            "Install the Arm GNU Toolchain (arm-none-eabi-gcc) and CMake and add them to PATH "
            "(or install STM32CubeIDE).\n"
        )
        raise typer.Exit(1)

    # A build directory per program keeps CubeIDE's own Debug/ build untouched.
    build_dir = cube_dir / "build" / program if board == DEFAULT_BOARD else cube_dir / "build" / board / program
    configure = [
        "cmake", "-S", str(cube_dir), "-B", str(build_dir),
        f"-DCMAKE_TOOLCHAIN_FILE={cube_dir / 'cubeide-gcc.cmake'}",
        "-DCMAKE_BUILD_TYPE=Debug",
        f"-DACTIVE_MODE={mode_macro(program)}",
    ]
    if board != DEFAULT_BOARD:
        configure.append(f"-DTRT_BOARD={board}")
    if shutil.which("ninja"):
        configure[1:1] = ["-G", "Ninja"]

    console.print(f"  [cyan]Building[/cyan] {program} for {BOARDS[board][1]} (TRT-Core included) in {build_dir}")
    run_checked(configure, "CMake configure failed")
    run_checked(["cmake", "--build", str(build_dir)], "Build failed")

    elf = next(build_dir.glob("*.elf"), None)
    if elf is None:
        console.print("\n  [red]Build finished but no .elf was produced.[/red]\n")
        raise typer.Exit(1)

    stored = artifact_path(cube_dir, program, board)
    stored.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(elf, stored)
    manifest = {
        "mode": program,
        "board": board,
        "elf": str(stored),
        "built_at": datetime.now(UTC).isoformat(timespec="seconds"),
    }
    (cube_dir / ARTIFACTS_SUBDIR / LATEST_MANIFEST).write_text(
        json.dumps(manifest, indent=2) + "\n", encoding="utf-8"
    )
    console.print(f"\n  [bold green]Built {program}.[/bold green] Artifact: {stored}")
    return stored


@app.command("arduino", help="Build an Arduino mode with the shared TRT-Core runtime")
def build_arduino(
    program: str = typer.Argument(..., metavar="MODE", help="Mode name, e.g. mode_0000_base"),
    board: str = typer.Option("uno", "--board", help="PlatformIO board ID (default: uno)"),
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
    if not _MODE_NAME.match(program) or program not in available:
        raise typer.BadParameter(f"Unknown Arduino mode '{program}'. Available: {', '.join(available) or 'none'}.")

    command = [
        sys.executable,
        str(core_dir / "tools" / "upload.py"),
        "--mode",
        program,
        "--board",
        board,
        "--build-only",
    ]
    run_checked(command, "Arduino build failed")
    console.print(f"  Flash it with: trt flash arduino {board} {program}\n")
