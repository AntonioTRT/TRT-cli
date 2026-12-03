"""`trt flash stm32` (Base Mode) and `trt flash stm32 --upgrade` (Base Mode, then the HWID's mode)."""

from __future__ import annotations

import os
import time
from pathlib import Path
from types import SimpleNamespace

import pytest
from typer.testing import CliRunner

from trt.cli import app
from trt.commands import build, flash
from trt.services import flash_service
from trt.services.board_summary import BoardSummary

runner = CliRunner(env={"COLUMNS": "120"})


def _text(result) -> str:
    """Output with runs of spaces collapsed: table column widths depend on the longest label."""
    return " ".join(result.output.split())
MODES = ("mode_0000_base", "mode_0002_analog", "mode_0003_keypad", "mode_0012_blink")


class FakeBoard:
    """The board on the serial link; flashing an image changes what it reports."""

    present = True
    hwid: int | None = 0b0010
    installed: str | None = "mode_0012_blink"
    follows_flash = True  # False: the board keeps reporting the old mode (failed flash)

    @classmethod
    def summary(cls) -> BoardSummary | None:
        if not cls.present:
            return None
        return BoardSummary("201", "am-modulation", "STM32", "0.1.0", "000001", cls.installed, cls.hwid, "COM9")


@pytest.fixture()
def project(tmp_path: Path) -> Path:
    cube_dir = tmp_path / "TRT-stm32" / "am modulation"
    (cube_dir / "Sources" / "modes").mkdir(parents=True)
    (cube_dir / "CMakeLists.txt").write_text("project(trt01)\n", encoding="utf-8")
    for name in MODES:
        (cube_dir / "Sources" / "modes" / f"{name}.c").write_text("", encoding="utf-8")
    return cube_dir


@pytest.fixture()
def toolchain(monkeypatch: pytest.MonkeyPatch) -> dict[str, list[str]]:
    """Fake cmake / programmer. Returns the built and the flashed modes, in order."""
    FakeBoard.present, FakeBoard.hwid, FakeBoard.installed, FakeBoard.follows_flash = True, 0b0010, "mode_0012_blink", True
    calls: dict[str, list[str]] = {"built": [], "flashed": []}

    def fake_run(command: list[str], check: bool) -> SimpleNamespace:
        if command[:2] == ["cmake", "--build"]:
            out = Path(command[2])
            out.mkdir(parents=True, exist_ok=True)
            (out / "trt01.elf").write_text("elf", encoding="utf-8")
            calls["built"].append(out.name)
        elif command[0] == "STM32_Programmer_CLI":
            mode = Path(command[command.index("-w") + 1]).stem
            calls["flashed"].append(mode)
            if FakeBoard.follows_flash:
                FakeBoard.installed = mode
        return SimpleNamespace(returncode=0)

    tools = {"cmake", "arm-none-eabi-gcc", "STM32_Programmer_CLI"}
    for module in (build, flash):
        monkeypatch.setattr(module.subprocess, "run", fake_run)
        monkeypatch.setattr(module.shutil, "which", lambda tool: tool if tool in tools else None)
    monkeypatch.setattr(build, "cubeide_tool_dirs", list)
    monkeypatch.setattr(flash, "_detect_board", lambda: build.DEFAULT_BOARD)  # no ST-LINK in tests
    monkeypatch.setattr(flash, "find_target", lambda port=None: FakeBoard.summary())
    monkeypatch.setattr(flash, "wait_for_target", lambda port, timeout=20.0, interval=1.0: FakeBoard.summary())
    return calls


def _flash(project: Path, *args: str):
    return runner.invoke(app, ["flash", "stm32", *args, "--project-dir", str(project.parent)])


# --- trt flash stm32: Base Mode --------------------------------------------------------------------


def test_flash_without_mode_installs_base_mode(project: Path, toolchain: dict[str, list[str]]) -> None:
    result = _flash(project)
    assert result.exit_code == 0, result.output
    assert toolchain["built"] == ["mode_0000_base"]  # built because no build existed
    assert toolchain["flashed"] == ["mode_0000_base"]


def test_flash_shows_target_hwid_and_outcome_without_blocking(project: Path, toolchain: dict[str, list[str]]) -> None:
    result = _flash(project)
    out = _text(result)
    assert "Detected HWID 0010" in out
    assert "Installed mode mode_0012_blink (expects 1100)" in out
    assert "Selected mode mode_0000_base (expects 0000)" in out
    assert "MISMATCH" in out and "Base Mode is safe on any hardware" in out
    # after the reboot: what the board reports now, and the next step
    assert "0010 / 0000 MISMATCH" in out
    assert "Base Mode is running" in out and "trt board update 201" in out
    assert result.exit_code == 0  # informed, not blocked


def test_flash_on_bare_carrier_reports_match(project: Path, toolchain: dict[str, list[str]]) -> None:
    FakeBoard.hwid = 0
    result = _flash(project)
    assert "After flashing MATCH" in _text(result)
    assert "0000 / 0000 MATCH" in _text(result)
    assert "trt board update" not in result.output


def test_flash_of_blank_chip_shows_unknown_target(project: Path, toolchain: dict[str, list[str]]) -> None:
    FakeBoard.present = False
    result = _flash(project)
    assert result.exit_code == 0, result.output
    assert "no TRT board answered" in result.output
    assert "Detected HWID unknown" in _text(result)
    assert toolchain["flashed"] == ["mode_0000_base"]


def test_flash_reuses_an_up_to_date_build_and_rebuilds_a_stale_one(project: Path, toolchain: dict[str, list[str]]) -> None:
    assert _flash(project).exit_code == 0
    assert _flash(project).exit_code == 0
    assert toolchain["built"] == ["mode_0000_base"]  # second flash used the stored build
    source = project / "Sources" / "modes" / "mode_0000_base.c"
    future = time.time() + 5
    os.utime(source, (future, future))  # the source is now newer than the build
    assert _flash(project).exit_code == 0
    assert toolchain["built"] == ["mode_0000_base", "mode_0000_base"]


def test_flash_named_mode_for_development(project: Path, toolchain: dict[str, list[str]]) -> None:
    FakeBoard.installed = "mode_0000_base"
    result = _flash(project, "mode_0012_blink")
    assert result.exit_code == 0, result.output
    assert toolchain["flashed"] == ["mode_0012_blink"]
    assert "mode_0012_blink does not match the HWID" in result.output


def test_flash_rejects_names_that_are_not_current_modes(project: Path, toolchain: dict[str, list[str]]) -> None:
    stale = project / "artifacts" / "mode_0006_led"  # build left over from an older ID scheme
    stale.mkdir(parents=True)
    (stale / "mode_0006_led.elf").write_text("old", encoding="utf-8")
    result = _flash(project, "mode_0006_led")
    assert result.exit_code == 2
    assert "Unknown mode" in result.output
    assert toolchain["flashed"] == []


def test_flash_requires_the_programmer(project: Path, toolchain: dict[str, list[str]], monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(flash.shutil, "which", lambda tool: None)  # programmer missing, build tools present
    monkeypatch.setattr(build.shutil, "which", lambda tool: None if tool == "STM32_Programmer_CLI" else tool)
    result = _flash(project)
    assert result.exit_code == 1
    assert "STM32_Programmer_CLI not found" in result.output


# --- trt flash stm32 --upgrade ------------------------------------------------------------------------


def test_upgrade_installs_base_then_the_mode_matching_the_hwid(project: Path, toolchain: dict[str, list[str]]) -> None:
    result = _flash(project, "--upgrade")
    assert result.exit_code == 0, result.output
    assert toolchain["flashed"] == ["mode_0000_base", "mode_0002_analog"]
    assert "Then (--upgrade) mode_0002_analog" in _text(result)
    assert "HWID 0010 -> mode_0002_analog" in _text(result)
    assert "0010 / 0010 MATCH" in _text(result)
    assert "Upgraded and verified: mode_0002_analog is active." in result.output


def test_upgrade_uses_the_hwid_read_after_base_mode(project: Path, toolchain: dict[str, list[str]], monkeypatch: pytest.MonkeyPatch) -> None:
    # The board answered nothing before (blank chip); the mode comes from the HWID read after Base Mode.
    answers = iter([None])
    monkeypatch.setattr(flash, "find_target", lambda port=None: next(answers, None))
    FakeBoard.hwid = 0b0011
    result = _flash(project, "--upgrade")
    assert result.exit_code == 0, result.output
    assert toolchain["flashed"] == ["mode_0000_base", "mode_0003_keypad"]


def test_upgrade_on_bare_carrier_stops_at_base_mode(project: Path, toolchain: dict[str, list[str]]) -> None:
    FakeBoard.hwid = 0
    result = _flash(project, "--upgrade")
    assert result.exit_code == 0, result.output
    assert toolchain["flashed"] == ["mode_0000_base"]
    assert "Base Mode is the matching mode" in result.output


def test_upgrade_without_a_mode_for_the_hwid_leaves_base_mode(project: Path, toolchain: dict[str, list[str]]) -> None:
    FakeBoard.hwid = 0b0001  # self-describing module: no mode
    result = _flash(project, "--upgrade")
    assert result.exit_code == 1
    assert toolchain["flashed"] == ["mode_0000_base"]
    assert "No mode for HWID 0001" in result.output


def test_upgrade_fails_when_the_board_does_not_report_the_new_mode(project: Path, toolchain: dict[str, list[str]]) -> None:
    FakeBoard.follows_flash = False
    FakeBoard.installed = "mode_0000_base"
    result = _flash(project, "--upgrade")
    assert result.exit_code == 1
    assert "Verification failed" in result.output


def test_upgrade_fails_when_the_board_never_answers(project: Path, toolchain: dict[str, list[str]]) -> None:
    FakeBoard.present = False
    result = _flash(project, "--upgrade")
    assert result.exit_code == 1
    assert "did not report its HWID" in result.output
    assert toolchain["flashed"] == ["mode_0000_base"]


def test_upgrade_does_not_take_a_mode_name(project: Path, toolchain: dict[str, list[str]]) -> None:
    result = _flash(project, "mode_0002_analog", "--upgrade")
    assert result.exit_code == 2
    assert toolchain["flashed"] == []


# --- target selection -------------------------------------------------------------------------------


def _summary(board_id: str, family: str, port: str) -> SimpleNamespace:
    return SimpleNamespace(identity=SimpleNamespace(board_id=board_id), family=family, port=port)


def test_find_target_picks_the_single_stm32_board(monkeypatch: pytest.MonkeyPatch) -> None:
    boards = {"COM9": BoardSummary("201", "a", "STM32", "0.1.0", "1", None, 0, "COM9"),
              "COM4": BoardSummary("101", "b", "Arduino", "0.1.0", "1", None, None, "COM4")}
    probed: list[list[str] | None] = []

    class FakeDiscovery:
        def discover_serial(self, ports: list[str] | None = None, include_chained: bool = True) -> list[str]:
            probed.append(ports)
            return [port for port in boards if ports is None or port in ports]

    monkeypatch.setattr(flash_service, "BoardDiscoveryService", FakeDiscovery)
    monkeypatch.setattr(flash_service, "summary_from_board", lambda port: boards[port])
    assert flash_service.find_target().board_id == "201"
    assert flash_service.find_target("COM4").board_id == "101"  # --port: only that port is probed
    assert probed == [None, ["COM4"]]

    boards["COM7"] = BoardSummary("202", "c", "STM32", "0.1.0", "1", None, 0, "COM7")
    with pytest.raises(flash_service.AmbiguousTargetError, match="choose one with --port"):
        flash_service.find_target()
