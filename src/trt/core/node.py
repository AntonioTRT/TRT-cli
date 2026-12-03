"""Where a board sits in a TRT system: address model, runtime role and transport.

Mirrors TRT-Core (core/board/chain_state.h, docs/addressing.md in TRT-core). Users only ever see TRT
addresses; I2C addresses and discovery internals stay inside TRT-Core.

Address model (frozen):
    x01        standalone / USB-connected board: 101, 201, 301
    x02..x09   chained boards behind master x01: the board on I2C port p gets x01 + p (201 -> 202, 203)
"""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum

ADDRESS_BLOCK = 100
MAX_CHAIN_PORTS = 8


class RuntimeRole(str, Enum):
    STANDALONE = "STANDALONE"  # not part of a chain
    MASTER = "MASTER"  # talks to the host and has chained boards below it
    SLAVE = "SLAVE"  # reached through its master over I2C


class TransportType(str, Enum):
    UART = "UART"  # the board's own serial port (COM9)
    I2C = "I2C"  # behind its parent master


# Wire values of CHAIN_TOPOLOGY (0x0021); same numbering as the C++ enums.
_ROLE_CODES = {0: RuntimeRole.STANDALONE, 1: RuntimeRole.MASTER, 2: RuntimeRole.SLAVE}
_TRANSPORT_CODES = {0: TransportType.UART, 1: TransportType.I2C}
CMD_CHAIN_TOPOLOGY = 0x0021
# I2C address a chained board listens on, on its master's port (TRT-Core kChainLinkAddress).
CHAIN_LINK_I2C_ADDRESS = 0x10


def is_chained_address(address: int) -> bool:
    """202..209, 102..109, ...: a board reached through a master."""
    return 2 <= address % ADDRESS_BLOCK <= 1 + MAX_CHAIN_PORTS


def parent_address(address: int) -> int | None:
    """Master of a chained address (202 -> 201); None for a standalone address."""
    return address - address % ADDRESS_BLOCK + 1 if is_chained_address(address) else None


def chained_address(master: int, port: int) -> int:
    """Address the master gives the board on its I2C port 1..8: 201, port 1 -> 202."""
    if not 1 <= port <= MAX_CHAIN_PORTS:
        raise ValueError(f"chain port {port} is outside 1..{MAX_CHAIN_PORTS}")
    return master + port


@dataclass(frozen=True)
class ChainedBoard:
    port: int
    address: int
    previous_address: int  # the board's own address before its master assigned one


@dataclass(frozen=True)
class NodeRuntime:
    """Address, role, transport and parent of one board (future `trt board info` block)."""

    address: int
    role: RuntimeRole = RuntimeRole.STANDALONE
    transport: TransportType = TransportType.UART
    parent: int | None = None
    downstream: tuple[ChainedBoard, ...] = field(default_factory=tuple)


def decode_chain_topology(payload: bytes) -> NodeRuntime:
    """CHAIN_TOPOLOGY DATA: role (1), transport (1), address (2), parent (2), then per port:
    port (1), assigned address (2), previous address (2). Raises ValueError when malformed."""
    if len(payload) < 6 or (len(payload) - 6) % 5 != 0:
        raise ValueError(f"CHAIN_TOPOLOGY payload has {len(payload)} bytes")
    try:
        role = _ROLE_CODES[payload[0]]
        transport = _TRANSPORT_CODES[payload[1]]
    except KeyError:
        raise ValueError(f"CHAIN_TOPOLOGY role/transport {payload[0]}/{payload[1]} unknown") from None
    address = int.from_bytes(payload[2:4], "big")
    parent = int.from_bytes(payload[4:6], "big") or None
    downstream = tuple(
        ChainedBoard(
            port=payload[offset],
            address=int.from_bytes(payload[offset + 1 : offset + 3], "big"),
            previous_address=int.from_bytes(payload[offset + 3 : offset + 5], "big"),
        )
        for offset in range(6, len(payload), 5)
    )
    return NodeRuntime(address=address, role=role, transport=transport, parent=parent, downstream=downstream)
