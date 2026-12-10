"""TRT modes and the hardware ID (HWID) they are written for.

A firmware image is TRT-Core + Base Mode + one mode, named mode_<ID, 4 digits>_<name>. The mode ID
is the HWID of the daughter board it drives and is the same on every TRT platform. The board reads
its actual HWID from ID pins at boot; the installed mode matches the hardware when both are equal.
Mode 0000 is Base Mode: the recovery / maintenance runtime, used when no daughter board is fitted.
"""

from __future__ import annotations

import re
from enum import Enum

MODE_NAME = re.compile(r"^mode_(\d{4})_[a-z0-9_]+$")
HWID_BITS = 4  # ID pins on today's carrier: D3 (bit 0) .. D6 (bit 3)
BASE_MODE_ID = 0

# HWID family codes (TRT_CHAINING_SPEC_v0.1, D-09) and the standard modes that drive them.
# The mode ID equals the code and is common to every TRT platform (docs/modes.md in TRT-core).
STANDARD_MODES: dict[int, str] = {
    0: "Base Mode (no daughter board; recovery / maintenance)",
    2: "Analog family",
    3: "Keypad (switch matrix) family",
    4: "Encoder family",
    5: "I2C display (OLED)",
    6: "SPI display (TFT)",
    7: "Addressable LED (rings, strips)",
    12: "Blink / test (experimental, never in production)",
}
# HWID codes that never select a mode.
RESERVED_HWID: dict[int, str] = {
    1: "Self-describing module: read its descriptor",
    8: "Reserved family", 9: "Reserved family", 10: "Reserved family", 11: "Reserved family",
    13: "Experimental / custom",
    14: "Factory test fixture",
    15: "Fault or invalid (all lines high)",
}


# `const char mode_description[] = "..." "...";` in a mode's own source file (C or C++: STM32 .c,
# Arduino .ino, any future platform). Adjacent string literals are joined, as the compiler does.
_MODE_DESCRIPTION = re.compile(r'\bconst\s+char\s+mode_description\s*\[\s*\]\s*=\s*((?:"(?:[^"\\\n]|\\.)*"\s*)+);')
_C_STRING = re.compile(r'"((?:[^"\\\n]|\\.)*)"')


def read_mode_description(source: str) -> str | None:
    """What a mode does, from its `mode_description` constant (None if the source defines none)."""
    match = _MODE_DESCRIPTION.search(source)
    if match is None:
        return None
    text = "".join(_C_STRING.findall(match.group(1)))
    return re.sub(r"\\(.)", r"\1", text).strip() or None


def mode_id(mode: str | None) -> int | None:
    """Mode ID (= HWID it expects) from a mode name: mode_0002_analog -> 2; None if not mode_<ID>_*."""
    match = MODE_NAME.match(mode or "")
    return int(match.group(1)) if match else None


class HwidMatch(str, Enum):
    MATCH = "MATCH"
    MISMATCH = "MISMATCH"
    NO_HWID = "NO HWID"  # firmware does not report a HWID (predates HWID support)
    NO_MODE = "NO MODE"  # firmware declares no mode, or one not named mode_<ID>_*


def hwid_match(hwid_read: int | None, hwid_expected: int | None) -> HwidMatch:
    if hwid_read is None:
        return HwidMatch.NO_HWID
    if hwid_expected is None:
        return HwidMatch.NO_MODE
    return HwidMatch.MATCH if hwid_read == hwid_expected else HwidMatch.MISMATCH


def format_hwid(hwid: int | None) -> str:
    """HWID as the ID-pin pattern, most significant pin first: 2 -> 0010; unknown -> ----.

    The one representation of a HWID in every TRT-CLI screen. A value that does not fit the
    HWID_BITS ID pins (the wire field is 16 bits) is not a pin pattern and is shown in hex: 0x2A.
    """
    if hwid is None:
        return "-" * HWID_BITS
    if not 0 <= hwid < (1 << HWID_BITS):
        return f"0x{hwid:02X}"
    return format(hwid, f"0{HWID_BITS}b")


def describe_hwid(hwid: int | None) -> str:
    """Pin pattern with the hex value as a secondary form: 2 -> '0010 (0x02)'."""
    if hwid is None or not 0 <= hwid < (1 << HWID_BITS):
        return format_hwid(hwid)
    return f"{format_hwid(hwid)} (0x{hwid:02X})"




def parse_hwid_selector(text: str) -> int:
    """HWID (= mode ID) from user text: 0x02 (hex), 0b0010 (binary), 0010 (pin pattern) or 0002 (mode number).

    Plain digits made only of 0 and 1 are the binary pin pattern shown by `trt boards` (0010 -> 2);
    any other plain digits are the decimal mode number of the file name (0002 -> 2, 0012 -> 12).
    Raises ValueError for anything else or a value outside the HWID range.
    """
    value = text.strip().lower()
    try:
        if value.startswith("0x"):
            number = int(value[2:], 16)
        elif value.startswith("0b"):
            number = int(value[2:], 2)
        elif value.isdigit():
            number = int(value, 2 if set(value) <= {"0", "1"} else 10)
        else:
            raise ValueError
    except ValueError:
        raise ValueError(f"'{text}' is not a HWID: use 0x02, 0b0010, 0010 or the mode number 0002") from None
    if not 0 <= number < 1 << HWID_BITS:
        raise ValueError(f"HWID {text} is out of range (0..{(1 << HWID_BITS) - 1})")
    return number
