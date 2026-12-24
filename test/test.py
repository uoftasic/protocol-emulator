# SPDX-FileCopyrightText: © 2024 Tiny Tapeout
# SPDX-License-Identifier: Apache-2.0

"""Top-level tests for tt_um_uoftasic_protocol_emulator.

test_project checks reset and idle pin levels. The UART RX (ui_in[0]) is held
idle-high and the pins are checked after reset.

test_temp_programmer_csr drives the TEMPORARY UART-to-CSR bridge
(L2-temp-programmer/temp_uart_programmer.sv) at 115200 baud on ui_in[0] and
decodes the UART TX on uo_out[0]. It reads CAPABILITIES and writes and reads
back core 0 WRAP.

test_link_csr uses the same bridge on the Link CSRs (0x60-0x6F, pem_link_csr):
it checks their reset values, enables the link and sees SCLK toggle on the SPI
pins, stops it again, and checks that a reserved-address write sets the sticky
error. All tests use only top-level ports, so they run against the gate-level
netlist too (GATES=yes).
"""

import cocotb
from cocotb.clock import Clock
from cocotb.triggers import ClockCycles, RisingEdge

# 50 MHz system clock, 115200 baud UART (8N1, LSB first)
CLK_PERIOD_NS = 20
CLKS_PER_BIT = 434
REPLY_TIMEOUT_CLKS = 200_000  # a 2-byte reply takes about 8.7k clocks

# Temporary programmer byte protocol
CMD_CSR_WRITE = 0x01
CMD_CSR_READ = 0x02
UNKNOWN_CMD = 0x7F  # not a command; must be ignored

# CAPABILITIES (pem_engine.sv): {4'd0, 3'd7, NUM_PHY-1 [4:0], NUM_CORES-1 [3:0]}
NUM_CORES = 4
NUM_PHY = 18
CSR_CAPABILITIES = 0x00
EXPECTED_CAPABILITIES = (7 << 9) | ((NUM_PHY - 1) << 4) | (NUM_CORES - 1)  # 0x0F13

# CORE_STATUS (0x02): [0] all cores halted, [2] sticky access error
CSR_CORE_STATUS = 0x02

# Core 0 bank starts at 0x20; WRAP is local index 0x3 (pem_core.sv). WRAP is 11 bits
# and is writable while the core is halted (its state after reset).
CSR_CORE0_WRAP = 0x23
WRAP_MASK = 0x07FF

# Link CSRs (pem_link_csr, layout in L2_PEM_ENGINE.md)
CSR_LINK_CTRL = 0x60       # [0] link_en; [1] mode; [3:2] sclk_sel; [5:4] miso_dly
CSR_LINK_TX_CFG = 0x61
CSR_LINK_SM_CFG0 = 0x64
CSR_LINK_SM_STATUS0 = 0x68
CSR_LINK_RESERVED = 0x6D
LINK_CTRL_RESET = 0x0020
LINK_TX_CFG_RESET = 0x0104
LINK_SM_CFG_RESET = 0x2004
SPI_MASK = 0x0E            # uo_out[3:1]: SCLK_RX, SCLK_TX, MOSI


def drive_uart_rx(dut, level):
    dut.ui_in.value = 0x01 if level else 0x00


async def send_uart_byte(dut, value):
    """Send one 8N1 frame on ui_in[0], LSB first, idle high."""
    drive_uart_rx(dut, 0)  # start bit
    await ClockCycles(dut.clk, CLKS_PER_BIT)
    for bit in range(8):
        drive_uart_rx(dut, (value >> bit) & 1)
        await ClockCycles(dut.clk, CLKS_PER_BIT)
    drive_uart_rx(dut, 1)  # stop bit
    await ClockCycles(dut.clk, CLKS_PER_BIT)


async def uart_tx_monitor(dut, received):
    """Decode UART TX on uo_out[0] into the received list, one entry per byte."""

    def line():
        return int(dut.uo_out.value) & 0x01

    while True:
        await RisingEdge(dut.clk)
        if line() == 1:
            continue
        # Falling edge: sample at the middle of the start bit and then each bit centre
        await ClockCycles(dut.clk, CLKS_PER_BIT // 2)
        if line() != 0:
            continue
        value = 0
        for bit in range(8):
            await ClockCycles(dut.clk, CLKS_PER_BIT)
            value |= line() << bit
        await ClockCycles(dut.clk, CLKS_PER_BIT)  # stop bit
        received.append(value if line() == 1 else f"framing error, byte 0x{value:02x}")


async def wait_for_bytes(dut, received, count):
    for _ in range(REPLY_TIMEOUT_CLKS // 100):
        if len(received) >= count:
            return
        await ClockCycles(dut.clk, 100)
    raise AssertionError(f"timed out waiting for {count} UART reply bytes, got {received}")


async def write_csr(dut, addr, value):
    for byte in (CMD_CSR_WRITE, addr, (value >> 8) & 0xFF, value & 0xFF):
        await send_uart_byte(dut, byte)


async def read_csr(dut, received, addr):
    received.clear()
    await send_uart_byte(dut, CMD_CSR_READ)
    await send_uart_byte(dut, addr)
    await wait_for_bytes(dut, received, 2)
    assert len(received) == 2, f"expected 2 reply bytes, got {received}"
    assert all(isinstance(b, int) for b in received), f"bad reply bytes {received}"
    return (received[0] << 8) | received[1]


@cocotb.test()
async def test_project(dut):
    dut._log.info("Start")

    # 50 MHz system clock (20 ns period)
    clock = Clock(dut.clk, 20, unit="ns")
    cocotb.start_soon(clock.start())

    # UART RX (ui_in[0]) idles high; every other input is 0
    dut.ena.value = 1
    dut.ui_in.value = 0x01
    dut.uio_in.value = 0

    # Reset for 10 cycles
    dut._log.info("Reset")
    dut.rst_n.value = 0
    await ClockCycles(dut.clk, 10)
    dut.rst_n.value = 1

    # Allow for the two-flop reset synchroniser and settling after release
    dut._log.info("Check idle pin levels")
    await ClockCycles(dut.clk, 10)

    uo = int(dut.uo_out.value)
    uio_out = int(dut.uio_out.value)
    uio_oe = int(dut.uio_oe.value)

    # UART TX (uo_out[0]) idles high
    assert (uo & 0x01) == 1, f"UART_TX should idle high, uo_out=0x{uo:02x}"
    # SPI_SCLK_RX, SPI_SCLK_TX, SPI_MOSI (uo_out[3:1]) stay low: the link is off after reset
    assert ((uo >> 1) & 0x7) == 0, f"SPI outputs should be 0, uo_out=0x{uo:02x}"
    # PHY6-PHY9 (uo_out[7:4]) are 0 after reset
    assert (uo >> 4) == 0, f"PHY6-9 outputs should be 0, uo_out=0x{uo:02x}"
    # Bidirectional PHY10-PHY17 are inputs after reset
    assert uio_out == 0, f"uio_out should be 0, got 0x{uio_out:02x}"
    assert uio_oe == 0, f"uio_oe should be 0, got 0x{uio_oe:02x}"


@cocotb.test()
async def test_temp_programmer_csr(dut):
    dut._log.info("Start")

    clock = Clock(dut.clk, CLK_PERIOD_NS, unit="ns")
    cocotb.start_soon(clock.start())

    # UART RX (ui_in[0]) idles high; every other input is 0
    dut.ena.value = 1
    drive_uart_rx(dut, 1)
    dut.uio_in.value = 0

    dut._log.info("Reset")
    dut.rst_n.value = 0
    await ClockCycles(dut.clk, 10)
    dut.rst_n.value = 1
    await ClockCycles(dut.clk, 10)

    received = []
    cocotb.start_soon(uart_tx_monitor(dut, received))

    # Unknown command bytes are ignored: the next read must still be correct
    await send_uart_byte(dut, UNKNOWN_CMD)

    dut._log.info("Read CAPABILITIES")
    cap = await read_csr(dut, received, CSR_CAPABILITIES)
    assert cap == EXPECTED_CAPABILITIES, (
        f"CAPABILITIES should be 0x{EXPECTED_CAPABILITIES:04x}, got 0x{cap:04x}"
    )

    dut._log.info("Write and read back core 0 WRAP")
    # Bits [15:11] are reserved and must not be stored
    await write_csr(dut, CSR_CORE0_WRAP, 0xF456)
    wrap = await read_csr(dut, received, CSR_CORE0_WRAP)
    assert wrap == (0xF456 & WRAP_MASK), f"WRAP readback should be 0x{0xF456 & WRAP_MASK:04x}, got 0x{wrap:04x}"

    # The write must not have set the sticky access error; the core is halted
    status = await read_csr(dut, received, CSR_CORE_STATUS)
    assert (status & 0x4) == 0, f"CORE_STATUS sticky error set, got 0x{status:04x}"
    assert (status & 0x1) == 1, f"all cores should be halted, CORE_STATUS=0x{status:04x}"


async def count_sclk_edges(dut, clocks):
    """Rising edges of SPI_SCLK_RX (uo_out[1]) and SPI_SCLK_TX (uo_out[2]) over a window."""
    rx = tx = 0
    prev = int(dut.uo_out.value)
    for _ in range(clocks):
        await RisingEdge(dut.clk)
        cur = int(dut.uo_out.value)
        rx += ((cur >> 1) & 1) and not ((prev >> 1) & 1)
        tx += ((cur >> 2) & 1) and not ((prev >> 2) & 1)
        prev = cur
    return rx, tx


@cocotb.test()
async def test_link_csr(dut):
    dut._log.info("Start")

    clock = Clock(dut.clk, CLK_PERIOD_NS, unit="ns")
    cocotb.start_soon(clock.start())

    # UART RX (ui_in[0]) idles high; SPI_MISO and every other input is 0
    dut.ena.value = 1
    drive_uart_rx(dut, 1)
    dut.uio_in.value = 0

    dut._log.info("Reset")
    dut.rst_n.value = 0
    await ClockCycles(dut.clk, 10)
    dut.rst_n.value = 1
    await ClockCycles(dut.clk, 10)

    received = []
    cocotb.start_soon(uart_tx_monitor(dut, received))

    dut._log.info("Link CSR reset values")
    ctrl = await read_csr(dut, received, CSR_LINK_CTRL)
    assert ctrl == LINK_CTRL_RESET, f"LINK_CTRL should be 0x{LINK_CTRL_RESET:04x}, got 0x{ctrl:04x}"
    tx_cfg = await read_csr(dut, received, CSR_LINK_TX_CFG)
    assert tx_cfg == LINK_TX_CFG_RESET, f"LINK_TX_CFG should be 0x{LINK_TX_CFG_RESET:04x}, got 0x{tx_cfg:04x}"
    sm_cfg = await read_csr(dut, received, CSR_LINK_SM_CFG0)
    assert sm_cfg == LINK_SM_CFG_RESET, f"LINK_SM_CFG[0] should be 0x{LINK_SM_CFG_RESET:04x}, got 0x{sm_cfg:04x}"
    sm_status = await read_csr(dut, received, CSR_LINK_SM_STATUS0)
    assert sm_status == 0, f"LINK_SM_STATUS[0] should be 0 (FIFOs empty), got 0x{sm_status:04x}"

    rx, tx = await count_sclk_edges(dut, 200)
    assert rx == 0 and tx == 0, f"SCLKs must not run while the link is off ({rx}, {tx} edges)"

    dut._log.info("Enable the link: mode 0, /4, miso_dly 2")
    await write_csr(dut, CSR_LINK_CTRL, LINK_CTRL_RESET | 0x1)
    ctrl = await read_csr(dut, received, CSR_LINK_CTRL)
    assert ctrl == LINK_CTRL_RESET | 0x1, f"LINK_CTRL readback 0x{ctrl:04x}"

    # /4 divider: one SCLK period is 4 clk, so 200 clk give about 50 rising edges.
    # In mode 0 SCLK_TX is an exact copy of SCLK_RX.
    rx, tx = await count_sclk_edges(dut, 200)
    assert 45 <= rx <= 55, f"SCLK_RX should run at clk/4, saw {rx} rising edges in 200 clk"
    assert tx == rx, f"SCLK_TX should follow SCLK_RX in mode 0 ({tx} vs {rx} edges)"

    dut._log.info("Disable the link")
    await write_csr(dut, CSR_LINK_CTRL, LINK_CTRL_RESET)
    await ClockCycles(dut.clk, 100)  # the byte in flight finishes, then both SCLKs stop
    rx, tx = await count_sclk_edges(dut, 200)
    assert rx == 0 and tx == 0, f"SCLKs must stop after link_en = 0 ({rx}, {tx} edges)"
    assert (int(dut.uo_out.value) & SPI_MASK) == 0, f"SPI outputs should be 0, uo_out=0x{int(dut.uo_out.value):02x}"

    dut._log.info("Reserved Link CSR write sets the sticky error")
    status = await read_csr(dut, received, CSR_CORE_STATUS)
    assert (status & 0x4) == 0, f"sticky error set before the bad write, CORE_STATUS=0x{status:04x}"
    await write_csr(dut, CSR_LINK_RESERVED, 0xFFFF)
    status = await read_csr(dut, received, CSR_CORE_STATUS)
    assert (status & 0x4) != 0, f"write to 0x6D should set the sticky error, CORE_STATUS=0x{status:04x}"
    reserved = await read_csr(dut, received, CSR_LINK_RESERVED)
    assert reserved == 0, f"0x6D should read 0, got 0x{reserved:04x}"
