# SPDX-License-Identifier: Apache-2.0
"""pem_eth_frame against a Python model: prefix, header load, count, padding, FCS, bypass, clear.

Both sides stall at random. The core side takes a byte only while o_valid is high, as a core does.
"""

import random
import zlib

import cocotb
from cocotb.clock import Clock
from cocotb.triggers import ReadOnly, RisingEdge

HDR, LOAD = 0x8000, 0x4000


def prefix(length, flags=0):
    p = flags | length
    return bytes([p & 0xFF, p >> 8])


def expected(header, payload, with_hdr):
    """Bytes the core must see for one frame."""
    body = (header if with_hdr else b"") + payload
    body = body.ljust(60, b"\0")
    body += zlib.crc32(body).to_bytes(4, "little")
    return (len(body) - 1).to_bytes(2, "little") + body


class Bench:
    def __init__(self, dut, rng, in_stall, out_stall):
        self.dut, self.rng = dut, rng
        self.in_stall, self.out_stall = in_stall, out_stall
        self.src = bytearray()
        self.got = bytearray()
        dut.i_valid.value = 0
        dut.i_ready.value = 0
        dut.i_data.value = 0
        dut.i_clear.value = 0

    async def run(self, cycles_after_empty=200):
        """Move bytes until the source is empty and the output stays quiet."""
        dut, quiet = self.dut, 0
        while quiet < cycles_after_empty:
            valid = bool(self.src) and self.rng.random() >= self.in_stall
            dut.i_valid.value = int(valid)
            dut.i_data.value = self.src[0] if valid else self.rng.randrange(256)
            dut.i_ready.value = int(self.rng.random() >= self.out_stall)
            await ReadOnly()
            # A core raises ready only together with valid; model that by masking
            out_xfer = int(dut.o_valid.value) and int(dut.i_ready.value)
            in_xfer = valid and int(dut.o_ready.value)
            if out_xfer:
                self.got.append(int(dut.o_data.value))
            await RisingEdge(dut.clk)
            if in_xfer:
                self.src.pop(0)
            quiet = 0 if (self.src or out_xfer) else quiet + 1


async def start(dut):
    cocotb.start_soon(Clock(dut.clk, 20, unit="ns").start())
    dut.rst.value = 1
    dut.i_enable.value = 1
    dut.i_clear.value = 0
    dut.i_valid.value = 0
    dut.i_ready.value = 0
    for _ in range(3):
        await RisingEdge(dut.clk)
    dut.rst.value = 0
    await RisingEdge(dut.clk)


@cocotb.test()
async def test_frames(dut):
    """Header load, frames with and without header, every padding boundary, under stalls."""
    await start(dut)
    rng = random.Random(7)
    for in_stall, out_stall in ((0.0, 0.0), (0.5, 0.0), (0.0, 0.7), (0.6, 0.6)):
        b = Bench(dut, rng, in_stall, out_stall)
        want = bytearray()
        header = bytes(rng.randrange(256) for _ in range(14))
        b.src += prefix(0, LOAD) + header
        sizes = [0, 1, 13, 45, 46, 47, 59, 60, 61, 255, 256, 1500, 1514, 2047]
        for i, size in enumerate(sizes):
            payload = bytes(rng.randrange(256) for _ in range(size))
            for with_hdr in (True, False):
                b.src += prefix(size, HDR if with_hdr else 0) + payload
                want += expected(header, payload, with_hdr)
            if i == 6:      # a new header between frames
                header = bytes(rng.randrange(256) for _ in range(14))
                b.src += prefix(0, LOAD) + header
        await b.run()
        assert b.got == want, f"stalls {in_stall}/{out_stall}: first difference at " \
            f"{next(i for i in range(min(len(b.got), len(want)) + 1) if i >= len(b.got) or i >= len(want) or b.got[i] != want[i])}" \
            f" of {len(want)} bytes, got {len(b.got)}"
    dut._log.info("frames: all sizes, with and without header, under stalls")


@cocotb.test()
async def test_bypass_and_clear(dut):
    """i_enable low is a wire; i_clear in the middle of a frame resynchronizes; the header stays."""
    await start(dut)
    rng = random.Random(3)
    header = bytes(range(0xA0, 0xAE))
    b = Bench(dut, rng, 0.3, 0.3)
    b.src += prefix(0, LOAD) + header
    await b.run()
    assert b.got == b""

    # Half a frame, then a clear
    b.src += prefix(100, HDR) + bytes(40)
    await b.run(cycles_after_empty=50)
    dut.i_clear.value = 1
    await RisingEdge(dut.clk)
    dut.i_clear.value = 0
    b.got.clear()
    payload = bytes(rng.randrange(256) for _ in range(70))
    b.src += prefix(70, HDR) + payload
    await b.run()
    assert b.got == expected(header, payload, True), "after a clear"

    # Bypass
    dut.i_enable.value = 0
    b.got.clear()
    raw = bytes(rng.randrange(256) for _ in range(300))
    b.src += raw
    await b.run()
    assert b.got == raw, "bypass"

    # On again: the state starts at the prefix, the header is still there
    dut.i_enable.value = 1
    b.got.clear()
    b.src += prefix(3, HDR) + b"abc"
    await b.run()
    assert b.got == expected(header, b"abc", True), "header kept over bypass"
    dut._log.info("bypass and clear")
