from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

from typer.testing import CliRunner

from trt.cli import app
from trt.commands import build, flash

runner = CliRunner()


def _core(tmp_path: Path) -> Path:
    core = tmp_path / "TRT-core"
    modes = core / "TRT-arduino" / "modes"
    modes.mkdir(parents=True)
    (core / "tools").mkdir()
    (core / "tools" / "upload.py").write_text("# upload tool\n", encoding="utf-8")
    (modes / "mode_0000_base.ino").write_text(
        'const char mode_description[] =\n    "Recovery and maintenance "\n    "mode.";\n',  # split literal, as in TRT-core
        encoding="utf-8",
    )
    return core


def test_list_arduino_modes_and_mode_description(tmp_path: Path) -> None:
    core = _core(tmp_path)

    result = runner.invoke(app, ["list-modes", "arduino", "--project-dir", str(core)])
    assert result.exit_code == 0, result.output
    assert "0000   0000     0x00  Base" in result.output

    result = runner.invoke(app, ["list-modes", "arduino", "0000", "--project-dir", str(core)])
    assert result.exit_code == 0, result.output
    assert "Recovery and maintenance mode." in result.output


def test_build_arduino_calls_existing_upload_workflow(tmp_path: Path, monkeypatch) -> None:
    core = _core(tmp_path)
    calls: list[list[str]] = []

    def run(command: list[str], check: bool) -> SimpleNamespace:
        calls.append(command)
        return SimpleNamespace(returncode=0)

    monkeypatch.setattr(build.subprocess, "run", run)
    result = runner.invoke(
        app,
        ["build", "arduino", "mode_0000_base", "--project-dir", str(core)],
    )

    assert result.exit_code == 0, result.output
    assert len(calls) == 1
    assert calls[0][1:] == [
        str(core / "tools" / "upload.py"),
        "--mode",
        "mode_0000_base",
        "--board",
        "uno",
        "--build-only",
    ]


def test_flash_arduino_calls_existing_upload_workflow(tmp_path: Path, monkeypatch) -> None:
    core = _core(tmp_path)
    calls: list[list[str]] = []

    def run(command: list[str], check: bool) -> SimpleNamespace:
        calls.append(command)
        return SimpleNamespace(returncode=0)

    monkeypatch.setattr(flash.subprocess, "run", run)
    result = runner.invoke(
        app,
        ["flash", "arduino", "uno", "mode_0000_base", "--port", "COM7", "--project-dir", str(core)],
    )

    assert result.exit_code == 0, result.output
    assert calls[0][1:] == [
        str(core / "tools" / "upload.py"),
        "--mode",
        "mode_0000_base",
        "--board",
        "uno",
        "--upload-existing",
        "--port",
        "COM7",
    ]


def test_arduino_commands_reject_unknown_modes(tmp_path: Path) -> None:
    core = _core(tmp_path)
    build_result = runner.invoke(
        app,
        ["build", "arduino", "mode_0002_analog", "--project-dir", str(core)],
    )
    flash_result = runner.invoke(
        app,
        ["flash", "arduino", "uno", "mode_0002_analog", "--project-dir", str(core)],
    )
    assert build_result.exit_code == 2 and "Unknown Arduino mode" in build_result.output
    assert flash_result.exit_code == 2 and "Unknown Arduino mode" in flash_result.output
