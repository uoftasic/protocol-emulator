# SPDX-License-Identifier: Apache-2.0
"""The PEm as an SPI slave of an external master, full duplex, on the chip RTL.

MODE = 0 to 3, CS = 1 for the program that checks CS_N, HALF_PS = half an SCLK period.
EXPECT = fail turns the result around: the setting must not work.
"""

import ctypes
import os
import random

import cocotb
from cocotb.triggers import ClockCycles, RisingEdge, Timer

from test_cosim import lib, read_csr, uart_send, write_csr

MODE = int(os.environ.get("MODE", "0"))
CS = int(os.environ.get("CS", "0"))
HALF_PS = int(os.environ.get("HALF_PS", "125000"))
FAIL = os.environ.get("EXPECT") == "fail"
COUNT = 512

for name in ("load", "num_writes", "write"):
    getattr(lib, f"cs_{name}").restype = ctypes.c_uint32


@cocotb.test()
async def test_spi_slave(dut):
    rng = random.Random(MODE)
    replies = bytes(rng.randrange(256) for _ in range(COUNT + 8))
    commands = bytes(rng.randrange(256) for _ in range(COUNT))
    miso = b"".join(bytes([0x87, i & 0xFF]) + replies[i : i + 8] for i in range(0, len(replies), 8))
    for name, data in (("miso.hex", miso), ("master.hex", commands)):
        with open(name, "w") as f:
            f.write("\n".join(f"{b:02x}" for b in data))

    lib.cs_init()
    lib.cs_eth_init(0)      # clears the list of writes
    dut.cpol.value, dut.cpha.value = MODE >> 1, MODE & 1
    dut.sclk.value = MODE >> 1
    dut.half_ps.value, dut.count.value, dut.foreign.value = HALF_PS, COUNT, CS
    await ClockCycles(dut.clk, 10)
    dut.rst_n.value = 1
    await ClockCycles(dut.clk, 10)
    words = lib.cs_load(11 if CS else 7 + MODE, 0, 0)
    for i in range(lib.cs_num_writes()):
        w = lib.cs_write(i)
        await uart_send(dut, [0x01 if w >> 24 else 0x03, w >> 16 & 0xFF, w >> 8 & 0xFF, w & 0xFF])
    await write_csr(dut, 0x64, 0)           # no ACKs, as for RMII
    await write_csr(dut, 0x61, 0x0044)
    await write_csr(dut, 0x60, 0x0033)
    await write_csr(dut, 0x20, 0x0002)
    assert await read_csr(dut, 0x02) & 0x4 == 0, "a CSR write was rejected"
    assert await read_csr(dut, 0x07) == 0, "a pin mapping was rejected"

    dut.go.value = 1
    await Timer(30, "us")                   # the first replies reach the core
    dut.start.value = 1
    await RisingEdge(dut.done)
    await Timer(30, "us")
    dut.go.value = 0
    await Timer(1, "us")

    master = bytes(int(line, 16) for line in open("master.log"))
    mcu, left = bytearray(), 0
    for line in open("mosi.log"):
        byte = int(line, 16)
        if left:
            mcu.append(byte)
            left -= 1
        elif byte:
            left = (byte & 15) + 1
    wrong_out = sum(a != b for a, b in zip(master, replies))
    wrong_in = sum(a != b for a, b in zip(mcu, commands)) + abs(len(mcu) - COUNT)
    setup = int(dut.setup_errors.value)
    good = len(master) == COUNT and wrong_out == wrong_in == setup == 0
    dut._log.info(
        f"SPI slave mode {MODE}{' with CS_N' if CS else ''}: {words} words, SCLK {5e5 / HALF_PS:.2f} MHz, {COUNT} bytes "
        f"each way, wrong: {wrong_out} to the master, {wrong_in} from it; MISO set-up {float(dut.margin_min.value):.0f} ns, "
        f"{setup} too short"
    )
    assert good != FAIL