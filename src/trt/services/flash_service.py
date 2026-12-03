"""Locate the board being flashed, before and after programming.

`trt flash stm32` programs the chip over SWD (ST-LINK), which tells nothing about TRT. To show the
target's HWID and to verify the result, this module finds the board on the TRT serial link: the
ST-LINK virtual COM port of a NUCLEO, or whatever port answers as an STM32 TRT board.
"""

from __future__ import annotations

import time

from trt.services.board_discovery_service import BoardDiscoveryService
from trt.services.board_summary import BoardSummary, summary_from_board

BASE_MODE = "mode_0000_base"
TARGET_FAMILY = "STM32"


class AmbiguousTargetError(RuntimeError):
    """More than one STM32 TRT board answered; the user must pick one with --port."""


def find_target(port: str | None = None) -> BoardSummary | None:
    """The STM32 TRT board to flash, or None when no TRT board answers (blank chip, broken image).

    With ``port`` only that port is probed. Without it, every serial port is probed and exactly one
    STM32 board must answer.
    """
    boards = BoardDiscoveryService().discover_serial([port] if port else None, include_chained=False)
    summaries = [summary_from_board(board) for board in boards]
    if port:
        return summaries[0] if summaries else None
    stm32 = [summary for summary in summaries if summary.family == TARGET_FAMILY]
    if len(stm32) > 1:
        ports = ", ".join(f"{summary.board_id} on {summary.port}" for summary in stm32)
        raise AmbiguousTargetError(f"Several STM32 boards answered ({ports}); choose one with --port")
    return stm32[0] if stm32 else None


def wait_for_target(port: str | None, timeout: float = 20.0, interval: float = 1.0) -> BoardSummary | None:
    """Probe until the freshly flashed board answers (it reboots after programming), or give up."""
    deadline = time.monotonic() + timeout
    while True:
        try:
            target = find_target(port)
        except AmbiguousTargetError:
            target = None
        if target is not None and target.hwid_read is not None:
            return target
        if time.monotonic() >= deadline:
            return target
        time.sleep(interval)
