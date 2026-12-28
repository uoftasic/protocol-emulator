# SPDX-FileCopyrightText: © 2024 Tiny Tapeout
# SPDX-License-Identifier: Apache-2.0

"""Top-level tests for tt_um_uoftasic_protocol_emulator.

test_project checks reset and idle pin levels. The UART RX (ui_in[0]) is held
idle-high and the pins are checked after reset.

test_temp_programmer_csr drives the TEMPORARY UART-to-CSR bridge
(L2-temp-programmer/temp_uart_programmer.sv) at 115200 baud on ui_in[0] and
decodes the UART TX on uo_out[0]. It reads CAPABILITIES and writes and reads
back core 0 WRAP.

test_link_echo_data_path is a system test of the link data path: it loads a
PULL / MOV ISR,OSR / PUSH / JMP echo program into core 0 over the UART, models
the MCU on the SPI pins (MISO driven on SCLK_RX falling edges, MOSI sampled on
SCLK_TX rising edges), sends one MISO record for SM 0, and expects the same
payload back as an SM 0 TX record on MOSI, plus the ACK for the pulled bytes.

test_link_csr uses the same bridge on the Link CSRs (0x60-0x6F, pem_link_csr):
it checks their reset values, enables the link and sees SCLK toggle on the SPI
pins, stops it again, and checks that a reserved-address write sets the sticky
error. All tests use only top-level ports, so they run against the gate-level
netlist too (GATES=yes).
"""

from collections import deque

import cocotb
from cocotb.clock import Clock
from cocotb.triggers import ClockCycles, RisingEdge

# 50 MHz system clock, 115200 baud UART (8N1, LSB first)
CLK_PERIOD_NS = 20
CLKS_PER_BIT = 434
REPLY_TIMEOUT_CLKS = 200_000  # a 2-byte reply takes about 8.7k clocks

# Temporary programmer byte protocol
CMD_CSR_WRITE = 0x01
CMD_CSR_READ = 0x02
CMD_IMEM_WRITE = 0x03
UNKNOWN_CMD = 0x7F  # not a command; must be ignored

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
CSR_LINK_SM_CFG0 = 0x64
CSR_LINK_SM_STATUS0 = 0x68
CSR_LINK_RESERVED = 0x6E   # 0x6D is ETH_CFG (frame builder)
LINK_CTRL_RESET = 0x0020
LINK_TX_CFG_RESET = 0x0104
LINK_SM_CFG_RESET = 0x2004
SPI_MASK = 0x0E            # uo_out[3:1]: SCLK_RX, SCLK_TX, MOSI
CSR_LINK_HDR_ERR = 0x62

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


def drive_uart_rx(dut, level):
    """Drive UART RX (ui_in[0]). The other ui_in bits keep their value (0 if never driven),
    so SPI_MISO (ui_in[1]) is not disturbed while the link runs."""
    current = dut.ui_in.value
    other = current.to_unsigned() & 0xFE if current.is_resolvable else 0
    dut.ui_in.value = other | (0x01 if level else 0x00)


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


async def write_csr(dut, addr, value):
    for byte in (CMD_CSR_WRITE, addr, (value >> 8) & 0xFF, value & 0xFF):
        await send_uart_byte(dut, byte)


async def read_csr(dut, received, addr):
    received.clear()
    await send_uart_byte(dut, CMD_CSR_READ)
    await send_uart_byte(dut, addr)
    await wait_for_bytes(dut, received, 2)
    assert len(received) == 2, f"expected 2 reply bytes, got {received}"
    assert all(isinstance(b, int) for b in received), f"bad reply bytes {received}"
    return (received[0] << 8) | received[1]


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
    # SPI_SCLK_RX, SPI_SCLK_TX, SPI_MOSI (uo_out[3:1]) stay low: the link is off after reset
    assert ((uo >> 1) & 0x7) == 0, f"SPI outputs should be 0, uo_out=0x{uo:02x}"
    # PHY6-PHY9 (uo_out[7:4]) are 0 after reset
    assert (uo >> 4) == 0, f"PHY6-9 outputs should be 0, uo_out=0x{uo:02x}"
    # Bidirectional PHY10-PHY17 are inputs after reset
    assert uio_out == 0, f"uio_out should be 0, got 0x{uio_out:02x}"
    assert uio_oe == 0, f"uio_oe should be 0, got 0x{uio_oe:02x}"


@cocotb.test()
async def test_temp_programmer_csr(dut):
    dut._log.info("Start")

    clock = Clock(dut.clk, CLK_PERIOD_NS, unit="ns")
    cocotb.start_soon(clock.start())

    # UART RX (ui_in[0]) idles high; every other input is 0
    dut.ena.value = 1
    drive_uart_rx(dut, 1)
    dut.uio_in.value = 0

    dut._log.info("Reset")
    dut.rst_n.value = 0
    await ClockCycles(dut.clk, 10)
    dut.rst_n.value = 1
    await ClockCycles(dut.clk, 10)

    received = []
    cocotb.start_soon(uart_tx_monitor(dut, received))

    # Unknown command bytes are ignored: the next read must still be correct
    await send_uart_byte(dut, UNKNOWN_CMD)

    dut._log.info("Read CAPABILITIES")
    cap = await read_csr(dut, received, CSR_CAPABILITIES)
    assert cap == EXPECTED_CAPABILITIES, (
        f"CAPABILITIES should be 0x{EXPECTED_CAPABILITIES:04x}, got 0x{cap:04x}"
    )

    dut._log.info("Write and read back core 0 WRAP")
    # Bits [15:11] are reserved and must not be stored
    await write_csr(dut, CSR_CORE0_WRAP, 0xF456)
    wrap = await read_csr(dut, received, CSR_CORE0_WRAP)
    assert wrap == (0xF456 & WRAP_MASK), f"WRAP readback should be 0x{0xF456 & WRAP_MASK:04x}, got 0x{wrap:04x}"

    # The write must not have set the sticky access error; the core is halted
    status = await read_csr(dut, received, CSR_CORE_STATUS)
    assert (status & 0x4) == 0, f"CORE_STATUS sticky error set, got 0x{status:04x}"
    assert (status & 0x1) == 1, f"all cores should be halted, CORE_STATUS=0x{status:04x}"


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
    dut._log.info("Start")

    clock = Clock(dut.clk, CLK_PERIOD_NS, unit="ns")
    cocotb.start_soon(clock.start())

    # UART RX (ui_in[0]) idles high; SPI_MISO and every other input is 0
    dut.ena.value = 1
    drive_uart_rx(dut, 1)
    dut.uio_in.value = 0

    dut._log.info("Reset")
    dut.rst_n.value = 0
    await ClockCycles(dut.clk, 10)
    dut.rst_n.value = 1
    await ClockCycles(dut.clk, 10)

    received = []
    cocotb.start_soon(uart_tx_monitor(dut, received))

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
    await write_csr(dut, CSR_LINK_CTRL, LINK_CTRL_RESET | 0x1)
    ctrl = await read_csr(dut, received, CSR_LINK_CTRL)
    assert ctrl == LINK_CTRL_RESET | 0x1, f"LINK_CTRL readback 0x{ctrl:04x}"

    # /4 divider: one SCLK period is 4 clk, so 200 clk give about 50 rising edges.
    # In mode 0 SCLK_TX is an exact copy of SCLK_RX.
    rx, tx = await count_sclk_edges(dut, 200)
    assert 45 <= rx <= 55, f"SCLK_RX should run at clk/4, saw {rx} rising edges in 200 clk"
    assert tx == rx, f"SCLK_TX should follow SCLK_RX in mode 0 ({tx} vs {rx} edges)"

    dut._log.info("Disable the link")
    await write_csr(dut, CSR_LINK_CTRL, LINK_CTRL_RESET)
    await ClockCycles(dut.clk, 100)  # the byte in flight finishes, then both SCLKs stop
    rx, tx = await count_sclk_edges(dut, 200)
    assert rx == 0 and tx == 0, f"SCLKs must stop after link_en = 0 ({rx}, {tx} edges)"
    assert (int(dut.uo_out.value) & SPI_MASK) == 0, f"SPI outputs should be 0, uo_out=0x{int(dut.uo_out.value):02x}"

    dut._log.info("Reserved Link CSR write sets the sticky error")
    status = await read_csr(dut, received, CSR_CORE_STATUS)
    assert (status & 0x4) == 0, f"sticky error set before the bad write, CORE_STATUS=0x{status:04x}"
    await write_csr(dut, CSR_LINK_RESERVED, 0xFFFF)
    status = await read_csr(dut, received, CSR_CORE_STATUS)
    assert (status & 0x4) != 0, f"write to 0x6E should set the sticky error, CORE_STATUS=0x{status:04x}"
    reserved = await read_csr(dut, received, CSR_LINK_RESERVED)
    assert reserved == 0, f"0x6D should read 0, got 0x{reserved:04x}"


async def load_imem(dut, words):
    for addr, word in enumerate(words):
        for byte in (CMD_IMEM_WRITE, addr, (word >> 8) & 0xFF, word & 0xFF):
            await send_uart_byte(dut, byte)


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
        current = self.dut.ui_in.value
        other = current.to_unsigned() & ~SPI_MISO_BIT & 0xFF if current.is_resolvable else 0
        self.dut.ui_in.value = other | (SPI_MISO_BIT if bit else 0)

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
    dut._log.info("Start")

    clock = Clock(dut.clk, CLK_PERIOD_NS, unit="ns")
    cocotb.start_soon(clock.start())

    dut.ena.value = 1
    dut.ui_in.value = 0x01     # UART RX idle high, SPI_MISO low
    dut.uio_in.value = 0

    dut.rst_n.value = 0
    await ClockCycles(dut.clk, 10)
    dut.rst_n.value = 1
    await ClockCycles(dut.clk, 10)

    received = []
    cocotb.start_soon(uart_tx_monitor(dut, received))
    mcu = SpiMcu(dut)

    dut._log.info("Load the echo program and start core 0")
    await load_imem(dut, ECHO_PROGRAM)
    await write_csr(dut, CSR_CORE0_SM_CTRL, CONT_RUN)

    dut._log.info("Enable the link: mode 0, clk/8, miso_dly 2")
    mcu.prime()
    await write_csr(dut, CSR_LINK_CTRL, LINK_CTRL_RESET | LINK_SCLK_DIV8 | 0x1)

    # One SM 0 record, SEQ 0 (the first stream position after link start), 4 payload bytes
    payload = [0x5A, 0xC3, 0x81, 0x7E]
    mcu.queue([0x80 | (0 << 4) | (len(payload) - 1), 0x00] + payload)

    # tx_batch = 4 (reset value): the core echoes each byte as it is pulled, and the
    # 4 bytes leave as TX records. ack_every = 4: C[0] reaches 4, so an ACK follows.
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
