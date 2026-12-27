# SPDX-License-Identifier: Apache-2.0
"""The I2C slave program and pem_i2c_slave_record() with an external I2C master.

KHZ = 100 or 400: bus timing at the limits of that mode. MCU_US: extra time the MCU needs for each
answer. LOW_NS and HIGH_NS set other bus timing. The slave is a register device.
EXPECT = fail: the bench must notice that the bus is too fast.
"""

import ctypes
import os
import random

import cocotb
from cocotb.triggers import ClockCycles, RisingEdge, Timer, ValueChange, with_timeout

from test_cosim import lib, read_csr, uart_send, write_csr

KHZ = int(os.environ.get("KHZ", "400"))
LOW, HIGH = (1300, 600) if KHZ == 400 else (4700, 4000)
LOW, HIGH = int(os.environ.get("LOW_NS", LOW)), int(os.environ.get("HIGH_NS", HIGH))
SETUP, BUF = (100, 1300) if KHZ == 400 else (250, 4700)
START = HIGH if KHZ == 400 else 4700    # set-up time of a repeated START
RISE = max(0, 1_000_000 // KHZ - LOW - HIGH) if "LOW_NS" not in os.environ else 0
MCU_US = int(os.environ.get("MCU_US", "0"))
FAIL = os.environ.get("EXPECT") == "fail"
SM, ADDR = 2, int(os.environ.get("ADDR", "0x50"), 0)

for name in ("num_writes", "write", "i2cs_take", "i2cs_reg", "i2cs_count"):
    getattr(lib, f"cs_{name}").restype = ctypes.c_uint32


async def mcu(dut):
    """Link traffic. Each record of the slave gets its two-byte answer."""
    count, answers = 0, []
    dut.miso_next.value = lib.cs_dma_next()
    while True:
        await ValueChange(dut.rx_tick)
        ms = count // 1562
        lib.cs_rx_byte(int(dut.mosi_byte.value), ms)
        answer = lib.cs_i2cs_take()
        if answer >> 16:
            answers.append((count + MCU_US * 1000 // 640, answer))
        if answers and count >= answers[0][0]:
            answer = answers.pop(0)[1]
            assert lib.cs_send(SM, answer >> 8 & 0xFF) and lib.cs_send(SM, answer & 0xFF)
        lib.cs_service(ms)
        dut.miso_next.value = lib.cs_dma_next()
        count += 1


class Master:
    """Drives the bus at the limits of the specification. Waits for a slave that stretches."""

    def __init__(self, dut):
        self.dut, self.bits = dut, 0

    async def rise(self):
        self.dut.m_scl.value = 1
        await Timer(1, "ns")
        if str(self.dut.scl.value) != "1":
            await with_timeout(RisingEdge(self.dut.scl), 5, "ms")

    async def start(self, repeated):
        if repeated:
            await Timer(SETUP, "ns")
            self.dut.m_sda.value = 1
            await Timer(LOW - SETUP, "ns")
            await self.rise()
            await Timer(START, "ns")
        self.dut.m_cond.value = 1
        self.dut.m_sda.value = 0
        await Timer(HIGH, "ns")
        self.dut.m_cond.value = 0
        self.dut.m_scl.value = 0

    async def stop(self):
        await Timer(SETUP, "ns")
        self.dut.m_sda.value = 0
        await Timer(LOW - SETUP, "ns")
        await self.rise()
        await Timer(HIGH, "ns")
        self.dut.m_cond.value = 1
        self.dut.m_sda.value = 1
        await Timer(BUF, "ns")
        self.dut.m_cond.value = 0

    async def bit(self, value):
        """SDA changes 10 ns after SCL fell, or as late as the set-up time allows."""
        late = self.bits % 2
        self.bits += 1
        first = LOW + RISE - SETUP if late else 10
        await Timer(first, "ns")
        self.dut.m_sda.value = value
        await Timer(LOW + RISE - first, "ns")
        await self.rise()
        await Timer(HIGH - 1, "ns")
        seen = int(self.dut.sda_in.value)
        self.dut.m_scl.value = 0
        return seen

    async def byte(self, value, ack):
        seen = 0
        for i in range(7, -1, -1):
            seen = seen << 1 | await self.bit(value >> i & 1)
        return seen, await self.bit(ack)

    async def write(self, addr, data, stop=True, repeated=False, foreign=False):
        """Returns the ACK bits. foreign: the master plays the other device too."""
        await self.start(repeated)
        acks = []
        for value in [addr << 1] + list(data):
            seen, ack = await self.byte(value, 0 if foreign else 1)
            assert seen == value, f"sent {value:02x}, bus {seen:02x}"
            acks.append(ack)
            if ack:
                break
        if stop:
            await self.stop()
        return acks

    async def read(self, addr, count, stop=True, repeated=False, foreign=None):
        await self.start(repeated)
        head, ack = await self.byte(addr << 1 | 1, 0 if foreign else 1)
        data = []
        for i in range(0 if ack else count):
            data.append((await self.byte(foreign[i] if foreign else 0xFF, int(i == count - 1)))[0])
        if stop:
            await self.stop()
        return ack, data


@cocotb.test()
async def test_i2c_slave(dut):
    rng = random.Random(KHZ)
    lib.cs_init()
    await ClockCycles(dut.clk, 10)
    dut.rst_n.value = 1
    await ClockCycles(dut.clk, 10)
    lib.cs_i2cs_load(SM, ADDR)
    # PHY 16 high connects the external master: pin 6 of core 3, which has no program
    await write_csr(dut, 0x5E, 0x0040)
    await write_csr(dut, 0x5F, 0x0040)
    await write_csr(dut, 0x08 + 16, 0x3E)
    for i in range(lib.cs_num_writes()):
        w = lib.cs_write(i)
        await uart_send(dut, [0x01 if w >> 24 else 0x03, w >> 16 & 0xFF, w >> 8 & 0xFF, w & 0xFF])
    assert await read_csr(dut, 0x02) & 0x4 == 0, "a CSR write was rejected"
    assert await read_csr(dut, 0x07) == 0, "a pin mapping was rejected"
    cocotb.start_soon(mcu(dut))
    await write_csr(dut, 0x60, 0x0031)
    await write_csr(dut, 0x20 + 0x10 * SM, 0x0002)
    dut.check.value = 1

    m, model, errors, transfers = Master(dut), [0] * 256, [], 0
    counts = [0, 0, 0]      # what the slave must have seen: STARTs, bytes written, bytes read

    def expect(what, got, want):
        if got != want:
            errors.append(f"{what}: got {got}, want {want}")

    async def write_regs(reg, data, **kw):
        nonlocal transfers
        transfers += 1
        expect(f"ACKs of a write to {reg:02x}", await m.write(ADDR, [reg] + data, **kw), [0] * (len(data) + 2))
        for i, v in enumerate(data):
            model[(reg + i) % 256] = v
        counts[0] += 1
        counts[1] += 1 + len(data)

    async def read_regs(reg, count):
        nonlocal transfers
        transfers += 1
        await write_regs(reg, [], stop=False)
        want = [model[(reg + i) % 256] for i in range(count)]
        expect(f"read from {reg:02x}", await m.read(ADDR, count, repeated=True), (0, want))
        counts[0] += 1
        counts[2] += count

    try:
        # Data that looks like the address, like record markers, and all levels
        own = ADDR << 1
        await write_regs(0x10, [own, own | 1, 0x00, 0x01, 0xFF, 0x80, 0x7F, 0x55, 0xAA, 1, own])
        await read_regs(0x10, 11)
        # Another device: writes, reads, our address in its data, a repeated START to us
        other = ADDR ^ 0x10
        await m.write(other, [own, own | 1, own], foreign=True)
        expect("foreign read", await m.read(other, 3, foreign=[own, 0x5A, own | 1]), (0, [own, 0x5A, own | 1]))
        for near in (ADDR ^ 1, ADDR ^ 0x40, ADDR ^ 8, 0):
            expect(f"no ACK for {near:02x}", await m.write(near, [own]), [1])
        await m.write(other, [1, 2], foreign=True, stop=False)
        await write_regs(0x20, [0x33], repeated=True)
        # Reads of one byte, and reads without a pointer: they go on where the last one ended
        for want in (0x33, 0, 0):
            await (read_regs(0x20, 1) if want else Timer(1, "ns"))
            if not want:
                ack, data = await m.read(ADDR, 2)
                pos = 0x21 + counts[2] - before
                expect("current address read", (ack, data), (0, [model[pos], model[pos + 1]]))
                counts[0] += 1
                counts[2] += 2
            else:
                before = counts[2]
        # Refused data, then the slave must be ready again
        expect("refused byte", await m.write(ADDR, [0xFF, 0xEE, 0x11]), [0, 0, 1])
        counts[0] += 1
        counts[1] += 1
        # START and STOP with nothing between, address only, STOP after every byte count
        await m.start(False)
        await m.stop()
        expect("address only", await m.write(ADDR, []), [0])
        counts[0] += 1
        for n in range(3):
            await write_regs(0x80 + 4 * n, [rng.randrange(256) for _ in range(n)])
        for _ in range(8):
            reg, n = rng.randrange(256), rng.choice((1, 2, 3, 5, 8))
            if rng.random() < 0.5:
                await write_regs(reg, [rng.randrange(256) for _ in range(n)])
            else:
                await read_regs(reg, n)
            if rng.random() < 0.3:
                await m.write(other, [rng.randrange(256) for _ in range(2)], foreign=True)
        await read_regs(0x10, 11)
        # The byte fetched after the last one of a read is taken back at the next START
        expect("address only", await m.write(ADDR, []), [0])
        counts[0] += 1
    except (AssertionError, cocotb.triggers.SimTimeoutError) as e:
        errors.append(f"stopped: {type(e).__name__} {e}")
    await Timer(100, "us")

    got = [lib.cs_i2cs_count(i) for i in range(4)]
    if not errors:
        expect("STARTs, bytes written, bytes read, bad records", got, counts + [0])
        expect("registers", [lib.cs_i2cs_reg(i) for i in range(256)], model)
    expect("SDA changes with SCL high", int(dut.glitches.value), 0)
    setup, valid = float(dut.setup_min.value), float(dut.valid_max.value)
    if setup < SETUP:
        errors.append(f"set-up time {setup} ns")
    if valid > (900 if KHZ == 400 else 3450):
        errors.append(f"data valid after {valid} ns")
    expect("link errors", (lib.cs_bad(), sum(lib.cs_nacks(s) for s in range(4))), (0, 0))
    if not errors:
        expect("LINK_HDR_ERR", await read_csr(dut, 0x62), 0)
    dut._log.info(
        f"I2C slave {KHZ} kHz, SCL low {LOW} high {HIGH} ns: {transfers} transfers, {counts[1]} bytes in, {counts[2]} out, "
        f"{len(errors)} errors; set-up {setup:.0f} ns, data valid {valid:.0f} ns, "
        f"SCL held {int(dut.held.value)} times, {float(dut.stretch_max.value) / 1000:.1f} us at most"
    )
    for e in errors[:5]:
        dut._log.info(f"  Error: {e}")
    assert (not errors) != FAIL