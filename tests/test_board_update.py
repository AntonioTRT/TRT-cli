"""HWID query and `trt board update`: firmware/HWID mismatch detection, update and verification."""

from __future__ import annotations

from pathlib import Path

import pytest
from typer.testing import CliRunner

from trt.cli import app
from trt.commands import build, flash
from trt.services import board_query_service, board_update_service
from trt.services.board_query_service import BoardQueryService, QueryUnsupportedError
from trt.transport.serial_transport import SerialTransport

runner = CliRunner()

DATA = 0x8003
NACK = 0x8002
UNSUPPORTED = b"\x00\x02"
APPS = ("mode_0000_base", "mode_0012_blink", "mode_0002_analog", "mode_0004_encoder", "mode_0016_siggen")
TOOLS: list[tuple[str, str | None]] = []  # (build, board profile) / (flash, ST-LINK serial) in call order


def _info(family: bytes) -> bytes:
    fields = {1: b"am-modulation", 2: b"STM32L073RZ", 3: bytes((0, 1, 0)), 4: b"\x01", 6: family}
    return bytes((len(fields),)) + b"".join(bytes((key, len(value))) + value for key, value in fields.items())


class FakeBoard:
    """What the board answers; `flash` changes the installed application like a real reflash."""

    hwid: int | None = 2
    program: str | None = "mode_0000_base"
    family: bytes = b"STM32"
    commands: list[int] = []


class FakeTransport:
    Frame = SerialTransport.Frame

    def __init__(self, port: str, baudrate: int = 115200, timeout: float = 1.0) -> None:
        self.port = port

    def exchange_command(self, command: int, board_id: str | int) -> SerialTransport.Frame:
        FakeBoard.commands.append(command)
        if command == 0x000B:
            reply = (NACK, UNSUPPORTED) if FakeBoard.hwid is None else (DATA, FakeBoard.hwid.to_bytes(2, "big"))
        elif command == 0x000A:
            reply = (NACK, UNSUPPORTED) if FakeBoard.program is None else (DATA, FakeBoard.program.encode())
        elif command == 0x0004:
            reply = (DATA, _info(FakeBoard.family))
        else:
            reply = (NACK, UNSUPPORTED)
        return self.Frame(board_id=int(str(board_id)), sequence_id=1, command=reply[0], payload=reply[1])

    def close(self) -> None:
        pass


@pytest.fixture()
def cube_dir(tmp_path: Path) -> Path:
    project = tmp_path / "TRT-stm32" / "am modulation"
    programs = project / "Sources" / "modes"
    programs.mkdir(parents=True)
    (project / "CMakeLists.txt").write_text("project(trt01)\n", encoding="utf-8")
    for name in APPS:
        (programs / f"{name}.c").write_text("", encoding="utf-8")
    return project


@pytest.fixture()
def toolchain(monkeypatch: pytest.MonkeyPatch) -> dict[str, list[str]]:
    """Fake build/flash; flashing installs the application on FakeBoard."""
    FakeBoard.hwid, FakeBoard.program, FakeBoard.family, FakeBoard.commands = 2, "mode_0000_base", b"STM32", []
    calls: dict[str, list[str]] = {"build": [], "flash": []}
    TOOLS.clear()

    def fake_build(cube: Path, program: str, board: str = build.DEFAULT_BOARD) -> Path:
        calls["build"].append(program)
        TOOLS.append(("build", board))
        return cube / "artifacts" / program / f"{program}.elf"

    def fake_flash(elf: Path, name: str, serial: str | None = None) -> None:
        calls["flash"].append(name)
        TOOLS.append(("flash", serial))
        FakeBoard.program = name

    monkeypatch.setattr(flash, "stlink_for_port", lambda port: f"SN-{port}")  # the probe behind that COM port
    monkeypatch.setattr(flash, "_detect_board", lambda serial=None: "nucleo-l476rg")  # chip read on that probe

    monkeypatch.setattr(build, "build_stm32_mode", fake_build)
    monkeypatch.setattr(flash, "flash_stm32_elf", fake_flash)
    monkeypatch.setattr(board_update_service, "SerialTransport", FakeTransport)
    monkeypatch.setattr(board_query_service, "SerialTransport", FakeTransport)
    resolve = lambda board_id, port=None: (str(int(board_id, 0)), port or "COM9", 115200)  # noqa: E731
    monkeypatch.setattr(board_update_service, "resolve_serial_connection", resolve)
    monkeypatch.setattr(board_query_service, "resolve_serial_connection", resolve)
    return calls


def _update(cube: Path, *args: str):
    return runner.invoke(app, ["board", "update", "201", *args, "--project-dir", str(cube)])


def test_mode_id_parses_application_names() -> None:
    assert build.mode_id("mode_0002_analog") == 2
    assert build.mode_id("mode_0000_base") == 0
    assert build.mode_id("app_0002_analog_family") is None
    assert build.mode_id("mode_2_short") is None


def test_mode_for_hwid(cube_dir: Path) -> None:
    assert build.mode_for_hwid(cube_dir, 2) == "mode_0002_analog"
    assert build.mode_for_hwid(cube_dir, 3) is None
    (cube_dir / "Sources" / "modes" / "mode_0002_other.c").write_text("", encoding="utf-8")
    with pytest.raises(ValueError, match="Several modes claim HWID 0010"):
        build.mode_for_hwid(cube_dir, 2)


def test_hwid_query(toolchain: dict[str, list[str]]) -> None:
    assert BoardQueryService().query("201", "hwid").value == "0010 (0x02)"
    FakeBoard.hwid = None
    with pytest.raises(QueryUnsupportedError):
        BoardQueryService().query("201", "hwid")


def test_update_does_nothing_when_application_matches(cube_dir: Path, toolchain: dict[str, list[str]]) -> None:
    FakeBoard.program = "mode_0002_analog"
    result = _update(cube_dir)
    assert result.exit_code == 0, result.output
    assert "MATCH" in result.output and "MISMATCH" not in result.output
    assert toolchain == {"build": [], "flash": []}


def test_check_reports_mismatch_without_flashing(cube_dir: Path, toolchain: dict[str, list[str]]) -> None:
    result = _update(cube_dir, "--check")
    assert result.exit_code == 1
    assert "MISMATCH" in result.output
    assert "mode_0002_analog" in result.output
    assert toolchain == {"build": [], "flash": []}
    assert FakeBoard.program == "mode_0000_base"


def test_update_builds_flashes_and_verifies(cube_dir: Path, toolchain: dict[str, list[str]]) -> None:
    result = _update(cube_dir)
    assert result.exit_code == 0, result.output
    assert toolchain == {"build": ["mode_0002_analog"], "flash": ["mode_0002_analog"]}
    assert "Updated and verified" in result.output


def test_update_fails_when_board_does_not_report_new_application(
    cube_dir: Path, toolchain: dict[str, list[str]], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(flash, "flash_stm32_elf", lambda elf, name, serial=None: None)  # flash "succeeds", nothing changes
    result = _update(cube_dir)
    assert result.exit_code == 1
    assert "Verification failed" in result.output


def test_update_explains_bootstrap_for_firmware_without_hwid(
    cube_dir: Path, toolchain: dict[str, list[str]]
) -> None:
    FakeBoard.hwid = None
    result = _update(cube_dir)
    assert result.exit_code == 2
    assert "trt build stm32 mode_0000_base" in result.output
    assert toolchain == {"build": [], "flash": []}


def test_update_rejects_hwid_without_application(cube_dir: Path, toolchain: dict[str, list[str]]) -> None:
    FakeBoard.hwid = 3
    result = _update(cube_dir)
    assert result.exit_code == 1
    assert "No mode for HWID 0011 (0x03)" in result.output
    assert toolchain == {"build": [], "flash": []}


def test_update_rejects_non_stm32_boards(cube_dir: Path, toolchain: dict[str, list[str]]) -> None:
    FakeBoard.family = b"Arduino"
    result = _update(cube_dir)
    assert result.exit_code == 1
    assert "STM32 only" in result.output


def test_update_builds_for_the_detected_board_and_flashes_its_own_probe(
    cube_dir: Path, toolchain: dict[str, list[str]]
) -> None:
    result = _update(cube_dir)
    assert result.exit_code == 0, result.output
    assert TOOLS == [("build", "nucleo-l476rg"), ("flash", "SN-COM9")]


def test_force_installs_the_requested_mode_and_reports_mismatch(cube_dir: Path, toolchain: dict[str, list[str]]) -> None:
    FakeBoard.program = "mode_0002_analog"  # MATCH for HWID 0010: a normal update would do nothing
    result = _update(cube_dir, "--force", "mode_0012_blink")
    assert result.exit_code == 0, result.output
    assert toolchain == {"build": ["mode_0012_blink"], "flash": ["mode_0012_blink"]}
    assert TOOLS == [("build", "nucleo-l476rg"), ("flash", "SN-COM9")]
    assert "MISMATCH" in result.output and "suspended" in result.output and "Base Mode only" in result.output
    assert "trt board update 201" in result.output


def test_force_with_the_hwid_mode_reports_match(cube_dir: Path, toolchain: dict[str, list[str]]) -> None:
    result = _update(cube_dir, "--force", "mode_0002_analog")
    assert result.exit_code == 0, result.output
    assert toolchain["flash"] == ["mode_0002_analog"]
    assert "MATCH - mode_0002_analog installed, verified and running" in result.output


def test_force_of_a_mode_without_hwid_code(cube_dir: Path, toolchain: dict[str, list[str]]) -> None:
    result = _update(cube_dir, "--force", "mode_0016_siggen")
    assert result.exit_code == 0, result.output
    assert "outside the HWID range" in result.output


def test_force_rejects_an_unknown_mode(cube_dir: Path, toolchain: dict[str, list[str]]) -> None:
    for mode in ("mode_0099_nothing", "blink"):
        result = _update(cube_dir, "--force", mode)
        assert result.exit_code == 2
        assert f"Unknown mode '{mode}'" in result.output
    assert toolchain == {"build": [], "flash": []}


def test_force_cannot_be_combined_with_check(cube_dir: Path, toolchain: dict[str, list[str]]) -> None:
    result = _update(cube_dir, "--check", "--force", "mode_0012_blink")
    assert result.exit_code == 2
    assert toolchain == {"build": [], "flash": []}


def test_force_fails_when_the_board_does_not_report_the_mode(
    cube_dir: Path, toolchain: dict[str, list[str]], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(flash, "flash_stm32_elf", lambda elf, name, serial=None: None)
    result = _update(cube_dir, "--force", "mode_0012_blink")
    assert result.exit_code == 1
    assert "Verification failed" in result.output


def test_a_chained_board_is_never_flashed_through_its_master(cube_dir: Path, toolchain: dict[str, list[str]]) -> None:
    for extra in ([], ["--force", "mode_0012_blink"]):
        result = runner.invoke(app, ["board", "update", "202", *extra, "--project-dir", str(cube_dir)])
        assert result.exit_code == 1
        assert "chained over I2C" in result.output
    assert toolchain == {"build": [], "flash": []}


def test_stlink_for_port_uses_the_probe_behind_the_com_port(monkeypatch: pytest.MonkeyPatch) -> None:
    from types import SimpleNamespace

    from serial.tools import list_ports

    ports = [SimpleNamespace(device="COM10", serial_number="0670FF554852707267083542")]
    monkeypatch.setattr(list_ports, "comports", lambda: ports)
    monkeypatch.setattr(flash.shutil, "which", lambda name: "STM32_Programmer_CLI")
    listed = "ST-Link Probe 0 :\n   ST-LINK SN  : 0670FF554852707267083542\n"
    monkeypatch.setattr(flash.subprocess, "check_output", lambda *args, **kwargs: listed)
    assert flash.stlink_for_port("COM10") == "0670FF554852707267083542"
    assert flash.stlink_for_port("COM3") is None  # no such port: the first probe, as before
    monkeypatch.setattr(flash.subprocess, "check_output", lambda *args, **kwargs: "no probe")
    assert flash.stlink_for_port("COM10") is None  # serial not a listed probe: no sn=
