# SPDX-License-Identifier: Apache-2.0
"""Protocol programs (firmware/common/pem_programs.c) on the chip RTL inside the FPGA wrapper.

Three cores run at once: UART TX and UART RX, plus the SPI or the I2C master (COMBO = spi, i2c, or
i2c_od for the one that allows clock stretching). The peers are the models in tb_board.v and the
UART functions here. COMBO = uart tests the UART programs at another BAUD.
"""

import ctypes
import os

import cocotb
from cocotb.triggers import ClockCycles, FallingEdge, Timer, ValueChange, with_timeout

from test_cosim import lib, read_csr, uart_receive, uart_send, write_csr

COMBO = os.environ.get("COMBO", "spi")
FAST = int(os.environ.get("FAST", "0"))     # I2C at 400 kHz
AD7928 = int(os.environ.get("AD7928", "0"))
FAIL = os.environ.get("EXPECT") == "fail"   # the I2C timing check must find errors
STRETCH = int(os.environ.get("STRETCH", "0"))
BAUD = int(os.environ.get("BAUD", "115200"))
SKEW = float(os.environ.get("SKEW", "0"))   # percent, baud rate error of the peer
OD = COMBO == "i2c_od"
SCLK_SEL = 0 if COMBO == "uart" else 1
UART_TX, UART_RX, SPI, I2C = 0, 1, 2, 3    # program numbers, also the core and SM numbers

for name in ("load", "num_writes", "write", "i2c_unit", "rx_byte_at", "load_div", "uart_clkdiv", "i2c_od_unit", "i2c_od_result"):
    getattr(lib, f"cs_{name}").restype = ctypes.c_uint32


class Mcu:
    """Link traffic: queues per SM, and the bytes received from each SM."""

    def __init__(self, dut):
        self.dut = dut
        self.queues = {s: [] for s in range(4)}
        self.taken = [0] * 4
        self.bytes = 0
        cocotb.start_soon(self._run())

    async def _run(self):
        self.dut.miso_next.value = lib.cs_dma_next()
        while True:
            await ValueChange(self.dut.rx_tick)
            ms = self.bytes // 781          # 1.28 us per byte
            self.bytes += 1
            lib.cs_rx_byte(int(self.dut.mosi_byte.value), ms)
            for sm, queue in self.queues.items():
                while queue and lib.cs_send(sm, queue[0]):
                    queue.pop(0)
            lib.cs_service(ms)
            self.dut.miso_next.value = lib.cs_dma_next()

    async def receive(self, sm, count, timeout_us=8000):
        for _ in range(timeout_us // 5):
            if lib.cs_rx_len(sm) - self.taken[sm] >= count:
                break
            await Timer(5, "us")
        start = self.taken[sm]
        self.taken[sm] = min(start + count, lib.cs_rx_len(sm))
        return [lib.cs_rx_byte_at(sm, i) for i in range(start, self.taken[sm])]


async def uart_traffic(dut, mcu, count):
    """Both UART directions at once, against the independent UART functions."""
    to_wire = [(i * 37 + 0x55) & 0xFF for i in range(count)]
    # Bytes 1-3 on this wire are programmer commands
    from_wire = [v if v > 3 else v + 0x80 for v in ((i * 91 + 0xAA) & 0xFF for i in range(count))]
    mcu.queues[UART_TX] += to_wire

    async def collect():
        return [await uart_receive(dut) for _ in range(count)]

    receiver = cocotb.start_soon(collect())
    await uart_send(dut, from_wire)
    assert await mcu.receive(UART_RX, count) == from_wire, "UART RX program"
    assert await receiver == to_wire, "UART TX program"


async def spi_traffic(dut, mcu, frames):
    """Channel scan. The result of a frame belongs to the command of the frame before."""
    channels = [(i * 3 + 1) % 8 for i in range(frames)]
    results = []
    for ch in channels:
        if AD7928:
            command = 0x8310 | ch << 10
        else:
            command = 0x8800 | (ch & 1) << 14 | (ch >> 1) << 12
        mcu.queues[SPI] += [command >> 8, command & 0xFF]
        high, low = await mcu.receive(SPI, 2)
        results.append(high << 8 | low)
    expected = [((ch << 12 | ch << 9) | 0x05A) if AD7928 else (ch << 13 | 0x05A0) for ch in channels[:-1]]
    assert results[1:] == expected, ([hex(v) for v in results], [hex(v) for v in expected])
    assert int(dut.adc_errors.value) == 0 and int(dut.adc_frames.value) >= frames


async def i2c_od_transfer(mcu, units):
    """The same with one link byte per SCL pulse."""
    starts, busy = [], False
    for start, data, drive_ack, stop in units:
        starts.append((2 if busy else 1) if start else 0)
        buf = ctypes.create_string_buffer(13)
        n = lib.cs_i2c_od_unit(buf, starts[-1], data, drive_ack, stop)
        mcu.queues[I2C] += buf.raw[:n]
        busy = not stop
    count = sum(9 + 2 * bool(s) + 2 * u[3] for s, u in zip(starts, units))
    raw = await mcu.receive(I2C, count)
    assert len(raw) == count, "I2C program stalled"
    result = []
    for start, unit in zip(starts, units):
        n = 9 + 2 * bool(start) + 2 * unit[3]
        v = lib.cs_i2c_od_result(bytes(raw[:n]), start)
        result.append((v >> 8, v & 1))
        raw = raw[n:]
    return result


async def i2c_transfer(mcu, units):
    if OD:
        return await i2c_od_transfer(mcu, units)
    for unit in units:
        word = lib.cs_i2c_unit(*unit)
        mcu.queues[I2C] += [word >> 8, word & 0xFF]
    raw = await mcu.receive(I2C, 2 * len(units))
    assert len(raw) == 2 * len(units), "I2C program stalled"
    return list(zip(raw[0::2], raw[1::2]))      # (byte on the bus, ACK bit)


async def i2c_read(mcu, reg, count):
    units = [(1, 0x40, 0, 0), (0, reg, 0, 0), (1, 0x41, 0, 0)]
    units += [(0, 0xFF, int(i < count - 1), int(i == count - 1)) for i in range(count)]
    result = await i2c_transfer(mcu, units)
    assert [ack for _, ack in result[:3]] == [0, 0, 0], result
    return [byte for byte, _ in result[3:]]


async def i2c_traffic(dut, mcu):
    assert await i2c_read(mcu, 0x11, 1) == [0x1C]
    values = [0x5A, 0xC3]
    write = [(1, 0x40, 0, 0), (0, 0x0A, 0, 0), (0, values[0], 0, 0), (0, values[1], 0, 1)]
    result = await i2c_transfer(mcu, write)
    assert result == [(0x40, 0), (0x0A, 0), (values[0], 0), (values[1], 0)], result
    assert await i2c_read(mcu, 0x0A, 2) == values
    assert await i2c_transfer(mcu, [(1, 0x60, 0, 1)]) == [(0x60, 1)], "absent address must not be acknowledged"
    await Timer(20, "us")
    assert (int(dut.i2c_errors.value) == 0) != FAIL, f"{int(dut.i2c_errors.value)} I2C timing errors"
    assert (int(dut.i2c_starts.value), int(dut.i2c_stops.value)) == (6, 4)


async def wire_send(dut, data, bit_ps):
    for value in data:
        for bit in [0] + [(value >> i) & 1 for i in range(8)] + [1]:
            dut.uart_rx.value = bit
            await Timer(bit_ps, "ps")


async def wire_receive(dut, count, bit_ps):
    """Samples in the middle of each bit. Returns the bytes and the number of missing stop bits."""
    data, bad = [], 0
    for _ in range(count):
        await FallingEdge(dut.uart_tx)
        await Timer(bit_ps // 2, "ps")
        bits = []
        for _ in range(9):
            await Timer(bit_ps, "ps")
            bits.append(int(dut.uart_tx.value))
        data.append(sum(b << i for i, b in enumerate(bits[:8])))
        bad += bits[8] != 1
    return data, bad


async def uart_only(dut, mcu):
    """Every byte value both ways at once, back to back. PHY 17 keeps the programmer out."""
    count = 256 if BAUD > 100000 else 40
    mcu.queues[3].append(0x80)
    await Timer(50, "us")
    bit_ps = round(1e12 / (BAUD * (1 + SKEW / 100)))
    data = [(i * 101 + 0x55) & 0xFF for i in range(count)]
    receiver = cocotb.start_soon(wire_receive(dut, count, bit_ps))
    mcu.queues[UART_TX] += data
    await wire_send(dut, data[::-1], bit_ps)
    got = await mcu.receive(UART_RX, count, 20000)
    down, bad = await with_timeout(receiver, 100, "ms")
    clean = (got, down, bad) == (data[::-1], data, 0)
    assert clean != FAIL, f"UART errors: RX {got[:8]} TX {down[:8]} stop {bad}"
    mcu.queues[3].append(0)
    await Timer(50, "us")
    return count


@cocotb.test()
async def test_protocol_programs(dut):
    lib.cs_init()
    await ClockCycles(dut.clk, 10)
    dut.rst_n.value = 1
    await ClockCycles(dut.clk, 10)

    at = 0
    cores = [UART_TX, UART_RX, SPI if COMBO == "spi" else I2C]
    for core in cores:
        if core == I2C:
            number, div = {"uart": (18, 0), "i2c_od": (17, 0x10 if FAST else 0x40)}.get(COMBO, (16 if FAST else 3, 0))
        else:
            number, div = core, lib.cs_uart_clkdiv(BAUD) if core < 2 and COMBO == "uart" else 0
        at = lib.cs_load_div(number, core, at, div)
        assert at, "the programs do not fit"
    for i in range(lib.cs_num_writes()):
        w = lib.cs_write(i)
        await uart_send(dut, [0x01 if w >> 24 else 0x03, w >> 16 & 0xFF, w >> 8 & 0xFF, w & 0xFF])
    assert await read_csr(dut, 0x02) & 0x4 == 0, "a CSR write was rejected"
    assert await read_csr(dut, 0x07) == 0, "a pin mapping was rejected"

    mcu = Mcu(dut)
    await write_csr(dut, 0x60, 3 << 4 | SCLK_SEL << 2 | 1)
    for core in cores:
        await write_csr(dut, 0x20 + 0x10 * core, 0x0002)
    # The UART RX program also hears the programmer's traffic: drop that
    await Timer(max(300, 30_000_000 // BAUD), "us")
    mcu.taken[UART_RX] = lib.cs_rx_len(UART_RX)

    count = 30
    if COMBO == "uart":
        count = await uart_only(dut, mcu)
    else:
        uart = cocotb.start_soon(uart_traffic(dut, mcu, count))
    if COMBO == "uart":
        pass
    elif COMBO == "spi":
        await spi_traffic(dut, mcu, 40)
    else:
        dut.stretch.value = STRETCH
        await i2c_traffic(dut, mcu)
        assert not STRETCH or int(dut.stretched.value) > 50, "SCL was not held"
    if COMBO != "uart":
        await uart

    assert await read_csr(dut, 0x62) == 0, "LINK_HDR_ERR"
    assert lib.cs_bad() == 0 and sum(lib.cs_nacks(s) for s in range(4)) == 0
    dut._log.info(f"BOARD {COMBO}: {at} IMEM words, UART {count} bytes each way at {BAUD}{SKEW:+.1f}%, "
                  f"ADC frames {int(dut.adc_frames.value)}, I2C starts {int(dut.i2c_starts.value)}"
                  + (f", SCL {1e6 / float(dut.scl_min.value):.0f} kHz, held {int(dut.stretched.value)} times" if "i2c" in COMBO else ""))
