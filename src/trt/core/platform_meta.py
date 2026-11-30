"""Platform metadata owned by TRT-Core: `// @tag: value` lines in boards/<platform>/runtime/*_board_profile.h.

TRT-CLI keeps no per-platform tables. Adding a platform to TRT-Core (a new boards/<platform>/runtime
profile header with the tags) makes it available here with no CLI change. Tags today:
    @hwid-pins      D3=PB3 D4=PB5 D5=PB4 D6=PB10   <Arduino pin>=<MCU pin>, HWID bit 0 first
    @board-id       201
    @board-id-pins  free text (future `trt board board-id-pins`, same reader)
"""

from __future__ import annotations

import re
from pathlib import Path

from trt.core.modes import HWID_BITS

DEFAULT_PLATFORM = "stm32"
PROFILE_GLOB = "boards/*/runtime/*_board_profile.h"
_TAG = re.compile(r"^\s*//\s*@([a-z][a-z0-9-]*):[ \t]*(.*?)\s*$", re.MULTILINE)


def find_core_dir(explicit: Path | None = None) -> Path:
    """The TRT-core checkout: --core-dir, else the working directory or the folder next to TRT-CLI."""
    roots = [explicit.resolve()] if explicit is not None else [
        Path.cwd(), Path.cwd() / "TRT-core", Path(__file__).resolve().parents[4] / "TRT-core",
    ]
    for root in roots:
        if (root / "boards").is_dir() and (root / "trt-core").is_dir():
            return root
    raise FileNotFoundError("Could not locate the TRT-core checkout (boards/ and trt-core/). Use --core-dir.")


def platform_profiles(core_dir: Path) -> dict[str, Path]:
    """Platform name (the boards/<platform> folder) -> its profile header."""
    return {path.parents[1].name: path for path in sorted(core_dir.glob(PROFILE_GLOB))}


def read_tags(path: Path) -> dict[str, str]:
    """All `// @tag: value` lines of a file (the first one wins when a tag is repeated)."""
    tags: dict[str, str] = {}
    for name, value in _TAG.findall(path.read_text(encoding="utf-8")):
        tags.setdefault(name, value)
    return tags


def load_platform(platform: str, core_dir: Path | None = None) -> dict[str, str]:
    """The metadata tags of one platform. FileNotFoundError / KeyError / ValueError carry a user message."""
    core = find_core_dir(core_dir)
    profiles = platform_profiles(core)
    if platform not in profiles:
        raise KeyError(f"Unknown platform '{platform}'. In TRT-core: {', '.join(profiles) or 'none'}")
    return read_tags(profiles[platform])


def hwid_pins(tags: dict[str, str]) -> list[tuple[int, str, str]]:
    """(HWID bit, Arduino pin, MCU pin) from @hwid-pins, most significant bit first."""
    value = tags.get("hwid-pins")
    if value is None:
        raise ValueError("this platform's profile declares no @hwid-pins")
    pins = [item.partition("=")[::2] for item in value.split()]
    if len(pins) != HWID_BITS or any(not name or not mcu for name, mcu in pins):
        raise ValueError(f"@hwid-pins needs {HWID_BITS} entries like D3=PB3, got: {value!r}")
    return [(bit, name, mcu) for bit, (name, mcu) in reversed(list(enumerate(pins)))]
