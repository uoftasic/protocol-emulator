# SPDX-FileCopyrightText: © 2024 Tiny Tapeout
# SPDX-License-Identifier: Apache-2.0

"""Top-level smoke test for tt_um_uoftasic_protocol_emulator.

The programmer path is tied off for now (UART command framing and CSR/IMEM
inputs are not connected), so only reset and idle behaviour is observable at
the pins. The test holds UART RX (ui_in[0]) idle-high and checks the pin levels
after reset. It uses only top-level ports, so the same test runs against the
gate-level netlist (GATES=yes).
"""

import cocotb
from cocotb.clock import Clock
from cocotb.triggers import ClockCycles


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
