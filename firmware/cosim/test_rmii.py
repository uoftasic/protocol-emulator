# SPDX-License-Identifier: Apache-2.0
"""10 Mbit/s Ethernet over RMII on the chip RTL: MDIO, RMII TX and RMII RX programs at once.
test_rgmii.py runs the same test over RGMII.

SCENARIO = tx, rx or duplex. The link bytes are made and read by firmware/common/pem_eth.c; the
frames on the RMII pins are made and checked here, with zlib's CRC.

BUILD=1 turns on the frame builder of the chip (ETH_CFG): the MCU stores a header once and then
sends only payloads, half of them behind the stored header and half as whole frames without FCS.
The chip adds count, header, padding and FCS; the frames on the wire must be the same.
"""

import ctypes
import os
import random
import zlib

import cocotb
from cocotb.triggers import ClockCycles, Timer

from test_cosim import lib, read_csr, uart_send, write_csr

SCENARIO = os.environ.get("SCENARIO", "duplex")
BUILD = os.environ.get("BUILD") == "1"
RGMII = os.environ.get("ETH_IF") == "rgmii"
TX, RX, MDIO, TXC = range(4)                # core and SM numbers
PROGRAMS = {TX: 19, RX: 20, MDIO: 21, TXC: 22} if RGMII else {TX: 4, RX: 5, MDIO: 6}
NONE, FRAME, BAD, ITEM = range(4)

for name in ("load", "num_writes", "write", "eth_len", "eth_bad_bytes", "eth_item"):
    getattr(lib, f"cs_{name}").restype = ctypes.c_uint32
lib.cs_eth_frame.restype = lib.cs_eth_item_data.restype = ctypes.POINTER(ctypes.c_uint8)
lib.pem_eth_build_tx.restype = ctypes.c_size_t
lib.pem_eth_build_payload.restype = lib.pem_eth_build_header.restype = ctypes.c_size_t
lib.pem_mdio_result.restype = ctypes.c_int32

rng = random.Random(1)


def make_frame(size):
    return bytes(rng.randrange(256) for _ in range(size))


def make_tx_frame(miso, size, i):
    """With BUILD the odd ones start with the stored header; sizes below 14 stay raw."""
    if BUILD and i % 2 and size >= 14:
        return miso.header + make_frame(size - 14)
    return make_frame(size)


def with_fcs(frame):
    frame = frame.ljust(60, b"\0")
    return frame + zlib.crc32(frame).to_bytes(4, "little")


class Miso:
    """The byte stream the MCU's DMA sends."""

    def __init__(self):
        self.data = bytearray()
        self.seq = ctypes.c_uint8(0)
        self.mdio_seq = 0
        self.header = None

    def frame(self, frame):
        """A whole frame, without FCS. With BUILD, every other one goes as a payload behind the
        stored header, if it starts with that header."""
        out = (ctypes.c_uint8 * 1640)()
        if not BUILD:
            n = lib.pem_eth_build_tx(out, TX, ctypes.byref(self.seq), frame, ctypes.c_size_t(len(frame)))
        elif frame[:14] == self.header:
            payload = frame[14:]
            n = lib.pem_eth_build_payload(out, TX, ctypes.byref(self.seq), payload, ctypes.c_size_t(len(payload)), True)
        else:
            n = lib.pem_eth_build_payload(out, TX, ctypes.byref(self.seq), frame, ctypes.c_size_t(len(frame)), False)
        assert 0 < n <= 1640
        self.data += bytes(out[:n])

    def store_header(self, header):
        out = (ctypes.c_uint8 * 64)()
        n = lib.pem_eth_build_header(out, TX, ctypes.byref(self.seq), header)
        assert n == 18
        self.data += bytes(out[:n])
        self.header = header

    def mdio(self, write, reg, value=0, phy=1):
        out = (ctypes.c_uint8 * 8)()
        lib.pem_mdio_build(out, write, phy, reg, value)
        self.data += bytes([0x80 | MDIO << 4 | 7, self.mdio_seq]) + bytes(out)
        self.mdio_seq = self.mdio_seq + 8 & 0xFF


def rmii_dibits(data, preamble, toggle):
    """{CRS_DV, RXD} per di-bit. With toggle, the carrier ends 4 nibbles before the data."""
    data = b"\x55" * preamble + b"\xD5" + data
    bits = [4] * 3      # carrier before the data is valid
    for i, byte in enumerate(data):
        for d in range(4):
            dv = not (toggle and i >= len(data) - 2 and d % 2 == 0)
            bits.append(4 * dv | byte >> 2 * d & 3)
    return bits


def rgmii_nibbles(data, preamble, toggle):
    """{RX_CTL, RXD} per RXC period. toggle has no meaning here."""
    data = b"\x55" * preamble + b"\xD5" + data
    return [16 | byte >> shift & 15 for byte in data for shift in (0, 4)]


# Entries of rxd.hex per byte, the line between frames (RGMII: link up, 10 Mbit/s, full duplex),
# and what one entry lasts
to_wire, IDLE, UNIT_US = (rgmii_nibbles, 0x9, 0.4) if RGMII else (rmii_dibits, 0, 0.2)


@cocotb.test()
async def test_rmii(dut):
    miso, rxd = Miso(), [IDLE] * 20
    sent, wanted, bad = [], [], 0          # wanted: good frames the MCU must receive

    # A PHY is set up over MDIO first: identify it, then advertise 10BASE-T full duplex only
    miso.mdio(0, 2)
    miso.mdio(0, 3)
    miso.mdio(1, 4, 0x0041)
    miso.mdio(0, 4)
    miso.mdio(0, 2, phy=9)
    mdio_wanted = [*((0x0022, 0x1611) if RGMII else (0x0007, 0xC0F1)), None, 0x0041, -1]

    if BUILD:
        miso.store_header(bytes.fromhex("02 00 00 00 00 01 02 50 45 4d 00 02 08 00"))
    if SCENARIO == "tx":
        # 14 and 59 are padded. With the FCS, 252, 508 and 1020 end on a multiple of 256.
        sizes = (14, 59, 60, 61, 251, 252, 253, 508, 1020, 1514, 60, 1514)
        if BUILD:   # also a header alone, and both sides of 60 with the header
            sizes += (15, 14, 45, 46, 47, 73, 74, 75, 1513)
        for i, size in enumerate(sizes):
            sent.append(make_tx_frame(miso, size, i))
            miso.frame(sent[-1])
            if BUILD and i == 14:       # another header between frames
                miso.store_header(bytes.fromhex("ff ff ff ff ff ff 02 50 45 4d 00 02 88 b5"))
    if SCENARIO == "rx":
        gap = round(9.6 / UNIT_US)
        for i, size in enumerate((60, 61, 62, 63, 64, 300, 1514, 1514, 60, 60, 60, 100)):
            frame = with_fcs(make_frame(size))
            wanted.append(frame[:-4])
            # A LAN8720 may leave out the preamble at 10 Mbit/s; receivers see gaps down to 47 bits
            rxd += to_wire(frame, 0 if i % 3 == 2 else 7, i % 2)
            if i in (4, 6):                 # 4 dribble bits after the frame
                rxd += [0x1A] if RGMII else [6, 5]
            rxd += [IDLE] * (gap // 2 if i > 7 else gap)
            if i in (2, 5):                 # a wrong bit, and a fragment
                broken = bytearray(with_fcs(make_frame(80)))
                broken[40] ^= 0x10
                rxd += to_wire(broken if i == 2 else broken[:30], 7, 0) + [IDLE] * gap
                bad += 1
    if SCENARIO == "duplex":
        for i, size in enumerate((1514, 60, 1514, 60, 60, 1514, 60, 1514, 1000)):
            sent.append(make_tx_frame(miso, size, i))
            miso.frame(sent[-1])
            if size > 1000:                 # poll the link state during the traffic
                miso.mdio(0, 1)
                mdio_wanted.append(0x7809)
        for size in (*range(60, 76), 1514, 1514, 1514, 1511, 60, 60):
            frame = with_fcs(make_frame(size))
            wanted.append(frame[:-4])
            rxd += to_wire(frame, 7, 1) + [IDLE] * round(9.6 / UNIT_US)

    with open("miso.hex", "w") as f:
        f.write("\n".join(f"{b:02x}" for b in miso.data))
    with open("rxd.hex", "w") as f:
        f.write("\n".join(f"{d:x}" for d in rxd))

    lib.cs_init()
    lib.cs_eth_init(RX)
    await ClockCycles(dut.clk, 10)
    dut.rst_n.value = 1
    await ClockCycles(dut.clk, 10)
    at = 0
    for core, prog in PROGRAMS.items():
        at = lib.cs_load(prog, core, at)
        assert at, "the programs do not fit"
    for i in range(lib.cs_num_writes()):
        w = lib.cs_write(i)
        await uart_send(dut, [0x01 if w >> 24 else 0x03, w >> 16 & 0xFF, w >> 8 & 0xFF, w & 0xFF])
    for sm in PROGRAMS:
        await write_csr(dut, 0x64 + sm, 0)  # no ACKs: mode 1 uses the clock for flow control
    if RGMII:       # PHY 15 and 16 high, from pins 7 and 6 of the RX core: they select the port in the FPGA wrapper
        for addr, value in ((0x3E, 0xC0), (0x3F, 0xC0), (0x17, 0x2F), (0x18, 0x2E)):
            await write_csr(dut, addr, value)
    if BUILD:
        await write_csr(dut, 0x6D, 1 | TX << 1)
        assert await read_csr(dut, 0x6D) == 1 | TX << 1, "ETH_CFG"
    await write_csr(dut, 0x61, 0x0044)
    await write_csr(dut, 0x60, 0x0033)
    for core in PROGRAMS:
        await write_csr(dut, 0x20 + 0x10 * core, 0x0002)
    assert await read_csr(dut, 0x02) & 0x4 == 0, "a CSR write was rejected"
    assert await read_csr(dut, 0x07) == 0, "a pin mapping was rejected"

    dut.go.value = 1
    bytes_out = sum(max(len(f), 60) + 4 + 8 + 14 for f in sent)
    await Timer(int(max(bytes_out * 0.8, len(rxd) * UNIT_US)) + 1300, "us")
    dut.go.value = 0
    await Timer(10, "us")
    assert await read_csr(dut, 0x62) == 0, "LINK_HDR_ERR"
    status = [await read_csr(dut, 0x68 + sm) for sm in PROGRAMS]
    assert not any(status), f"NACKs or bytes left in a FIFO: {[hex(s) for s in status]}"

    # ---- Frames on the wire ----
    wire = [line.split() for line in open("tx.log")]
    gaps = [int(gap) for gap, _ in wire[1:]]
    assert len(wire) == len(sent), f"{len(wire)} of {len(sent)} frames sent"
    for i, (frame, (_, data)) in enumerate(zip(sent, wire)):
        assert bytes.fromhex(data) == b"\x55" * 7 + b"\xD5" + with_fcs(frame), f"TX frame {i}"
    assert int(dut.tx_errors.value) == 0, "TXD or TX_EN changed inside a di-bit"
    if RGMII:
        assert int(dut.txc_errors.value) == 0, "TXC is not 2.5 MHz without a gap"
        assert int(dut.i2c_errors.value) == 0, "traffic on the I2C bus of the board"
        setup, hold = dut.setup_min.value, dut.hold_min.value
        assert not sent or (setup >= 20 and hold >= 20), f"TXD against TXC: {setup} ns, {hold} ns"
    assert all(gap >= 480 for gap in gaps), f"inter-frame gap below 9.6 us: {gaps}"
    assert int(dut.mdio_errors.value) == 0, "MDIO timing"

    # ---- What the MCU received ----
    received, dropped, mdio_bytes = [], 0, []
    left, idle, inside, between = 0, 0, 0, 99       # idle MOSI bytes inside and between frames
    fresh = True
    for line in open("mosi.log"):
        byte = int(line, 16)
        event = lib.cs_eth_rx(byte)
        if left:
            left -= 1
        elif byte == 0:
            idle += 1
        else:
            left = (byte & 15) + 1
            if byte >> 4 & 3 == RX:
                if not fresh:
                    inside = max(inside, idle)
                elif received or dropped:
                    between = min(between, idle)
                idle, fresh = 0, False
        fresh = fresh or event in (FRAME, BAD)
        if event == FRAME:
            received.append(bytes(lib.cs_eth_frame()[: lib.cs_eth_len()]))
        elif event == BAD:
            dropped += 1
        elif event == ITEM:
            item = lib.cs_eth_item()
            assert item >> 8 == MDIO, f"unexpected item {item:#x}"
            mdio_bytes += lib.cs_eth_item_data()[: item & 0xFF]
    assert lib.cs_eth_bad_bytes() == 0

    # The block function must give the same frames, whatever the block sizes
    stream, pos, frames = bytes(int(line, 16) for line in open("mosi.log")), 0, []
    lib.cs_eth_init(RX)
    used = ctypes.c_uint32()
    while pos < len(stream):
        block = stream[pos : pos + rng.randrange(1, 40)]
        event = lib.cs_eth_rx_block(block, len(block), ctypes.byref(used))
        if event == FRAME:
            frames.append(bytes(lib.cs_eth_frame()[: lib.cs_eth_len()]))
        pos += used.value
    assert frames == received, "pem_eth_rx differs from pem_eth_rx_byte"
    assert [len(f) for f in received] == [len(f) for f in wanted], f"{dropped} dropped"
    assert dropped == bad, f"{dropped} bad frames reported, {bad} sent"
    assert received == wanted, "RX frame data"

    assert len(mdio_bytes) == 8 * len(mdio_wanted)
    for i, value in enumerate(mdio_wanted):
        got = lib.pem_mdio_result((ctypes.c_uint8 * 8)(*mdio_bytes[8 * i : 8 * i + 8]))
        assert value is None or got == value, f"MDIO access {i}: {got:#x}, expected {value:#x}"

    tx_level = int(dut.tx_level_min.value)
    assert not sent or 0 < tx_level < 99, "TX FIFO level: ran empty, or not measured"
    assert not wanted or 0 < int(dut.rx_level_max.value) < 8, "RX: the link FIFO filled up"
    margins = [f"TX FIFO >= {tx_level} of 8"] if sent else []
    if wanted:
        margins.append(f"RX FIFO <= {int(dut.rx_level_max.value)} of 8, idle MOSI bytes in a frame <= {inside}, "
                       f"between >= {between}")
    if RGMII and sent:
        margins.append(f"TXD setup {setup} ns, hold {hold} ns")
    dut._log.info(
        f"{'RGMII' if RGMII else 'RMII'} {SCENARIO}{' built on chip' if BUILD else ''}: {at} IMEM words, TX {len(sent)} frames, gap {min(gaps, default=0) * 0.02:.2f} us, "
        f"RX {len(received)} frames, {dropped} bad ones dropped, MDIO {len(mdio_wanted)} accesses; {'; '.join(margins)}"
    )
