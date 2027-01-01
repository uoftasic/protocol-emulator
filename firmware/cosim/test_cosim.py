# SPDX-License-Identifier: Apache-2.0
"""The firmware's C protocol layer (firmware/common) against the chip RTL.

The scenario comes from the environment, so scenarios can run in parallel:
  SCLK_SEL 0-3, MISO_DLY 1-3, SMS (bit mask), BYTES per SM, GAP (stream bytes dropped on SM 0
  once per 256), SERVICE_EVERY (SPI bytes between service calls), EXPECT (pass or fail)
"""

import ctypes
import os

import cocotb
from cocotb.triggers import ClockCycles, FallingEdge, Timer, ValueChange

CLKS_PER_BIT = 434
BIT_NS = CLKS_PER_BIT * 20
ECHO_PROGRAM = [0x80A0, 0xA0A7, 0x8020, 0x0000]

SCLK_SEL = int(os.environ.get("SCLK_SEL", "1"))
MISO_DLY = int(os.environ.get("MISO_DLY", "2"))
SMS = int(os.environ.get("SMS", "1"), 0)
BYTES = int(os.environ.get("BYTES", "600"))
GAP = int(os.environ.get("GAP", "0"))
SERVICE_EVERY = int(os.environ.get("SERVICE_EVERY", "1"))
EXPECT = os.environ.get("EXPECT", "pass")

lib = ctypes.CDLL(os.environ["PEM_LINK_LIB"])
for name in ("next", "acked", "rx_len", "rx_err", "nacks", "watchdogs", "bad"):
    getattr(lib, f"cs_{name}").restype = ctypes.c_uint32
lib.cs_dma_next.restype = ctypes.c_uint8


async def uart_send(dut, data):
    for value in data:
        for bit in [0] + [(value >> i) & 1 for i in range(8)] + [1]:
            dut.uart_rx.value = bit
            await Timer(BIT_NS, "ns")


async def uart_receive(dut):
    await FallingEdge(dut.uart_tx)
    await Timer(BIT_NS // 2, "ns")
    value = 0
    for i in range(8):
        await Timer(BIT_NS, "ns")
        value |= int(dut.uart_tx.value) << i
    await Timer(BIT_NS, "ns")
    return value


async def write_csr(dut, addr, value):
    await uart_send(dut, [0x01, addr, value >> 8, value & 0xFF])


async def read_csr(dut, addr):
    async def reply():
        return (await uart_receive(dut)) << 8 | (await uart_receive(dut))

    task = cocotb.start_soon(reply())
    await uart_send(dut, [0x02, addr])
    return await task


async def spi_dma(dut, state):
    """One wake-up per SPI byte: receive DMA, protocol layer, transmit DMA."""
    byte_ns = 8 * (4 << SCLK_SEL) * 20
    dut.miso_next.value = lib.cs_dma_next()
    while True:
        await ValueChange(dut.rx_tick)
        ms = state["bytes"] * byte_ns // 1_000_000
        state["bytes"] += 1
        lib.cs_rx_byte(int(dut.mosi_byte.value), ms)
        if state["bytes"] % SERVICE_EVERY == 0:
            for sm in state["sms"]:
                lib.cs_fill(sm, BYTES)
            if GAP and lib.cs_next(0) >= state["next_gap"] and lib.cs_gap(0, GAP):
                state["gaps"] += 1
                state["next_gap"] = lib.cs_next(0) + 256
            lib.cs_service(ms)
        dut.miso_next.value = lib.cs_dma_next()


@cocotb.test()
async def test_firmware_echo(dut):
    sms = [s for s in range(4) if SMS >> s & 1]
    lib.cs_init()
    await ClockCycles(dut.clk, 10)
    dut.rst_n.value = 1
    await ClockCycles(dut.clk, 10)

    for addr, word in enumerate(ECHO_PROGRAM):
        await uart_send(dut, [0x03, addr, word >> 8, word & 0xFF])
    for sm in sms:
        await write_csr(dut, 0x20 + 0x10 * sm, 0x0002)

    state = {"bytes": 0, "gaps": 0, "next_gap": 100, "sms": sms}
    cocotb.start_soon(spi_dma(dut, state))
    await write_csr(dut, 0x60, MISO_DLY << 4 | SCLK_SEL << 2 | 1)

    def finished():
        return all(lib.cs_rx_len(s) >= BYTES and lib.cs_acked(s) == BYTES for s in sms)

    limit = 40 * BYTES * len(sms) + 2000
    if EXPECT == "fail":
        limit = 2000
    def broken():
        return lib.cs_bad() or any(lib.cs_watchdogs(s) for s in sms)

    while not finished() and not broken() and state["bytes"] < limit:
        await Timer(20, "us")

    hdr_err = await read_csr(dut, 0x62)
    status = [await read_csr(dut, 0x68 + s) for s in sms]
    core = await read_csr(dut, 0x02)
    errors = sum(lib.cs_rx_err(s) for s in sms)
    nacks = sum(lib.cs_nacks(s) for s in sms)
    watchdogs = sum(lib.cs_watchdogs(s) for s in sms)
    dut._log.info(
        f"SCLK /{4 << SCLK_SEL} miso_dly {MISO_DLY} SMs {SMS:#x}: {[lib.cs_rx_len(s) for s in sms]} bytes "
        f"in {state['bytes']} byte times, errors {errors}, NACKs {nacks}/{state['gaps']}, "
        f"watchdog {watchdogs}, bad {lib.cs_bad()}, HDR_ERR {hdr_err}, "
        f"SM_STATUS {[hex(v) for v in status]}, CORE_STATUS {core:#x}"
    )
    clean = (
        finished() and errors == 0 and watchdogs == 0 and lib.cs_bad() == 0 and hdr_err == 0
        and nacks == state["gaps"] and sum(v & 0xFF for v in status) == nacks
        and all(v >> 8 == 0 for v in status) and core & 0x4 == 0
    )
    if GAP:
        assert state["gaps"] > 0, "no gap was injected"
    if EXPECT == "fail":
        assert not clean, "this setting was expected to fail"
    else:
        assert clean, "see the summary line above"
