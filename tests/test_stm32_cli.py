from __future__ import annotations

import json
import struct
from pathlib import Path
from types import SimpleNamespace

import pytest
import typer
from typer.testing import CliRunner

import trt.transport.serial_transport as serial_transport_module
from trt.cli import app
from trt.commands import build, flash, stm32
from trt.repositories import board_cache
from trt.services import board_discovery_service
from trt.services.board_summary import summary_from_board
from trt.transport.serial_transport import SerialTransport

runner = CliRunner()


def _info_payload() -> bytes:
    fields = [
        (0x01, b"NUCLEO-L073RZ"),
        (0x02, b"unspecified"),
        (0x03, bytes((0, 1, 0))),
        (0x04, bytes((1,))),
        (0x05, b"NUCLEO-L073RZ"),
    ]
    return bytes((len(fields),)) + b"".join(
        bytes((identifier, len(value))) + value for identifier, value in fields
    )


class FakeSerialTransport:
    Frame = SerialTransport.Frame

    def __init__(self, port: str, baudrate: int, timeout: float) -> None:
        self.port = port
        self.baudrate = baudrate
        self.timeout = timeout
        self.commands: list[int] = []
        self.closed = False

    @staticmethod
    def available_ports() -> list[str]:
        return ["COM8"]

    def exchange_command(self, command: int, board_id: str) -> SerialTransport.Frame:
        self.commands.append(command)
        payloads = {
            0x0001: b"",
            0x0002: bytes((0, 1, 0)),
            0x0003: b"unspecified",
            0x0004: _info_payload(),
            0x0005: b"\x01",
            0x0006: bytes((4, 0, 1, 0, 2, 0, 5, 0, 9)),
        }
        response_id = 0x8001 if command == 0x0001 else 0x8003
        return self.Frame(
            board_id=int(board_id, 0),
            sequence_id=len(self.commands),
            command=response_id,
            payload=payloads[command],
        )

    def close(self) -> None:
        self.closed = True


class FakeStm32Transport:
    Frame = SerialTransport.Frame
    requested_baudrates: list[int] = []
    commands: list[int] = []

    def __init__(self, port: str, baudrate: int, timeout: float = 1.0) -> None:
        self.port = port
        self.baudrate = baudrate
        self.closed = False
        self.requested_baudrates.append(baudrate)

    @staticmethod
    def available_ports() -> list[str]:
        return ["COM7"]

    def exchange_command(self, command: int, board_id: str) -> SerialTransport.Frame:
        self.commands.append(command)
        responses = {
            0x0001: (0x8001, b""),
            0x0002: (0x8003, bytes((0, 1, 0))),
            0x0003: (0x8003, b"unspecified"),
            0x0004: (0x8003, _info_payload()),
            0x0006: (0x8003, bytes((4, 0, 1, 0, 2, 0, 5, 0, 9))),
            0x0007: (0x8003, b"000123"),
        }
        # Firmware before HWID/ACTIVE_PROGRAM answers NACK ERROR_UNSUPPORTED_COMMAND.
        response_id, payload = responses.get(command, (0x8002, b"\x00\x02"))
        return self.Frame(
            board_id=int(board_id, 0),
            sequence_id=len(self.commands),
            command=response_id,
            payload=payload,
        )

    def decode_capabilities(self, payload: bytes):
        return SerialTransport(port=self.port).decode_capabilities(payload)

    def close(self) -> None:
        self.closed = True


def test_v01_frame_uses_zero_crc_and_big_endian_fields() -> None:
    transport = SerialTransport(port="COM1")
    frame = transport._encode_frame(board_id=2, sequence_id=1, command=1)
    assert frame == bytes.fromhex("AA55010000020001000100000000")
    assert struct.unpack(">HHHH", frame[4:12]) == (2, 1, 1, 0)


def test_v01_frame_decoder_rejects_mismatched_length() -> None:
    transport = SerialTransport(port="COM1")
    with pytest.raises(ValueError, match="payload length"):
        transport._decode_frame(bytes.fromhex("AA55010000020001000100010000"))


def test_serial_transport_sends_and_receives_v01_ack(monkeypatch: pytest.MonkeyPatch) -> None:
    class SimulatedConnection:
        is_open = True

        def __init__(self) -> None:
            self.pending = b""
            self.request = b""

        def reset_input_buffer(self) -> None:
            self.pending = b""

        def write(self, request: bytes) -> None:
            self.request = request
            board_id, sequence_id, command, _ = struct.unpack(">HHHH", request[4:12])
            assert command == 0x0001
            self.pending = (
                b"\xaa\x55\x01\x00"
                + struct.pack(">HHHH", board_id, sequence_id, 0x8001, 0)
                + b"\x00\x00"
            )

        def flush(self) -> None:
            return None

        def read(self, length: int) -> bytes:
            result, self.pending = self.pending[:length], self.pending[length:]
            return result

    connection = SimulatedConnection()
    serial_arguments: dict[str, object] = {}

    def open_serial(*args: object, **kwargs: object) -> SimulatedConnection:
        serial_arguments.update(kwargs)
        return connection

    fake_serial = SimpleNamespace(
        EIGHTBITS=8,
        PARITY_NONE="N",
        STOPBITS_ONE=1,
        Serial=open_serial,
    )
    monkeypatch.setattr(serial_transport_module, "serial", fake_serial)

    response = SerialTransport(port="COM1").exchange_command(0x0001, "0x0002")

    assert response.command == 0x8001
    assert response.payload == b""
    assert connection.request == bytes.fromhex("AA55010000020001000100000000")
    assert serial_arguments == {
        "bytesize": 8,
        "parity": "N",
        "stopbits": 1,
        "timeout": 1.0,
        "write_timeout": 1.0,
    }


def test_capability_decoder_accepts_v01_identifier_list() -> None:
    capabilities = SerialTransport(port="COM1")._decode_capabilities(
        bytes((4, 0, 1, 0, 2, 0, 5, 0, 9))
    )
    assert capabilities.system is True
    assert capabilities.gpio is True
    assert capabilities.dac is True
    assert capabilities.led is True
    assert capabilities.pwm is False


class _StubDiscovery:
    """Stands in for BoardDiscoveryService; ``boards`` is a list of (board_id, port, board_type)."""

    boards: list[tuple[str, str, str]] = []
    probed: list[list[str] | None] = []

    def discover_serial(self, ports: list[str] | None = None, include_chained: bool = True):
        type(self).probed.append(ports)
        return [
            SimpleNamespace(
                identity=SimpleNamespace(board_id=board_id),
                transport=SimpleNamespace(port=port),
                metadata={"board_type": board_type},
            )
            for board_id, port, board_type in type(self).boards
        ]


def _stub_discovery(monkeypatch: pytest.MonkeyPatch, boards: list[tuple[str, str, str]]) -> None:
    _StubDiscovery.boards = boards
    _StubDiscovery.probed = []
    monkeypatch.setattr(stm32, "BoardDiscoveryService", _StubDiscovery)


def test_stm32_test_scans_ports_and_checks_all_commands(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(stm32, "SerialTransport", FakeSerialTransport)
    _stub_discovery(monkeypatch, [])
    result = runner.invoke(app, ["stm32", "test"])
    assert result.exit_code == 0, result.stdout
    assert "COM8" in result.stdout
    assert "ACK (0x8001)" in result.stdout
    assert "NUCLEO-L073RZ" in result.stdout
    assert "SYSTEM, GPIO, DAC, LED" in result.stdout


def test_stm32_test_fails_on_unexpected_ping_response(monkeypatch: pytest.MonkeyPatch) -> None:
    class BadPingTransport(FakeSerialTransport):
        def exchange_command(self, command: int, board_id: str) -> SerialTransport.Frame:
            response = super().exchange_command(command, board_id)
            if command == 1:
                return self.Frame(response.board_id, response.sequence_id, 0x8003, b"PONG")
            return response

    monkeypatch.setattr(stm32, "SerialTransport", BadPingTransport)
    _stub_discovery(monkeypatch, [])
    result = runner.invoke(app, ["stm32", "test", "--port", "COM8"])
    assert result.exit_code == 1
    assert "expected 0x8001" in result.stdout


def test_stm32_test_uses_discovered_board_address(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(stm32, "SerialTransport", FakeSerialTransport)
    _stub_discovery(monkeypatch, [("201", "COM8", "STM32")])
    result = runner.invoke(app, ["stm32", "test"])
    assert result.exit_code == 0, result.stdout
    assert "Discovered board 201 on COM8" in result.stdout
    assert _StubDiscovery.probed == [["COM8"]]


def test_stm32_test_explicit_board_id_skips_discovery(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(stm32, "SerialTransport", FakeSerialTransport)
    _stub_discovery(monkeypatch, [("101", "COM9", "Arduino")])
    result = runner.invoke(app, ["stm32", "test", "--board-id", "201"])
    assert result.exit_code == 0, result.stdout
    assert _StubDiscovery.probed == []
    assert "Discovered" not in result.stdout


def test_stm32_test_prefers_the_single_stm32_among_several(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(stm32, "SerialTransport", FakeSerialTransport)
    _stub_discovery(monkeypatch, [("101", "COM9", "Arduino"), ("201", "COM8", "STM32")])
    result = runner.invoke(app, ["stm32", "test"])
    assert result.exit_code == 0, result.stdout
    assert "Discovered board 201 on COM8" in result.stdout


def test_stm32_test_refuses_to_guess_between_several_boards(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(stm32, "SerialTransport", FakeSerialTransport)
    _stub_discovery(monkeypatch, [("201", "COM8", "STM32"), ("202", "COM9", "STM32")])
    result = runner.invoke(app, ["stm32", "test"])
    assert result.exit_code == 2
    assert "--board-id" in result.stdout
    assert "201" in result.stdout and "202" in result.stdout


def test_flash_stm32_invokes_platformio_upload(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    project_dir = tmp_path / "TRT-stm32"
    project_dir.mkdir()
    (project_dir / "platformio.ini").write_text("[platformio]\n", encoding="utf-8")
    called: list[list[str]] = []

    def fake_run(command: list[str], check: bool) -> SimpleNamespace:
        called.append(command)
        assert check is False
        return SimpleNamespace(returncode=0)

    monkeypatch.setattr(flash.subprocess, "run", fake_run)
    result = runner.invoke(
        app,
        ["flash", "stm32", "--platformio", "--project-dir", str(project_dir), "--port", "COM8"],
    )
    assert result.exit_code == 0, result.stdout
    assert called[0][-5:] == [
        str(project_dir.resolve()),
        "-t",
        "upload",
        "--upload-port",
        "COM8",
    ]


def test_flash_stm32_propagates_platformio_failure(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    project_dir = tmp_path / "TRT-stm32"
    project_dir.mkdir()
    (project_dir / "platformio.ini").write_text("[platformio]\n", encoding="utf-8")
    monkeypatch.setattr(
        flash.subprocess,
        "run",
        lambda command, check: SimpleNamespace(returncode=2),
    )
    result = runner.invoke(app, ["flash", "stm32", "--platformio", "--project-dir", str(project_dir)])
    assert result.exit_code == 2
    assert "upload failed" in result.stdout


def _cubeide_project(tmp_path: Path) -> Path:
    cube_dir = tmp_path / "TRT-stm32" / "am modulation"
    programs = cube_dir / "Sources" / "modes"
    programs.mkdir(parents=True)
    (cube_dir / "CMakeLists.txt").write_text("project(trt01)\n", encoding="utf-8")
    for name in ("mode_0012_blink", "mode_0002_analog"):
        (programs / f"{name}.c").write_text("", encoding="utf-8")
    return cube_dir


def _fake_toolchain(monkeypatch: pytest.MonkeyPatch, tools: set[str]) -> list[list[str]]:
    called: list[list[str]] = []

    def fake_run(command: list[str], check: bool) -> SimpleNamespace:
        called.append(command)
        if command[:2] == ["cmake", "--build"]:
            Path(command[2]).mkdir(parents=True, exist_ok=True)
            (Path(command[2]) / "trt01.elf").write_text("elf:" + Path(command[2]).name, encoding="utf-8")
        return SimpleNamespace(returncode=0)

    monkeypatch.setattr(build.subprocess, "run", fake_run)
    monkeypatch.setattr(flash.subprocess, "run", fake_run)
    monkeypatch.setattr(build.shutil, "which", lambda tool: tool if tool in tools else None)
    monkeypatch.setattr(build, "cubeide_tool_dirs", list)
    monkeypatch.setattr(flash.shutil, "which", lambda tool: tool if tool in tools else None)
    monkeypatch.setattr(flash, "_detect_board", lambda: build.DEFAULT_BOARD)  # no ST-LINK in tests
    return called


def _build(program: str, tmp_path: Path):
    return runner.invoke(app, ["build", "stm32", program, "--project-dir", str(tmp_path / "TRT-stm32")])


def _flash(tmp_path: Path, *args: str):
    return runner.invoke(app, ["flash", "stm32", *args, "--project-dir", str(tmp_path / "TRT-stm32")])


def test_build_stores_artifact_and_does_not_flash(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    cube_dir = _cubeide_project(tmp_path)
    called = _fake_toolchain(
        monkeypatch, {"cmake", "arm-none-eabi-gcc", "ninja", "STM32_Programmer_CLI"}
    )
    result = _build("mode_0002_analog", tmp_path)
    assert result.exit_code == 0, result.stdout
    configure, build_cmd = called
    assert "-DACTIVE_MODE=MODE_0002_ANALOG" in configure
    assert configure[1:3] == ["-G", "Ninja"]
    assert build_cmd[:2] == ["cmake", "--build"]
    assert all("STM32_Programmer_CLI" not in command[0] for command in called)
    stored = cube_dir / "artifacts" / "mode_0002_analog" / "mode_0002_analog.elf"
    assert stored.read_text(encoding="utf-8") == "elf:mode_0002_analog"
    manifest = json.loads((cube_dir / "artifacts" / "latest.json").read_text(encoding="utf-8"))
    assert manifest["mode"] == "mode_0002_analog"


def test_build_rejects_unknown_program(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    _cubeide_project(tmp_path)
    called = _fake_toolchain(monkeypatch, {"cmake", "arm-none-eabi-gcc"})
    result = _build("mode_9999_nope", tmp_path)
    assert result.exit_code != 0
    assert "mode_0012_blink" in result.output
    assert called == []


def test_build_reports_missing_toolchain(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    _cubeide_project(tmp_path)
    called = _fake_toolchain(monkeypatch, set())
    result = _build("mode_0012_blink", tmp_path)
    assert result.exit_code == 1
    assert "Missing build tools" in result.stdout
    assert called == []


# The CubeIDE flash workflow (Base Mode, --upgrade, named modes) is tested in test_flash_workflow.py.


def test_discovery_handshakes_and_persists_stm32_port(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    FakeStm32Transport.commands = []
    FakeStm32Transport.requested_baudrates = []
    cache = tmp_path / "boards.json"
    monkeypatch.setattr(board_cache, "cache_path", lambda: cache)
    monkeypatch.setattr(board_discovery_service, "SerialTransport", FakeStm32Transport)

    service = board_discovery_service.BoardDiscoveryService()
    discovered = service.discover_serial()

    assert len(discovered) == 1
    board = discovered[0]
    assert board.identity.board_id == "2"
    assert board.metadata["board_type"] == "NUCLEO-L073RZ"
    assert board.transport is not None
    assert board.transport.port == "COM7"
    assert board.transport.baudrate == 115200
    assert FakeStm32Transport.commands == [1, 3, 4, 6, 2, 7, 0x000B, 0x000A, 0x0021]  # 0x0021: chain table
    assert board.metadata["hwid"] == "" and board.metadata["active_mode"] == ""
    assert FakeStm32Transport.requested_baudrates == [115200]
    assert board_cache.load_serial_connections() == {
        "2": {"port": "COM7", "baudrate": 115200}
    }


def test_arduino_discovery_reuses_serial_port_after_initial_reset_timeout(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    class ResettingArduinoTransport(SerialTransport):
        Frame = SerialTransport.Frame
        instances: list[ResettingArduinoTransport] = []

        def __init__(self, port: str, baudrate: int, timeout: float = 1.0) -> None:
            self.port = port
            self.closed = False
            self.commands: list[int] = []
            self.instances.append(self)

        @staticmethod
        def available_ports() -> list[str]:
            return ["COM6"]

        def exchange_command(self, command: int, board_id: str) -> SerialTransport.Frame:
            self.commands.append(command)
            if command == 0x0001:
                raise TimeoutError("Uno reset during initial probe")
            responses = {
                0x0002: (0x8003, bytes((0, 1, 0))),
                0x0003: (0x8003, b"unspecified"),
                0x0004: (0x8003, _info_payload()),
                0x0006: (0x8003, bytes((1, 0, 1))),
                0x0007: (0x8003, b"000007"),
                0x000A: (0x8002, b"\x00\x02"),
                0x000B: (0x8002, b"\x00\x02"),
            }
            response_id, payload = responses[command]
            return self.Frame(
                board_id=101,
                sequence_id=len(self.commands),
                command=response_id,
                payload=payload,
            )

        def decode_capabilities(self, payload: bytes):
            return SerialTransport(port=self.port).decode_capabilities(payload)

        def wait_for_event(self, timeout: float) -> bool:
            return False  # this older image sends no heartbeat

        def close(self) -> None:
            self.closed = True

    ResettingArduinoTransport.instances = []
    monkeypatch.setattr(board_discovery_service, "SerialTransport", ResettingArduinoTransport)

    boards = board_discovery_service.BoardDiscoveryService().discover_serial(["COM6"])

    assert len(boards) == 1
    assert boards[0].identity.board_id == "101"
    assert len(ResettingArduinoTransport.instances) == 1
    transport = ResettingArduinoTransport.instances[0]
    assert transport.commands[:5] == [0x0001, 0x0003, 0x0002, 0x0006, 0x0007]
    assert transport.closed


def test_discovery_retries_ping_after_the_boot_heartbeat(monkeypatch: pytest.MonkeyPatch) -> None:
    # Opening the port resets an Uno: the first PING reaches the bootloader and is lost. The board's
    # first heartbeat says it has booted, so discovery asks again on the same open port.
    class BootingTransport(FakeStm32Transport):
        pings = 0
        waited: list[float] = []

        def exchange_command(self, command: int, board_id: str) -> SerialTransport.Frame:
            if command == 0x0001:
                BootingTransport.pings += 1
                if BootingTransport.pings == 1:
                    raise TimeoutError("request lost in the bootloader")
            return super().exchange_command(command, board_id)

        def wait_for_event(self, timeout: float) -> bool:
            BootingTransport.waited.append(timeout)
            return True

        def close(self) -> None:
            pass

    FakeStm32Transport.commands = []
    BootingTransport.pings, BootingTransport.waited = 0, []
    monkeypatch.setattr(board_discovery_service, "SerialTransport", BootingTransport)
    boards = board_discovery_service.BoardDiscoveryService().discover_serial(["COM6"])
    assert [board.identity.board_id for board in boards] == ["2"]
    assert BootingTransport.pings == 2
    assert BootingTransport.waited == [board_discovery_service._BOOT_WAIT_S]


def test_board_info_resolves_cached_stm32_port_and_shows_v01_data(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    FakeStm32Transport.commands = []
    FakeStm32Transport.requested_baudrates = []
    cache = tmp_path / "boards.json"
    cache.write_text(
        '{"boards":{"2":{"port":"COM7","baudrate":115200}}}',
        encoding="utf-8",
    )
    monkeypatch.setattr(board_cache, "cache_path", lambda: cache)
    monkeypatch.setattr(serial_transport_module, "SerialTransport", FakeStm32Transport)

    result = runner.invoke(app, ["board", "info", "2"])

    assert result.exit_code == 0, result.stdout
    assert "NUCLEO-L073RZ" in result.stdout
    assert "Revision" in result.stdout and "unspecified" in result.stdout
    assert "Capabilities" in result.stdout
    assert "SYSTEM, GPIO, DAC, LED" in result.stdout
    assert "NO HWID" in result.stdout  # this firmware predates HWID support
    assert FakeStm32Transport.commands == [1, 3, 4, 6, 2, 7, 0x000B, 0x000A]
    assert FakeStm32Transport.requested_baudrates == [115200]


def test_list_modes_discovers_every_mode_file(tmp_path: Path) -> None:
    cube_dir = _cubeide_project(tmp_path)
    (cube_dir / "Sources" / "modes" / "mode_0004_encoder.c").write_text("", encoding="utf-8")
    (cube_dir / "Sources" / "modes" / "helper.c").write_text("", encoding="utf-8")
    (cube_dir / "Sources" / "modes" / "mode_misnamed.c").write_text("", encoding="utf-8")
    (cube_dir / "Sources" / "modes" / "mode_0005_notes.txt").write_text("", encoding="utf-8")
    result = runner.invoke(
        app, ["list-modes", "stm32", "--project-dir", str(tmp_path / "TRT-stm32")]
    )
    assert result.exit_code == 0, result.output
    rows = [line.split()[0] for line in result.stdout.splitlines()[2:]]
    assert rows == ["0002", "0004", "0012"]  # one table row per mode file, sorted by mode ID


def test_list_modes_fails_when_no_modes(tmp_path: Path) -> None:
    cube_dir = _cubeide_project(tmp_path)
    for source in (cube_dir / "Sources" / "modes").glob("*.c"):
        source.unlink()
    result = runner.invoke(
        app, ["list-modes", "stm32", "--project-dir", str(tmp_path / "TRT-stm32")]
    )
    assert result.exit_code == 1
    assert "No STM32 modes found" in result.output


def test_list_modes_does_not_run_build_tools(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _cubeide_project(tmp_path)
    called = _fake_toolchain(monkeypatch, {"cmake", "arm-none-eabi-gcc"})
    result = runner.invoke(
        app, ["list-modes", "stm32", "--project-dir", str(tmp_path / "TRT-stm32")]
    )
    assert result.exit_code == 0
    assert called == []
    assert not (tmp_path / "TRT-stm32" / "am modulation" / "artifacts").exists()


def test_build_for_l476rg_selects_board_and_keeps_artifacts_apart(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    cube_dir = _cubeide_project(tmp_path)
    called = _fake_toolchain(monkeypatch, {"cmake", "arm-none-eabi-gcc", "ninja"})
    result = runner.invoke(
        app,
        ["build", "stm32", "mode_0012_blink", "--board", "nucleo-l476rg", "--project-dir", str(tmp_path / "TRT-stm32")],
    )
    assert result.exit_code == 0, result.stdout
    assert "-DTRT_BOARD=nucleo-l476rg" in called[0]
    assert (cube_dir / "artifacts" / "nucleo-l476rg" / "mode_0012_blink" / "mode_0012_blink.elf").is_file()
    assert not (cube_dir / "artifacts" / "mode_0012_blink").exists()  # the L073RZ artifact is untouched


def test_default_build_does_not_pass_a_board(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    _cubeide_project(tmp_path)
    called = _fake_toolchain(monkeypatch, {"cmake", "arm-none-eabi-gcc", "ninja"})
    assert _build("mode_0012_blink", tmp_path).exit_code == 0
    assert not any(arg.startswith("-DTRT_BOARD") for arg in called[0])


def test_unknown_board_is_rejected(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    _cubeide_project(tmp_path)
    _fake_toolchain(monkeypatch, {"cmake", "arm-none-eabi-gcc", "ninja"})
    result = runner.invoke(
        app, ["build", "stm32", "mode_0012_blink", "--board", "nucleo-f401re", "--project-dir", str(tmp_path / "TRT-stm32")]
    )
    assert result.exit_code != 0


@pytest.mark.parametrize(
    ("programmer_output", "expected"),
    [
        ("Device ID    : 0x415\nDevice name  : STM32L47x/L48x", "nucleo-l476rg"),
        ("Device ID    : 0x447\nDevice name  : STM32L07x/L08x", "nucleo-l073rz"),
        ("no probe output at all", "nucleo-l073rz"),
    ],
)
def test_flash_detects_the_board_from_the_stlink_device_id(
    monkeypatch: pytest.MonkeyPatch, programmer_output: str, expected: str
) -> None:
    monkeypatch.setattr(flash.shutil, "which", lambda tool: tool)
    monkeypatch.setattr(flash, "ensure_stm32_tools", lambda tools: [])
    monkeypatch.setattr(flash.subprocess, "check_output", lambda *args, **kwargs: programmer_output)
    assert flash._detect_board() == expected


def test_flash_refuses_an_unsupported_chip(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(flash.shutil, "which", lambda tool: tool)
    monkeypatch.setattr(flash, "ensure_stm32_tools", lambda tools: [])
    monkeypatch.setattr(flash.subprocess, "check_output", lambda *args, **kwargs: "Device ID : 0x413")
    with pytest.raises(typer.Exit):
        flash._detect_board()


def test_discovery_lists_a_chained_board_behind_its_master(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    # 201 on COM9 is a chain master with 202 on I2C port 1; 202 is probed through 201 (same port).
    class ChainTransport(FakeStm32Transport):
        addressed: list[tuple[int, str]] = []

        @staticmethod
        def available_ports() -> list[str]:
            return ["COM9"]

        def exchange_command(self, command: int, board_id: str) -> SerialTransport.Frame:
            ChainTransport.addressed.append((command, board_id))
            if board_id == "2":
                board_id = "201"  # the firmware answers any probe address with its own
            if command == 0x0021:
                payload = bytes.fromhex("01 00 00c9 0000 01 00ca 00c9")
                return self.Frame(board_id=int(board_id), sequence_id=1, command=0x8003, payload=payload)
            return super().exchange_command(command, board_id)

    ChainTransport.addressed = []
    monkeypatch.setattr(board_cache, "cache_path", lambda: tmp_path / "boards.json")
    monkeypatch.setattr(board_discovery_service, "SerialTransport", ChainTransport)

    boards = board_discovery_service.BoardDiscoveryService().discover_serial()

    assert [board.identity.board_id for board in boards] == ["201", "202"]
    master, chained = (summary_from_board(board) for board in boards)
    assert (master.role.value, master.transport.value, master.port) == ("MASTER", "UART", "COM9")
    assert (chained.role.value, chained.transport.value, chained.parent, chained.port) == ("SLAVE", "I2C", "201", "COM9")
    assert (0x0001, "202") in ChainTransport.addressed  # probed in its own name, through the master's port
    assert board_cache.load_serial_connections()["202"] == {"port": "COM9", "baudrate": 115200}

    only_serial = board_discovery_service.BoardDiscoveryService().discover_serial(include_chained=False)
    assert [board.identity.board_id for board in only_serial] == ["201"]
