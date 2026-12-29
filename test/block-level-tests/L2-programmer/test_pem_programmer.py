"""Block-level tests: pem_programmer with the real uart_controller and pem_engine.

Everything goes through the serial pins. IMEM contents are checked by looking
into the engine's pem_imem, because the engine has no IMEM read port.
"""

import random

import cocotb
from cocotb.clock import Clock
from cocotb.triggers import ClockCycles, RisingEdge

CLKS_PER_BIT = 16
TIMEOUT_CYCLES = 2000
BYTE_CLKS = 10 * CLKS_PER_BIT

PING, CSR_RD, CSR_WR, IMEM_RD, IMEM_WR, NACK = 0xA5, 0xC0, 0xC1, 0x10, 0x11, 0xEE
KNOWN = {PING, CSR_RD, CSR_WR, IMEM_WR}

CAPABILITIES, CORE_CTRL, CORE_STATUS = 0x00, 0x01, 0x02
WRAP = [0x23 + 0x10 * core for core in range(4)]
SM_CTRL0 = 0x20
CONT_RUN = 0x0002


class Host:
    def __init__(self, dut):
        self.dut = dut
        self.rx = []
        self.timeouts = 0
        self.bad_cmds = 0
        cocotb.start_soon(self._receive())
        cocotb.start_soon(self._pulses())

    async def _receive(self):
        while True:
            await RisingEdge(self.dut.clk)
            if self.dut.uart_tx.value != 0:
                continue
            await ClockCycles(self.dut.clk, CLKS_PER_BIT // 2)
            if self.dut.uart_tx.value != 0:
                continue
            value = 0
            for bit in range(8):
                await ClockCycles(self.dut.clk, CLKS_PER_BIT)
                value |= int(self.dut.uart_tx.value) << bit
            await ClockCycles(self.dut.clk, CLKS_PER_BIT)
            assert self.dut.uart_tx.value == 1, "UART TX framing error"
            self.rx.append(value)

    async def _pulses(self):
        while True:
            await RisingEdge(self.dut.clk)
            if self.dut.rst.value == 0:
                self.timeouts += int(self.dut.pkt_timeout.value)
                self.bad_cmds += int(self.dut.bad_cmd.value)

    async def send(self, data):
        for byte in data:
            for bit in [0] + [(byte >> i) & 1 for i in range(8)] + [1]:
                self.dut.uart_rx.value = bit
                await ClockCycles(self.dut.clk, CLKS_PER_BIT)

    async def replies(self, count):
        """Take count 4-byte replies, and check that nothing extra arrives."""
        for _ in range(count * 4 + 8):
            if len(self.rx) >= count * 4:
                break
            await ClockCycles(self.dut.clk, BYTE_CLKS)
        await ClockCycles(self.dut.clk, 2 * BYTE_CLKS)
        got, self.rx = self.rx, []
        assert len(got) == count * 4, f"expected {count} replies, got bytes {[hex(b) for b in got]}"
        return [tuple(got[i:i + 4]) for i in range(0, len(got), 4)]

    async def cmd(self, op, addr=0, data=0):
        await self.send(packet(op, addr, data))
        return (await self.replies(1))[0]

    async def write(self, addr, data):
        assert await self.cmd(CSR_WR, addr, data) == (CSR_WR, addr, data >> 8, data & 0xFF)

    async def read(self, addr):
        op, echo, high, low = await self.cmd(CSR_RD, addr)
        assert (op, echo) == (CSR_RD, addr)
        return high << 8 | low


def packet(op, addr, data=0):
    return [op, addr, data >> 8, data & 0xFF]


def imem(dut, index):
    return int(dut.u_engine.u_imem.mem_q[index].value)


async def start(dut):
    cocotb.start_soon(Clock(dut.clk, 20, unit="ns").start())
    dut.uart_rx.value = 1
    dut.rst.value = 1
    await ClockCycles(dut.clk, 5)
    dut.rst.value = 0
    await ClockCycles(dut.clk, 5)
    return Host(dut)


@cocotb.test()
async def test_ping(dut):
    host = await start(dut)
    assert await host.cmd(PING, 0x5A, 0xFFFF) == (PING, 0x5A, 0x50, 0x45)


@cocotb.test()
async def test_csr_read_write(dut):
    host = await start(dut)
    assert await host.read(CAPABILITIES) == 0x0F13
    for core, addr in enumerate(WRAP):
        await host.write(addr, 0xF450 + core)
    for core, addr in enumerate(WRAP):
        assert await host.read(addr) == 0x0450 + core      # WRAP is 11 bits
    assert await host.read(CORE_STATUS) == 0x0001           # halted, no access error


@cocotb.test()
async def test_ack_is_not_acceptance(dut):
    """The reply to a write is an echo. A rejected CSR write shows in CORE_STATUS[2]."""
    host = await start(dut)
    await host.write(0x70, 0x1234)
    assert await host.read(CORE_STATUS) == 0x0005
    await host.write(CORE_STATUS, 0x0004)
    assert await host.read(CORE_STATUS) == 0x0001


@cocotb.test()
async def test_imem_load(dut):
    """Full image, with a core bank CSR access before every word."""
    host = await start(dut)
    words = [random.getrandbits(16) for _ in range(32)]
    for addr, word in enumerate(words):
        await host.read(WRAP[addr % 4])
        assert await host.cmd(IMEM_WR, addr, word) == (IMEM_WR, addr, word >> 8, word & 0xFF)
    assert [imem(dut, i) for i in range(32)] == words


@cocotb.test()
async def test_imem_address_alias(dut):
    """Only addr[4:0] counts. 0x20-0x5F must not put a core bank on the CSR bus: the
    engine drops IMEM writes while one is addressed."""
    host = await start(dut)
    for base in range(0x00, 0x100, 0x20):
        word = 0xA500 | base
        await host.cmd(IMEM_WR, base + 7, word)
        assert imem(dut, 7) == word, f"IMEM write to 0x{base + 7:02x} was dropped but acknowledged"


@cocotb.test()
async def test_imem_write_dropped_while_running(dut):
    """Engine write gate: no IMEM write while a core runs, and no error either."""
    host = await start(dut)
    await host.cmd(IMEM_WR, 0, 0x0000)                      # JMP 0
    await host.cmd(IMEM_WR, 9, 0x1111)
    await host.write(SM_CTRL0, CONT_RUN)
    assert await host.read(CORE_STATUS) & 1 == 0, "core 0 should be running"
    assert (await host.cmd(IMEM_WR, 9, 0x2222))[0] == IMEM_WR
    assert imem(dut, 9) == 0x1111
    await host.write(CORE_CTRL, 0x0002)                     # freeze: writes are allowed again
    await host.cmd(IMEM_WR, 9, 0x3333)
    assert imem(dut, 9) == 0x3333


@cocotb.test()
async def test_imem_read_is_nacked(dut):
    """The engine has no IMEM read port, so a read must not report a made-up 0x0000."""
    host = await start(dut)
    await host.cmd(IMEM_WR, 3, 0xBEEF)
    assert await host.cmd(IMEM_RD, 3) == (NACK, 3, 0x00, IMEM_RD)


@cocotb.test()
async def test_unknown_commands(dut):
    host = await start(dut)
    await host.cmd(IMEM_WR, 0x03, 0x5555)
    await host.write(WRAP[0], 0x0123)
    bad = [op for op in range(0, 256, 5) if op not in KNOWN] + [0x01, 0x02, 0x03, 0x7F, 0xFF]
    for op in bad:
        assert await host.cmd(op, WRAP[0], 0xFFFF) == (NACK, WRAP[0], 0x00, op)
    assert host.bad_cmds == len(bad)
    assert await host.read(WRAP[0]) == 0x0123
    assert imem(dut, 3) == 0x5555


@cocotb.test()
async def test_timeout_resync(dut):
    host = await start(dut)
    for count in (1, 2, 3):
        await host.send(packet(CSR_WR, WRAP[0], 0x0777)[:count])
        await ClockCycles(dut.clk, TIMEOUT_CYCLES + 20)
        assert host.timeouts == count
        assert await host.read(CAPABILITIES) == 0x0F13
    assert await host.read(WRAP[0]) != 0x0777
    # A slow host, just inside the window, is not cut off
    for byte in packet(PING, 1):
        await host.send([byte])
        await ClockCycles(dut.clk, TIMEOUT_CYCLES - BYTE_CLKS - 50)
    assert (await host.replies(1))[0] == (PING, 1, 0x50, 0x45)
    assert host.timeouts == 3


@cocotb.test()
async def test_pipelined_load(dut):
    """A whole image and the core setup, sent without waiting for any reply."""
    host = await start(dut)
    words = [random.getrandbits(16) for _ in range(32)]
    packets = [packet(IMEM_WR, a, w) for a, w in enumerate(words)]
    packets += [packet(CSR_WR, addr, 0x0100 + i) for i, addr in enumerate(WRAP)]
    await host.send([b for p in packets for b in p])
    assert await host.replies(len(packets)) == [tuple(p) for p in packets]
    assert [imem(dut, i) for i in range(32)] == words


@cocotb.test()
async def test_soft_reset(dut):
    """The engine soft reset must not eat its own reply, and keeps the program."""
    host = await start(dut)
    await host.cmd(IMEM_WR, 0, 0x0000)
    await host.cmd(IMEM_WR, 31, 0xCAFE)
    await host.write(SM_CTRL0, CONT_RUN)
    await host.write(CORE_CTRL, 0x0001)
    assert await host.read(CORE_STATUS) == 0x0001
    assert imem(dut, 31) == 0xCAFE


@cocotb.test()
async def test_reset_mid_reply(dut):
    host = await start(dut)
    await host.send(packet(PING, 0) + packet(PING, 1)[:2])
    await ClockCycles(dut.clk, BYTE_CLKS)
    dut.rst.value = 1
    await ClockCycles(dut.clk, 3)
    assert dut.uart_tx.value == 1
    dut.rst.value = 0
    await ClockCycles(dut.clk, 12 * BYTE_CLKS)
    host.rx.clear()
    assert await host.read(CAPABILITIES) == 0x0F13


@cocotb.test()
async def test_random(dut):
    """Random packets in random bursts against a model of WRAP[0..3] and IMEM."""
    host = await start(dut)
    rng = random.Random(1)
    wrap = {addr: await host.read(addr) for addr in WRAP}
    mem = {}
    for _ in range(80):
        burst, expected = [], []
        for _ in range(rng.randint(1, 8)):
            op = rng.choice([PING, CSR_RD, CSR_WR, IMEM_WR, IMEM_WR, 0x00, 0xC2, 0x13])
            data = rng.getrandbits(16)
            addr = rng.choice(WRAP) if op in (CSR_RD, CSR_WR) else rng.getrandbits(8)
            burst += packet(op, addr, data)
            reply = packet(op, addr, data)
            if op == PING:
                reply = packet(op, addr, 0x5045)
            elif op == CSR_RD:
                reply = packet(op, addr, wrap[addr])
            elif op == CSR_WR:
                wrap[addr] = data & 0x07FF
            elif op == IMEM_WR:
                mem[addr & 31] = data
            else:
                reply = packet(NACK, addr, op)
            expected.append(tuple(reply))
        await host.send(burst)
        assert await host.replies(len(expected)) == expected
    assert {i: imem(dut, i) for i in mem} == mem
    assert await host.read(CORE_STATUS) == 0x0001
