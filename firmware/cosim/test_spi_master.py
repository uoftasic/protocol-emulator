# SPDX-License-Identifier: Apache-2.0
"""The PEm as SPI master with an external slave, full duplex, through the FPGA wrapper.

MODE = 0 to 3, SLAVE_MODE if the slave is set differently, CLKDIV = 1 for 4.17 MHz.
EXPECT = fail: the bench must notice the wrong mode.
"""

import ctypes
import os
import random

import cocotb
from cocotb.triggers import ClockCycles, Timer

from test_cosim import lib, read_csr, uart_send, write_csr

MODE = int(os.environ.get("MODE", "0"))
SLAVE_MODE = int(os.environ.get("SLAVE_MODE", MODE))
CLKDIV = int(os.environ.get("CLKDIV", "1"))
FAIL = os.environ.get("EXPECT") == "fail"
LENGTHS = (1, 2, 3, 4, 16, 1, 1, 256, 7, 33, 64, 2)

for name in ("load", "num_writes", "write"):
    getattr(lib, f"cs_{name}").restype = ctypes.c_uint32


@cocotb.test()
async def test_spi_master(dut):
    rng = random.Random(MODE)
    frames = [bytes(rng.randrange(256) for _ in range(n)) for n in LENGTHS]
    replies = bytes(rng.randrange(256) for _ in range(sum(LENGTHS)))
    stream = b"".join(bytes([len(f) - 1]) + f for f in frames)
    miso, seq = bytearray(), 0
    while seq < len(stream):
        n = min(8, len(stream) - seq)
        miso += bytes([0x80 | n - 1, seq & 0xFF]) + stream[seq : seq + n]
        seq += n
    for name, data in (("miso.hex", miso), ("slave.hex", replies)):
        with open(name, "w") as f:
            f.write("\n".join(f"{b:02x}" for b in data))

    lib.cs_init()
    lib.cs_eth_init(0)      # clears the list of writes
    dut.cpol.value, dut.cpha.value = SLAVE_MODE >> 1, SLAVE_MODE & 1
    await ClockCycles(dut.clk, 10)
    dut.rst_n.value = 1
    await ClockCycles(dut.clk, 10)
    words = lib.cs_load(12 + MODE, 0, 0)
    for i in range(lib.cs_num_writes()):
        w = lib.cs_write(i)
        await uart_send(dut, [0x01 if w >> 24 else 0x03, w >> 16 & 0xFF, w >> 8 & 0xFF, w & 0xFF])
    await write_csr(dut, 0x26, CLKDIV << 4)
    # PHY 15 high turns the wires around: pin 7 of core 3, which has no program
    await write_csr(dut, 0x5E, 0x0080)
    await write_csr(dut, 0x5F, 0x0080)
    await write_csr(dut, 0x08 + 15, 0x3F)
    await write_csr(dut, 0x64, 0)
    await write_csr(dut, 0x61, 0x0044)
    await write_csr(dut, 0x60, 0x0033)
    assert await read_csr(dut, 0x02) & 0x4 == 0, "a CSR write was rejected"
    assert await read_csr(dut, 0x07) == 0, "a pin mapping was rejected"

    dut.go.value = 1
    await write_csr(dut, 0x20, 0x0002)
    await Timer(int((len(stream) * 8 * 0.24 + 30) * CLKDIV) + 30, "us")
    dut.go.value = 0
    await Timer(1, "us")

    seen = [bytes.fromhex(line) for line in open("slave.log").read().split("\n")[:-1]]
    mcu, left = bytearray(), 0
    for line in open("mosi.log"):
        byte = int(line, 16)
        if left:
            mcu.append(byte)
            left -= 1
        elif byte:
            left = (byte & 15) + 1
    errors, setup, hold = int(dut.errors.value), float(dut.setup_min.value), float(dut.hold_min.value)
    good = seen == frames and bytes(mcu) == replies and errors == 0 and setup >= 20 and hold >= 20
    dut._log.info(
        f"SPI master mode {MODE}, slave mode {SLAVE_MODE}: {words} words, SCLK {1e3 / float(dut.period_min.value):.2f} MHz, "
        f"{len(seen)} of {len(frames)} frames, {'right' if seen == frames else 'WRONG'} at the slave, "
        f"{len(mcu)} bytes back {'right' if bytes(mcu) == replies else 'WRONG'}; bus errors {errors}, "
        f"MOSI set-up {setup:.0f} ns, hold {hold:.0f} ns"
    )
    assert good != FAIL