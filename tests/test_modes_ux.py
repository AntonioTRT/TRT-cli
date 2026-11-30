"""`trt list-modes stm32 [HWID]` and `trt board hwid-pins`: values come from the mode files, not CLI tables."""

from __future__ import annotations

import re
from pathlib import Path

import pytest
from typer.testing import CliRunner

from trt.cli import app
from trt.core.modes import HWID_PINS, parse_hwid_selector

runner = CliRunner(env={"COLUMNS": "100"})


def _project(tmp_path: Path) -> list[str]:
    cube_dir = tmp_path / "TRT-stm32" / "am modulation"
    modes = cube_dir / "Sources" / "modes"
    modes.mkdir(parents=True)
    (cube_dir / "CMakeLists.txt").write_text("project(trt01)\n", encoding="utf-8")
    (modes / "mode_0002_analog.c").write_text("// @mode-description: Reads analog channels.\n", encoding="utf-8")
    (modes / "mode_0005_display_i2c.c").write_text("// no tag here\n", encoding="utf-8")
    (modes / "mode_0007_future_widget.c").write_text("// @mode-description: A brand new mode.\n", encoding="utf-8")
    return ["--project-dir", str(tmp_path / "TRT-stm32")]


@pytest.mark.parametrize("text", ["0x02", "0X02", "0b0010", "0010", "0002", "2"])
def test_selector_forms_resolve_to_the_same_hwid(text: str) -> None:
    assert parse_hwid_selector(text) == 2


@pytest.mark.parametrize("text", ["", "0x", "0xZZ", "0b12", "abc", "0x10", "0b10000", "99"])
def test_selector_rejects_bad_values(text: str) -> None:
    with pytest.raises(ValueError):
        parse_hwid_selector(text)


def test_list_modes_table_is_derived_from_the_mode_files(tmp_path: Path) -> None:
    result = runner.invoke(app, ["list-modes", "stm32", *_project(tmp_path)])
    assert result.exit_code == 0, result.output
    lines = result.stdout.splitlines()
    assert lines[0].split() == ["MODE", "HWID", "HEX", "NAME"]
    assert [line.split(maxsplit=3) for line in lines[2:]] == [
        ["0002", "0b0010", "0x02", "Analog"],
        ["0005", "0b0101", "0x05", "Display I2C"],
        ["0007", "0b0111", "0x07", "Future Widget"],  # a new mode file appears with no CLI change
    ]


@pytest.mark.parametrize("selector", ["0x02", "0b0010", "0010", "0002"])
def test_list_modes_lookup_shows_the_description_from_the_mode_file(tmp_path: Path, selector: str) -> None:
    result = runner.invoke(app, ["list-modes", "stm32", selector, *_project(tmp_path)])
    assert result.exit_code == 0, result.output
    assert result.stdout.splitlines()[:3] == ["Mode: mode_0002_analog", "HWID: 0010", "Hex : 0x02"]
    assert "Reads analog channels." in result.stdout


def test_lookup_of_a_new_mode_uses_its_own_description(tmp_path: Path) -> None:
    result = runner.invoke(app, ["list-modes", "stm32", "0b0111", *_project(tmp_path)])
    assert "A brand new mode." in result.stdout


def test_lookup_without_description_says_how_to_add_one(tmp_path: Path) -> None:
    result = runner.invoke(app, ["list-modes", "stm32", "0x05", *_project(tmp_path)])
    assert result.exit_code == 0 and "@mode-description" in result.stdout


def test_lookup_errors(tmp_path: Path) -> None:
    project = _project(tmp_path)
    assert runner.invoke(app, ["list-modes", "stm32", "0x09", *project]).exit_code == 1  # no such mode
    assert runner.invoke(app, ["list-modes", "stm32", "nope", *project]).exit_code == 2  # not a HWID


def test_hwid_pins_needs_no_address_and_matches_the_pin_table() -> None:
    result = runner.invoke(app, ["board", "hwid-pins"])
    assert result.exit_code == 0, result.output
    rows = re.findall(r"^(\d)\s+(D\d)\s+(P\w+)$", result.stdout, flags=re.MULTILINE)
    assert rows == [(str(3 - i), pin, mcu) for i, (pin, mcu) in enumerate(HWID_PINS)]
    for text in ("Read order: D6 D5 D4 D3", "0010 -> mode_0002_analog", "VCC = 1", "3 identical samples"):
        assert text in result.stdout


def test_hwid_pins_is_listed_in_board_help() -> None:
    assert "hwid-pins" in runner.invoke(app, ["board", "--help"]).output


CORE_DOC = Path(__file__).resolve().parents[2] / "TRT-core" / "docs" / "hwid-and-firmware-update.md"


@pytest.mark.skipif(not CORE_DOC.is_file(), reason="TRT-core checkout not next to TRT-cli")
def test_pin_table_matches_the_trt_core_documentation() -> None:
    doc = CORE_DOC.read_text(encoding="utf-8")
    header = next(line for line in doc.splitlines() if line.startswith("| Pin |"))
    assert re.findall(r"(D\d) \((P\w+)\)", header) == list(HWID_PINS)
