# SPDX-FileCopyrightText: © 2024 Tiny Tapeout
# SPDX-License-Identifier: Apache-2.0

"""Top-level tests for tt_um_uoftasic_protocol_emulator.

test_project checks reset and idle pin levels. The UART RX (ui_in[0]) is held
idle-high and the pins are checked after reset.

test_programmer_csr sends 4-byte packets (CMD, ADDR, DATA_HI, DATA_LO) to
pem_programmer at 115200 baud on ui_in[0] and decodes the UART TX on uo_out[0].
Every packet gets a 4-byte reply. The protocol is in
L2-programmer/L2_PROGRAMMER.md.

test_link_csr uses the programmer on the Link CSRs (0x60-0x6F, pem_link_csr):
it checks their reset values, enables the link and sees SCLK toggle on the SPI
pins, stops it again, and checks that a reserved-address write sets the sticky
error.

test_link_echo_data_path is a system test of the link data path: it loads a
PULL / MOV ISR,OSR / PUSH / JMP echo program into core 0 through the programmer,
models the MCU on the SPI pins (MISO driven on SCLK_RX falling edges, MOSI
sampled on SCLK_TX rising edges), sends one MISO record for SM 0, and expects
the same payload back as an SM 0 TX record on MOSI, plus the ACK for the pulled
bytes.

All tests use only top-level ports, so they run against the gate-level netlist
too (GATES=yes).
"""

from collections import deque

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

# Link CSRs (pem_link_csr, layout in L2_PEM_ENGINE.md)
CSR_LINK_CTRL = 0x60       # [0] link_en; [1] mode; [3:2] sclk_sel; [5:4] miso_dly
CSR_LINK_TX_CFG = 0x61
CSR_LINK_HDR_ERR = 0x62
CSR_LINK_SM_CFG0 = 0x64
CSR_LINK_SM_STATUS0 = 0x68
CSR_LINK_RESERVED = 0x6D
LINK_CTRL_RESET = 0x0020
LINK_TX_CFG_RESET = 0x0104
LINK_SM_CFG_RESET = 0x2004
SPI_MASK = 0x0E            # uo_out[3:1]: SCLK_RX, SCLK_TX, MOSI

# Core 0 bank (0x20 + local index, pem_core.sv)
CSR_CORE0_SM_CTRL = 0x20
CONT_RUN = 0x0002

# Instruction words (pem_core.sv encodings, as in the core and core-array benches)
INSN_PULL_BLOCK = 0x80A0                               # PULL block: OSR <- link RX byte
INSN_MOV_ISR_OSR = 0xA000 | (5 << 5) | 7               # MOV ISR, OSR
INSN_PUSH_BLOCK = 0x8020                               # PUSH block: link TX byte <- ISR
INSN_JMP_0 = 0x0000                                    # JMP (always) 0
ECHO_PROGRAM = [INSN_PULL_BLOCK, INSN_MOV_ISR_OSR, INSN_PUSH_BLOCK, INSN_JMP_0]

# SPI framing (pem-link_documentation.md sections 4.4-4.6)
SPI_MISO_BIT = 0x02        # ui_in[1]
SCLK_RX_BIT = 1            # uo_out[1]
SCLK_TX_BIT = 2            # uo_out[2]
MOSI_BIT = 3               # uo_out[3]
LINK_SCLK_DIV8 = 1 << 2    # LINK_CTRL[3:2] = 1: SCLK = clk / 8
LINK_BYTE_CLKS = 8 * 8     # one SPI byte at clk / 8
PAYLOAD_LEN_BY_CODE = {code: code + 1 for code in range(8)} | {8: 12, 9: 16, 10: 24, 11: 32}
ACK_BASE = 0xD0
NACK_BASE = 0xE0


# ui_in has two writers while the link runs: the UART driver (bit 0) and the MCU model
# (SPI_MISO, bit 1). Both may write on the same clock edge, and a value written in this
# time step is not read back until the next, so each writer changes its bit in this copy
# and writes the whole byte.
_ui_in = [0x01]


def set_ui_in(dut, value):
    _ui_in[0] = value & 0xFF
    dut.ui_in.value = _ui_in[0]


def set_ui_in_bit(dut, mask, level):
    set_ui_in(dut, (_ui_in[0] | mask) if level else (_ui_in[0] & ~mask))


def drive_uart_rx(dut, level):
    """Drive UART RX (ui_in[0]) without disturbing SPI_MISO (ui_in[1])."""
    set_ui_in_bit(dut, 0x01, level)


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
    set_ui_in(dut, 0x01)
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
    # SPI_SCLK_RX, SPI_SCLK_TX, SPI_MOSI (uo_out[3:1]) stay low: the link is off after reset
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
    set_ui_in(dut, 0x01)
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


async def start(dut):
    """Clock, idle inputs (UART RX high, SPI_MISO low), reset, and the UART TX monitor."""
    clock = Clock(dut.clk, CLK_PERIOD_NS, unit="ns")
    cocotb.start_soon(clock.start())

    dut.ena.value = 1
    set_ui_in(dut, 0x01)       # UART RX idle high, SPI_MISO low
    dut.uio_in.value = 0

    dut.rst_n.value = 0
    await ClockCycles(dut.clk, 10)
    dut.rst_n.value = 1
    await ClockCycles(dut.clk, 10)

    received = []
    cocotb.start_soon(uart_tx_monitor(dut, received))
    return received


async def read_csr(dut, received, addr):
    reply = await transact(dut, received, CMD_CSR_RD, addr)
    assert reply[:2] == (CMD_CSR_RD, addr), f"CSR_RD 0x{addr:02x} reply wrong, got {reply}"
    return (reply[2] << 8) | reply[3]


async def write_csr(dut, received, addr, value):
    """Write a CSR and check the echo. The echo is not proof that the engine took the
    write: CORE_STATUS[2] is (see L2_PROGRAMMER.md)."""
    reply = await transact(dut, received, CMD_CSR_WR, addr, value)
    assert reply == frame(CMD_CSR_WR, addr, value), f"CSR_WR 0x{addr:02x} echo wrong, got {reply}"


async def count_sclk_edges(dut, clocks):
    """Rising edges of SPI_SCLK_RX (uo_out[1]) and SPI_SCLK_TX (uo_out[2]) over a window."""
    rx = tx = 0
    prev = int(dut.uo_out.value)
    for _ in range(clocks):
        await RisingEdge(dut.clk)
        cur = int(dut.uo_out.value)
        rx += ((cur >> 1) & 1) and not ((prev >> 1) & 1)
        tx += ((cur >> 2) & 1) and not ((prev >> 2) & 1)
        prev = cur
    return rx, tx


@cocotb.test()
async def test_link_csr(dut):
    received = await start(dut)

    dut._log.info("Link CSR reset values")
    ctrl = await read_csr(dut, received, CSR_LINK_CTRL)
    assert ctrl == LINK_CTRL_RESET, f"LINK_CTRL should be 0x{LINK_CTRL_RESET:04x}, got 0x{ctrl:04x}"
    tx_cfg = await read_csr(dut, received, CSR_LINK_TX_CFG)
    assert tx_cfg == LINK_TX_CFG_RESET, f"LINK_TX_CFG should be 0x{LINK_TX_CFG_RESET:04x}, got 0x{tx_cfg:04x}"
    sm_cfg = await read_csr(dut, received, CSR_LINK_SM_CFG0)
    assert sm_cfg == LINK_SM_CFG_RESET, f"LINK_SM_CFG[0] should be 0x{LINK_SM_CFG_RESET:04x}, got 0x{sm_cfg:04x}"
    sm_status = await read_csr(dut, received, CSR_LINK_SM_STATUS0)
    assert sm_status == 0, f"LINK_SM_STATUS[0] should be 0 (FIFOs empty), got 0x{sm_status:04x}"

    rx, tx = await count_sclk_edges(dut, 200)
    assert rx == 0 and tx == 0, f"SCLKs must not run while the link is off ({rx}, {tx} edges)"

    dut._log.info("Enable the link: mode 0, /4, miso_dly 2")
    await write_csr(dut, received, CSR_LINK_CTRL, LINK_CTRL_RESET | 0x1)
    ctrl = await read_csr(dut, received, CSR_LINK_CTRL)
    assert ctrl == LINK_CTRL_RESET | 0x1, f"LINK_CTRL readback 0x{ctrl:04x}"

    # /4 divider: one SCLK period is 4 clk, so 200 clk give about 50 rising edges.
    # In mode 0 SCLK_TX is an exact copy of SCLK_RX.
    rx, tx = await count_sclk_edges(dut, 200)
    assert 45 <= rx <= 55, f"SCLK_RX should run at clk/4, saw {rx} rising edges in 200 clk"
    assert tx == rx, f"SCLK_TX should follow SCLK_RX in mode 0 ({tx} vs {rx} edges)"

    dut._log.info("Disable the link")
    await write_csr(dut, received, CSR_LINK_CTRL, LINK_CTRL_RESET)
    await ClockCycles(dut.clk, 100)  # the byte in flight finishes, then both SCLKs stop
    rx, tx = await count_sclk_edges(dut, 200)
    assert rx == 0 and tx == 0, f"SCLKs must stop after link_en = 0 ({rx}, {tx} edges)"
    assert (int(dut.uo_out.value) & SPI_MASK) == 0, f"SPI outputs should be 0, uo_out=0x{int(dut.uo_out.value):02x}"

    dut._log.info("Reserved Link CSR write sets the sticky error")
    status = await read_csr(dut, received, CSR_CORE_STATUS)
    assert (status & 0x4) == 0, f"sticky error set before the bad write, CORE_STATUS=0x{status:04x}"
    await write_csr(dut, received, CSR_LINK_RESERVED, 0xFFFF)
    status = await read_csr(dut, received, CSR_CORE_STATUS)
    assert (status & 0x4) != 0, f"write to 0x6D should set the sticky error, CORE_STATUS=0x{status:04x}"
    reserved = await read_csr(dut, received, CSR_LINK_RESERVED)
    assert reserved == 0, f"0x6D should read 0, got 0x{reserved:04x}"


async def load_imem(dut, received, words):
    for addr, word in enumerate(words):
        reply = await transact(dut, received, CMD_IMEM_WR, addr, word)
        assert reply == frame(CMD_IMEM_WR, addr, word), f"IMEM_WR {addr} echo wrong, got {reply}"


class SpiMcu:
    """MCU side of the link, on the top-level pins.

    SCLK is generated by the PEm from clk, so pins are sampled once per clk. MISO
    (ui_in[1]) is driven MSB first, one bit per SCLK_RX falling edge. The PEm takes
    its first sample right after link start, before any falling edge (the start acts
    as a virtual falling edge), so prime() must drive bit 7 of the first byte before
    link_en is set; every later bit follows a real falling edge. Idle bytes (0x00)
    fill the gaps, so queued bytes always start on a byte boundary. MOSI (uo_out[3])
    is sampled on SCLK_TX rising edges and grouped into bytes from the first one.
    """

    def __init__(self, dut):
        self.dut = dut
        self.miso_queue = deque()
        self.miso_bits = deque()
        self.miso_sent = 0
        self.mosi_bytes = []
        cocotb.start_soon(self._run())

    def queue(self, data):
        self.miso_queue.extend(data)

    def prime(self):
        """Drive bit 7 of the first byte (an idle byte). Call before link_en is set."""
        self.miso_bits.clear()
        self.miso_bits.extend([0] * 8)
        self._drive_miso(self.miso_bits.popleft())

    def _drive_miso(self, bit):
        set_ui_in_bit(self.dut, SPI_MISO_BIT, bit)

    async def _run(self):
        prev = 0
        mosi_value = 0
        mosi_count = 0
        while True:
            await RisingEdge(self.dut.clk)
            pins = self.dut.uo_out.value
            cur = pins.to_unsigned() if pins.is_resolvable else 0
            sclk_rx_fell = (prev >> SCLK_RX_BIT) & 1 and not (cur >> SCLK_RX_BIT) & 1
            sclk_tx_rose = (cur >> SCLK_TX_BIT) & 1 and not (prev >> SCLK_TX_BIT) & 1
            if sclk_rx_fell:
                if not self.miso_bits:
                    if self.miso_queue:
                        value = self.miso_queue.popleft()
                        self.miso_sent += 1      # counted when its first bit goes out
                    else:
                        value = 0x00             # idle filler
                    self.miso_bits.extend((value >> (7 - i)) & 1 for i in range(8))
                self._drive_miso(self.miso_bits.popleft())
            if sclk_tx_rose:
                mosi_value = ((mosi_value << 1) | ((cur >> MOSI_BIT) & 1)) & 0xFF
                mosi_count += 1
                if mosi_count == 8:
                    self.mosi_bytes.append(mosi_value)
                    mosi_value = 0
                    mosi_count = 0
            prev = cur

    def mosi_items(self):
        """Parse MOSI bytes into (kind, sm, data) items; idle bytes are skipped.

        A trailing item that is not complete yet is left out."""
        items = []
        data = self.mosi_bytes
        i = 0
        while i < len(data):
            b = data[i]
            if b == 0x00:
                i += 1
            elif b & 0xF0 in (ACK_BASE, NACK_BASE) and b & 0x0C == 0:
                if i + 1 >= len(data):
                    break
                items.append(("ack" if b & 0xF0 == ACK_BASE else "nack", b & 0x3, data[i + 1]))
                i += 2
            elif b >> 6 == 0b10 and (b & 0xF) in PAYLOAD_LEN_BY_CODE:
                length = PAYLOAD_LEN_BY_CODE[b & 0xF]
                if i + 1 + length > len(data):
                    break
                items.append(("tx", (b >> 4) & 0x3, data[i + 1:i + 1 + length]))
                i += 1 + length
            else:
                raise AssertionError(f"unexpected MOSI byte 0x{b:02x} at {i}: {[hex(x) for x in data]}")
        return items


@cocotb.test()
async def test_link_echo_data_path(dut):
    received = await start(dut)
    mcu = SpiMcu(dut)

    dut._log.info("Load the echo program and start core 0")
    # IMEM writes are dropped while a core runs, so the program goes in first
    await load_imem(dut, received, ECHO_PROGRAM)
    await write_csr(dut, received, CSR_CORE0_SM_CTRL, CONT_RUN)

    dut._log.info("Enable the link: mode 0, clk/8, miso_dly 2")
    mcu.prime()
    await write_csr(dut, received, CSR_LINK_CTRL, LINK_CTRL_RESET | LINK_SCLK_DIV8 | 0x1)

    # One SM 0 record, SEQ 0 (the first record after link start), 4 payload bytes.
    # Idle bytes went out while the write's reply came back; they do not move SEQ.
    payload = [0x5A, 0xC3, 0x81, 0x7E]
    mcu.queue([0x80 | (0 << 4) | (len(payload) - 1), 0x00] + payload)

    # tx_batch = 4 (reset value): the core echoes each byte as it is pulled, and the
    # 4 bytes leave as TX records. ack_every = 4: C[0] reaches 4, so an ACK follows.
    # An earlier ACK with C = 1 is allowed: the link ran longer than ack_timeout (32
    # byte times) while the write's reply came back, so the first pulled byte is ACKed.
    def echoed():
        items = mcu.mosi_items()
        got = [b for kind, sm, data in items if kind == "tx" and sm == 0 for b in data]
        acked = any(kind == "ack" and sm == 0 and data == len(payload) for kind, sm, data in items)
        return got, acked, items

    for _ in range(64):
        await ClockCycles(dut.clk, LINK_BYTE_CLKS)
        got, acked, items = echoed()
        if len(got) >= len(payload) and acked:
            break
    got, acked, items = echoed()
    dut._log.info(f"MOSI items: {items}")
    assert mcu.miso_sent == len(payload) + 2, f"MISO record not fully sent ({mcu.miso_sent} bytes)"
    assert got == payload, f"SM 0 TX payload should echo {payload}, got {got}"
    assert acked, f"expected ACK for SM 0 with C = {len(payload)}, MOSI items {items}"
    assert not any(kind == "nack" for kind, _, _ in items), f"unexpected NACK, MOSI items {items}"
    assert all(sm == 0 for kind, sm, _ in items if kind == "tx"), f"TX record for another SM: {items}"

    dut._log.info("Link status over the UART, link still running")
    hdr_err = await read_csr(dut, received, CSR_LINK_HDR_ERR)
    assert hdr_err == 0, f"LINK_HDR_ERR should be 0, got 0x{hdr_err:04x}"
    sm_status = await read_csr(dut, received, CSR_LINK_SM_STATUS0)
    assert sm_status == 0, f"LINK_SM_STATUS[0]: no NACKs and both FIFOs empty expected, got 0x{sm_status:04x}"
    status = await read_csr(dut, received, CSR_CORE_STATUS)
    assert (status & 0x4) == 0, f"sticky error set, CORE_STATUS=0x{status:04x}"
