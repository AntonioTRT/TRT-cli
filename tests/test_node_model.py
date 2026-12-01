"""TRT address model, runtime role and transport (mirrors TRT-Core chain_state.h)."""

import pytest

from trt.core.node import (
    ChainedBoard,
    RuntimeRole,
    TransportType,
    chained_address,
    decode_chain_topology,
    is_chained_address,
    parent_address,
)


def test_address_model() -> None:
    assert chained_address(201, 1) == 202 and chained_address(201, 2) == 203 and chained_address(101, 8) == 109
    assert [is_chained_address(a) for a in (101, 201, 202, 209, 210)] == [False, False, True, True, False]
    assert parent_address(202) == 201 and parent_address(305) == 301 and parent_address(201) is None
    with pytest.raises(ValueError):
        chained_address(201, 9)


def test_decode_chain_topology_master_and_slave() -> None:
    # Bytes as produced by TRT-Core (trt-core/tests/chain_tests.cpp).
    master = decode_chain_topology(bytes([0x01, 0x00, 0x00, 0xC9, 0x00, 0x00, 0x01, 0x00, 0xCA, 0x01, 0x2D]))
    assert (master.address, master.role, master.transport, master.parent) == (
        201, RuntimeRole.MASTER, TransportType.UART, None,
    )
    assert master.downstream == (ChainedBoard(port=1, address=202, previous_address=301),)
    slave = decode_chain_topology(bytes([0x02, 0x01, 0x00, 0xCA, 0x00, 0xC9]))
    assert (slave.address, slave.role, slave.transport, slave.parent) == (
        202, RuntimeRole.SLAVE, TransportType.I2C, 201,
    )
    standalone = decode_chain_topology(bytes([0x00, 0x00, 0x00, 0xC9, 0x00, 0x00]))
    assert standalone.role is RuntimeRole.STANDALONE and standalone.downstream == ()


@pytest.mark.parametrize("payload", [b"", bytes([1, 0, 0, 201, 0]), bytes([9, 0, 0, 201, 0, 0]), bytes(7)])
def test_decode_chain_topology_rejects_malformed(payload: bytes) -> None:
    with pytest.raises(ValueError):
        decode_chain_topology(payload)
