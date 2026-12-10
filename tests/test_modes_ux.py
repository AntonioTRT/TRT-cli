"""`trt list-modes stm32 [HWID]` and `trt board hwid-pins`: values come from the mode files, not CLI tables."""

from __future__ import annotations

import re
from pathlib import Path

import pytest
from typer.testing import CliRunner

from trt.cli import app
from trt.core.modes import parse_hwid_selector, read_mode_description
from trt.core.platform_meta import hwid_pins, load_platform

runner = CliRunner(env={"COLUMNS": "100"})


def _project(tmp_path: Path) -> list[str]:
    cube_dir = tmp_path / "TRT-stm32" / "am modulation"
    modes = cube_dir / "Sources" / "modes"
    modes.mkdir(parents=True)
    (cube_dir / "CMakeLists.txt").write_text("project(trt01)\n", encoding="utf-8")
    (modes / "mode_0002_analog.c").write_text('const char mode_description[] = "Reads analog channels.";\n', encoding="utf-8")
    (modes / "mode_0005_display_i2c.c").write_text("// no description here\n", encoding="utf-8")
    (modes / "mode_0007_future_widget.c").write_text('const char mode_description[] = "A brand new mode.";\n', encoding="utf-8")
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
        ["0002", "0010", "0x02", "Analog"],
        ["0005", "0101", "0x05", "Display I2C"],
        ["0007", "0111", "0x07", "Future Widget"],  # a new mode file appears with no CLI change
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
    assert result.exit_code == 0 and "const char mode_description[]" in result.stdout


def test_description_constant_is_read_like_the_compiler_reads_it() -> None:
    source = (
        '#if ACTIVE_MODE == MODE_0002_ANALOG\n'
        '// @mode-description: an old comment is not read\n'
        'const char mode_description[] =\n'
        '    "Pulse train on \\"DAC\\" "\n'
        '    "channel 1.";\n'
        'const char mode_name[] = "mode_0002_analog";\n'
    )
    assert read_mode_description(source) == 'Pulse train on "DAC" channel 1.'
    assert read_mode_description('const char mode_name[] = "mode_0002_analog";') is None


def test_editing_the_description_updates_list_modes_and_help_boards(tmp_path: Path, monkeypatch) -> None:
    from trt.commands import help as help_module

    project = _project(tmp_path)
    cube_dir = tmp_path / "TRT-stm32" / "am modulation"
    monkeypatch.setattr(help_module, "resolve_cubeide_dir", lambda _project_dir: cube_dir)
    source = cube_dir / "Sources" / "modes" / "mode_0002_analog.c"
    for text in ("First text.", "Edited text."):
        source.write_text(f'const char mode_description[] =\n    "{text}";\n', encoding="utf-8")
        assert text in runner.invoke(app, ["list-modes", "stm32", "0010", *project]).stdout
        assert text in runner.invoke(app, ["help", "boards"]).stdout


def test_lookup_errors(tmp_path: Path) -> None:
    project = _project(tmp_path)
    assert runner.invoke(app, ["list-modes", "stm32", "0x09", *project]).exit_code == 1  # no such mode
    assert runner.invoke(app, ["list-modes", "stm32", "nope", *project]).exit_code == 2  # not a HWID

def _fake_core(tmp_path: Path, platform: str, tags: str) -> Path:
    core = tmp_path / "core"
    (core / "trt-core").mkdir(parents=True)
    runtime = core / "boards" / platform / "runtime"
    runtime.mkdir(parents=True)
    (runtime / f"{platform}_board_profile.h").write_text(f"#pragma once\n{tags}\nconstexpr int kX = 1;\n", encoding="utf-8")
    return core


def _pin_rows(output: str) -> list[tuple[str, str, str]]:
    return re.findall(r"^(\d)\s+(D\d)\s+(\S+)$", output, flags=re.MULTILINE)


def test_tags_are_parsed_from_a_profile(tmp_path: Path) -> None:
    core = _fake_core(tmp_path, "stm32", "// @hwid-pins: D3=PB3 D4=PB5 D5=PB4 D6=PB10\n// @board-id: 201\n// @board-id-pins: ADC0 resistor-ladder")
    tags = load_platform("stm32", core)
    assert tags == {"hwid-pins": "D3=PB3 D4=PB5 D5=PB4 D6=PB10", "board-id": "201", "board-id-pins": "ADC0 resistor-ladder"}
    assert hwid_pins(tags) == [(3, "D6", "PB10"), (2, "D5", "PB4"), (1, "D4", "PB5"), (0, "D3", "PB3")]


@pytest.mark.parametrize("value", ["", "D3=PB3", "D3=PB3 D4=PB5 D5=PB4 D6", "D3=PB3 D4=PB5 D5=PB4 D6=PB10 D7=PB1"])
def test_bad_hwid_pins_tags_are_rejected(value: str) -> None:
    with pytest.raises(ValueError):
        hwid_pins({"hwid-pins": value})
    with pytest.raises(ValueError):
        hwid_pins({})


def test_cli_output_matches_the_metadata_and_a_new_platform_needs_no_cli_change(tmp_path: Path) -> None:
    core = _fake_core(tmp_path, "riscv9000", "// @hwid-pins: D3=GPIO7 D4=GPIO8 D5=GPIO9 D6=GPIO10")
    result = runner.invoke(app, ["board", "hwid-pins", "--platform", "riscv9000", "--core-dir", str(core)])
    assert result.exit_code == 0, result.output
    assert "HWID Pins (riscv9000)" in result.stdout
    assert _pin_rows(result.stdout) == [("3", "D6", "GPIO10"), ("2", "D5", "GPIO9"), ("1", "D4", "GPIO8"), ("0", "D3", "GPIO7")]
    for text in ("Read order: D6 D5 D4 D3", "0010 -> mode_0002_analog", "VCC = 1", "3 identical samples"):
        assert text in result.stdout


def test_unknown_platform_and_missing_tag_are_reported(tmp_path: Path) -> None:
    core = _fake_core(tmp_path, "bare", "// no tags")
    unknown = runner.invoke(app, ["board", "hwid-pins", "--platform", "nope", "--core-dir", str(core)])
    assert unknown.exit_code == 1 and "bare" in unknown.output
    assert runner.invoke(app, ["board", "hwid-pins", "--platform", "bare", "--core-dir", str(core)]).exit_code == 1


def test_hwid_pins_is_listed_in_board_help() -> None:
    assert "hwid-pins" in runner.invoke(app, ["board", "--help"]).output


CORE = Path(__file__).resolve().parents[2] / "TRT-core"
needs_core = pytest.mark.skipif(not (CORE / "boards").is_dir(), reason="TRT-core checkout not next to TRT-cli")


@needs_core
@pytest.mark.parametrize("platform", ["stm32", "arduino", "esp32"])
def test_every_real_platform_declares_pins_and_the_cli_prints_them(platform: str) -> None:
    expected = hwid_pins(load_platform(platform, CORE))
    result = runner.invoke(app, ["board", "hwid-pins", "--platform", platform, "--core-dir", str(CORE)])
    assert result.exit_code == 0, result.output
    assert _pin_rows(result.stdout) == [(str(bit), pin, mcu) for bit, pin, mcu in expected]


@needs_core
def test_default_platform_is_stm32() -> None:
    assert runner.invoke(app, ["board", "hwid-pins"]).stdout == runner.invoke(
        app, ["board", "hwid-pins", "--platform", "stm32"]
    ).stdout


@needs_core
def test_stm32_tags_match_the_trt_core_documentation_and_profile_constants() -> None:
    doc = (CORE / "docs" / "hwid-and-firmware-update.md").read_text(encoding="utf-8")
    header = next(line for line in doc.splitlines() if line.startswith("| Pin |"))
    documented = re.findall(r"(D\d) \((P\w+)\)", header)  # D6 first
    assert [(pin, mcu) for _, pin, mcu in hwid_pins(load_platform("stm32", CORE))] == documented
    profile = (CORE / "boards" / "stm32" / "runtime" / "stm32_board_profile.h").read_text(encoding="utf-8")
    assert load_platform("stm32", CORE)["board-id"] == re.search(r"kBoardId = (\d+);", profile).group(1)
