# SPDX-FileCopyrightText: © 2024 Tiny Tapeout
# SPDX-License-Identifier: Apache-2.0

"""Top-level tests for tt_um_uoftasic_protocol_emulator.

test_project checks reset and idle pin levels. The UART RX (ui_in[0]) is held
idle-high and the pins are checked after reset.

test_programmer_csr sends 4-byte packets (CMD, ADDR, DATA_HI, DATA_LO) to
pem_programmer at 115200 baud on ui_in[0] and decodes the UART TX on uo_out[0].
Every packet gets a 4-byte reply. The protocol is in
L2-programmer/L2_PROGRAMMER.md. Both tests use only top-level ports, so they run
against the gate-level netlist too (GATES=yes).
"""

import cocotb
from cocotb.clock import Clock
from cocotb.triggers import ClockCycles, RisingEdge

# 50 MHz system clock, 115200 baud UART (8N1, LSB first). CLKS_PER_BIT matches
# pem_system (CLK_PER_BIT = 434). The frame and the mid-bit sampling are the same
# as in the block test, which runs at 16 clocks per bit.
CLK_PERIOD_NS = 20
CLKS_PER_BIT = 434
BYTE_CLKS = 10 * CLKS_PER_BIT
REPLY_TIMEOUT_CLKS = 200_000  # a 4-byte reply takes about 17.4k clocks

# Programmer packet protocol (L2-programmer/L2_PROGRAMMER.md, pem_prog_pkg.sv)
CMD_PING = 0xA5
CMD_CSR_RD = 0xC0
CMD_CSR_WR = 0xC1
CMD_IMEM_WR = 0x11
CMD_UNKNOWN = 0x7F  # not a command: NACKed with 0xEE, and nothing is done
RSP_NACK = 0xEE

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


def frame(cmd, addr, data=0):
    """The 4 bytes of a packet, or of its reply, in wire order."""
    return (cmd, addr, (data >> 8) & 0xFF, data & 0xFF)


async def transact(dut, received, cmd, addr, data=0):
    """Send one packet and return its 4-byte reply as a tuple.

    Also checks that nothing follows the reply: an extra byte would arrive in the
    time waited here.
    """
    received.clear()
    for byte in frame(cmd, addr, data):
        await send_uart_byte(dut, byte)
    await wait_for_bytes(dut, received, 4)
    await ClockCycles(dut.clk, 2 * BYTE_CLKS)
    assert len(received) == 4, f"expected a 4-byte reply, got {received}"
    assert all(isinstance(b, int) for b in received), f"bad reply bytes {received}"
    return tuple(received)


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
    # SPI_SCLK_RX, SPI_SCLK_TX, SPI_MOSI (uo_out[3:1]) are driven low by the Link stub
    assert ((uo >> 1) & 0x7) == 0, f"SPI outputs should be 0, uo_out=0x{uo:02x}"
    # PHY6-PHY9 (uo_out[7:4]) are 0 after reset
    assert (uo >> 4) == 0, f"PHY6-9 outputs should be 0, uo_out=0x{uo:02x}"
    # Bidirectional PHY10-PHY17 are inputs after reset
    assert uio_out == 0, f"uio_out should be 0, got 0x{uio_out:02x}"
    assert uio_oe == 0, f"uio_oe should be 0, got 0x{uio_oe:02x}"


@cocotb.test()
async def test_programmer_csr(dut):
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

    dut._log.info("PING")
    reply = await transact(dut, received, CMD_PING, 0x5A)
    assert reply == frame(CMD_PING, 0x5A, 0x5045), f"PING reply should end in 'PE', got {reply}"

    dut._log.info("Read CAPABILITIES")
    reply = await transact(dut, received, CMD_CSR_RD, CSR_CAPABILITIES)
    assert reply == frame(CMD_CSR_RD, CSR_CAPABILITIES, EXPECTED_CAPABILITIES), (
        f"CAPABILITIES should be 0x{EXPECTED_CAPABILITIES:04x}, got {reply}"
    )

    dut._log.info("Write core 0 WRAP and check the echo")
    # Bits [15:11] are reserved and must not be stored. The reply is an echo, not
    # proof that the write was accepted: the read-back and CORE_STATUS check that.
    reply = await transact(dut, received, CMD_CSR_WR, CSR_CORE0_WRAP, 0xF456)
    assert reply == frame(CMD_CSR_WR, CSR_CORE0_WRAP, 0xF456), f"WRITE echo wrong, got {reply}"

    dut._log.info("Unknown command is NACKed and changes nothing")
    reply = await transact(dut, received, CMD_UNKNOWN, CSR_CORE0_WRAP, 0xFFFF)
    assert reply == (RSP_NACK, CSR_CORE0_WRAP, 0x00, CMD_UNKNOWN), f"NACK wrong, got {reply}"

    dut._log.info("Read back core 0 WRAP")
    reply = await transact(dut, received, CMD_CSR_RD, CSR_CORE0_WRAP)
    assert reply == frame(CMD_CSR_RD, CSR_CORE0_WRAP, 0xF456 & WRAP_MASK), (
        f"WRAP readback should be 0x{0xF456 & WRAP_MASK:04x}, got {reply}"
    )

    dut._log.info("Read CORE_STATUS")
    # No sticky access error (bit 2) and all cores halted (bit 0)
    reply = await transact(dut, received, CMD_CSR_RD, CSR_CORE_STATUS)
    assert reply[:2] == (CMD_CSR_RD, CSR_CORE_STATUS), f"CORE_STATUS reply wrong, got {reply}"
    status = (reply[2] << 8) | reply[3]
    assert (status & 0x4) == 0, f"CORE_STATUS sticky error set, got 0x{status:04x}"
    assert (status & 0x1) == 1, f"all cores should be halted, CORE_STATUS=0x{status:04x}"
