# SPDX-License-Identifier: Apache-2.0
"""Protocol programs (firmware/common/pem_programs.c) on the chip RTL inside the FPGA wrapper.

Three cores run at once: UART TX and UART RX, plus the SPI or the I2C master (COMBO = spi or
i2c). The peers are the models in tb_board.v and the UART functions here.
"""

import ctypes
import os

import cocotb
from cocotb.triggers import ClockCycles, Timer, ValueChange

from test_cosim import lib, read_csr, uart_receive, uart_send, write_csr

COMBO = os.environ.get("COMBO", "spi")
FAST = int(os.environ.get("FAST", "0"))     # I2C at 400 kHz
AD7928 = int(os.environ.get("AD7928", "0"))
FAIL = os.environ.get("EXPECT") == "fail"   # the I2C timing check must find errors
SCLK_SEL = 1
UART_TX, UART_RX, SPI, I2C = 0, 1, 2, 3    # program numbers, also the core and SM numbers

for name in ("load", "num_writes", "write", "i2c_unit", "rx_byte_at"):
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


async def i2c_transfer(mcu, units):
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


@cocotb.test()
async def test_protocol_programs(dut):
    lib.cs_init()
    await ClockCycles(dut.clk, 10)
    dut.rst_n.value = 1
    await ClockCycles(dut.clk, 10)

    at = 0
    cores = [UART_TX, UART_RX, SPI if COMBO == "spi" else I2C]
    for core in cores:
        at = lib.cs_load(16 if core == I2C and FAST else core, core, at)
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
    await Timer(300, "us")
    mcu.taken[UART_RX] = lib.cs_rx_len(UART_RX)

    uart = cocotb.start_soon(uart_traffic(dut, mcu, 30))
    if COMBO == "spi":
        await spi_traffic(dut, mcu, 40)
    else:
        await i2c_traffic(dut, mcu)
    await uart

    assert await read_csr(dut, 0x62) == 0, "LINK_HDR_ERR"
    assert lib.cs_bad() == 0 and sum(lib.cs_nacks(s) for s in range(4)) == 0
    dut._log.info(f"BOARD {COMBO}: {at} IMEM words, UART 30 bytes each way, "
                  f"ADC frames {int(dut.adc_frames.value)}, I2C starts {int(dut.i2c_starts.value)}"
                  + (f", SCL {1e6 / float(dut.scl_min.value):.0f} kHz" if COMBO == "i2c" else ""))
