"""Board discovery service."""

from __future__ import annotations

import os
import sys

from trt.core.models import (
    Board,
    BoardCapabilities,
    BoardIdentity,
    BoardRegistry,
    BoardStatus,
    BoardType,
    TransportConfig,
    TransportType,
)
from trt.core.node import CMD_CHAIN_TOPOLOGY, RuntimeRole, decode_chain_topology
from trt.core.node import TransportType as NodeTransport
from trt.protocol.models import (
    BoardInfoRequest,
    BuildIdRequest,
    DiscoveredBoardPayload,
    DiscoverRequest,
    DiscoverResponse,
    GetCapabilitiesRequest,
    GetCapabilitiesResponse,
    GetVersionRequest,
    TransportPayload,
)
from trt.protocol.protocol_client import ProtocolClient
from trt.protocol.serial_protocol_client import SerialProtocolClient
from trt.protocol.v01 import decode_info_payload
from trt.repositories.board_cache import SerialConnection, save_serial_connections
from trt.repositories.board_repository import BoardRepository
from trt.services.board_summary import (
    META_FAMILY,
    META_PARENT,
    META_ROLE,
    META_TRANSPORT,
    mode_metadata,
    read_mode_state,
)
from trt.transport.serial_transport import SerialTransport

# After a silent first probe, how long to wait for the board's first heartbeat (boot finished).
# Covers the Arduino Uno bootloader after the reset that opening its serial port causes.
_BOOT_WAIT_S = 2.0


def _discovery_debug(message: str) -> None:
    if os.environ.get("TRT_PROTOCOL_DEBUG", "").lower() in {"1", "true", "yes", "on"}:
        print(f"[TRT discovery] {message}", file=sys.stderr, flush=True)  # noqa: T201 - opt-in debug trace


class BoardDiscoveryService:
    """Encapsulates board discovery operations."""

    def __init__(
        self,
        repository: BoardRepository | None = None,
        protocol_client: ProtocolClient | None = None,
    ) -> None:
        self.repository = repository or BoardRepository()
        self.protocol_client = protocol_client

    def discover(self) -> list[Board]:
        if self.protocol_client is None:
            return self.discover_serial()

        response = self.protocol_client.send(DiscoverRequest())
        registry = BoardRegistry()

        if isinstance(response, DiscoverResponse):
            for item in response.boards:
                registry.register(self._board_from_payload(item))

        self.repository = BoardRepository(registry)
        return self.repository.get_all()

    def discover_serial(self, ports: list[str] | None = None, include_chained: bool = True) -> list[Board]:
        """Probe serial ports (all available ports when ``ports`` is None).

        With ``include_chained``, a master's chained boards (202 behind 201) are probed through it and
        listed too; their connection is the master's serial port.
        """
        registry = BoardRegistry()
        connections: dict[str, SerialConnection] = {}
        for port in SerialTransport.available_ports() if ports is None else ports:
            chained: list[Board] | None = [] if include_chained else None
            board = self._probe_port(port, chained)
            for found in [board, *(chained or [])]:
                if found is None:
                    continue
                registry.register(found)
                if found.transport and found.transport.port:
                    connections[found.identity.board_id] = {
                        "port": found.transport.port,
                        "baudrate": found.transport.baudrate or 115200,
                    }

        self.repository = BoardRepository(registry)
        if connections:
            save_serial_connections(connections)
        return self.repository.get_all()

    def _probe_port(self, port: str, chained: list[Board] | None = None) -> Board | None:
        # Keep one port open across candidates: opening an Uno serial port can reset it.
        transport = SerialTransport(port=port, baudrate=115200, timeout=1.0)
        try:
            for candidate_board_id in ("2", "0", "101"):
                _discovery_debug(f"PROBE {port}: candidate board ID {candidate_board_id}")
                try:
                    if candidate_board_id == "2":
                        board = self._probe_stm32(transport, candidate_board_id, port)
                        if board is None and transport.wait_for_event(_BOOT_WAIT_S):
                            # Opening the port reset the board (Arduino auto-reset) or it was just
                            # flashed: the first request reached the bootloader. Its first heartbeat
                            # says the firmware is up, so ask again.
                            _discovery_debug(f"PROBE {port}: heartbeat after boot, retrying")
                            board = self._probe_stm32(transport, candidate_board_id, port)
                        if board is not None:
                            if chained is not None:
                                chained.extend(self._probe_chain(transport, board, port))
                            return board
                        continue

                    client = SerialProtocolClient(transport)
                    info = client.send(BoardInfoRequest(board_id=candidate_board_id))
                    version = client.send(GetVersionRequest(board_id=info.board_id or candidate_board_id))
                    capabilities = client.send(GetCapabilitiesRequest(board_id=info.board_id or candidate_board_id))
                    build = client.send(BuildIdRequest(board_id=info.board_id or candidate_board_id))
                    # BoardInfoRequest is opcode 0x0003 (BOARD_VERSION), which answers the revision only.
                    revision = str(info.to_payload().get("board_type", "")) or "-"
                except (OSError, RuntimeError, TimeoutError, ValueError) as error:
                    _discovery_debug(
                        f"REJECT {port}: candidate board ID {candidate_board_id} "
                        f"probe failed: {type(error).__name__}: {error}"
                    )
                    continue
                board_type = self._read_info_name(transport, info.board_id or candidate_board_id)
                application = self._read_mode(transport, info.board_id or candidate_board_id)

                if not isinstance(capabilities, GetCapabilitiesResponse):
                    _discovery_debug(
                        f"REJECT {port}: candidate board ID {candidate_board_id} "
                        "did not return a capabilities response"
                    )
                    continue

                board = self._board_from_payload(
                    DiscoveredBoardPayload(
                        board_id=info.board_id or candidate_board_id,
                        board_type=board_type,
                        revision=revision,
                        firmware=str(version.to_payload().get("version", "")),
                        serial=str(build.to_payload().get("build_id", "")),
                        status=BoardStatus.READY.value,
                        transport=TransportPayload(transport_type=TransportType.USB.value, port=port),
                        capabilities=capabilities.capabilities,
                        build_id=str(build.to_payload().get("build_id", "")),
                    )
                )
                board.metadata.update(application)
                _discovery_debug(f"ACCEPT {port}: registered board ID {board.identity.board_id}")
                return board

            return None
        finally:
            transport.close()

    def _probe_chain(self, transport: SerialTransport, master: Board, port: str) -> list[Board]:
        """Boards chained behind ``master`` (CHAIN_TOPOLOGY), each probed through it over I2C."""
        master_id = master.identity.board_id
        try:
            frame = transport.exchange_command(CMD_CHAIN_TOPOLOGY, master_id)
            if frame.command != 0x8003:
                return []  # firmware without chaining
            node = decode_chain_topology(frame.payload)
        except (OSError, RuntimeError, TimeoutError, ValueError) as error:
            _discovery_debug(f"CHAIN {port}: topology of {master_id} unavailable: {type(error).__name__}: {error}")
            return []
        master.metadata[META_ROLE] = node.role.value
        boards: list[Board] = []
        for downstream in node.downstream:
            board = self._probe_stm32(transport, str(downstream.address), port)
            if board is not None and board.identity.board_id != str(downstream.address):
                board = None  # the master answered itself: its firmware does not forward to chained boards
            if board is None:
                _discovery_debug(f"CHAIN {port}: {downstream.address} behind {master_id} did not answer")
                continue
            board.metadata[META_ROLE] = RuntimeRole.SLAVE.value
            board.metadata[META_TRANSPORT] = NodeTransport.I2C.value
            board.metadata[META_PARENT] = master_id
            _discovery_debug(f"ACCEPT {port}: chained board {downstream.address} behind {master_id}")
            boards.append(board)
        return boards

    @staticmethod
    def _read_mode(transport: SerialTransport, board_id: str) -> dict[str, str]:
        """HWID and ACTIVE_MODE as board metadata; empty values when the firmware does not report them."""
        try:
            return mode_metadata(*read_mode_state(transport, board_id))
        except (OSError, RuntimeError, TimeoutError, ValueError):
            return mode_metadata(None, None)

    @staticmethod
    def _read_info_name(transport: SerialTransport, board_id: str) -> str:
        """Board name from INFO (0x0004) field 0x01; "Unknown" if the firmware does not answer INFO."""
        try:
            frame = transport.exchange_command(0x0004, board_id)
            if frame.command != 0x8003:
                return "Unknown"
            return decode_info_payload(frame.payload).get("board_type") or "Unknown"
        except (OSError, RuntimeError, TimeoutError, ValueError):
            return "Unknown"

    def _probe_stm32(self, transport: SerialTransport, board_id: str, port: str) -> Board | None:
        try:
            ping = transport.exchange_command(0x0001, board_id)
            if ping.command != 0x8001:
                _discovery_debug(
                    f"REJECT {port}: PING response command 0x{ping.command:04X}, expected 0x8001"
                )
                return None

            discovered_id = str(ping.board_id)
            board_version = transport.exchange_command(0x0003, discovered_id)
            info = transport.exchange_command(0x0004, discovered_id)
            capabilities_response = transport.exchange_command(0x0006, discovered_id)
            firmware = transport.exchange_command(0x0002, discovered_id)
            build = transport.exchange_command(0x0007, discovered_id)
            responses = (board_version, info, capabilities_response, firmware, build)
            if any(frame.board_id != ping.board_id or frame.command != 0x8003 for frame in responses):
                _discovery_debug(
                    f"REJECT {port}: STM32 probe response did not match board ID "
                    f"{ping.board_id} and DATA response 0x8003"
                )
                return None

            info_fields = decode_info_payload(info.payload)
            capabilities = transport.decode_capabilities(capabilities_response.payload)
            application = self._read_mode(transport, discovered_id)
            board = self._board_from_payload(
                DiscoveredBoardPayload(
                    board_id=discovered_id,
                    board_type=info_fields.get("board_type", "Unknown"),
                    revision=board_version.payload.decode("utf-8", errors="replace"),
                    firmware=".".join(str(value) for value in firmware.payload),
                    serial=info_fields.get("serial"),
                    status=BoardStatus.READY.value,
                    transport=TransportPayload(transport_type=TransportType.USB.value, port=port),
                    capabilities=capabilities,
                    build_id=build.payload.decode("utf-8", errors="replace"),
                )
            )
            board.metadata.update(application)
            board.metadata[META_FAMILY] = info_fields.get("family", "")
            return board
        except (OSError, RuntimeError, TimeoutError, ValueError) as error:
            _discovery_debug(
                f"REJECT {port}: system-query probe failed: {type(error).__name__}: {error}"
            )
            return None

    def _board_from_payload(self, payload: DiscoveredBoardPayload) -> Board:
        capabilities = payload.capabilities
        transport = payload.transport
        try:
            board_type = BoardType(payload.board_type)
        except ValueError:
            board_type = BoardType.UNKNOWN
        return Board(
            identity=BoardIdentity(
                board_id=payload.board_id,
                board_type=board_type,
                revision=payload.revision,
                firmware=payload.firmware,
                serial=payload.serial,
            ),
            status=BoardStatus(payload.status),
            transport=TransportConfig(
                transport_type=TransportType(transport.transport_type),
                port=transport.port,
                baudrate=115200 if transport.port else None,
            ),
            capabilities=BoardCapabilities(
                system=capabilities.system,
                gpio=capabilities.gpio,
                pwm=capabilities.pwm,
                adc=capabilities.adc,
                dac=capabilities.dac,
                i2c=capabilities.i2c,
                spi=capabilities.spi,
                uart=capabilities.uart,
                can=capabilities.can,
                lcd=capabilities.lcd,
                relay=capabilities.relay,
                debug_shell=capabilities.debug_shell,
                led=capabilities.led,
            ),
            metadata={
                "board_type": payload.board_type,
                "build_id": payload.build_id or "",
            },
        )
