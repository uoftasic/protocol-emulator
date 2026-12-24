"""Block-level tests for pem_link_csr (Link CSR bank, 0x60-0x6F).

cocotb drives the engine-side CSR port and the pem_link status inputs directly
and checks the readback, the reject pulse, and the cfg_* / sm_rst / clr_*
outputs against the layout in L2_PEM_ENGINE.md, "Link CSR layout".

Addresses here are the local index (csr_addr = address - 0x60).
"""

import os

import cocotb
from cocotb.clock import Clock
from cocotb.triggers import ClockCycles, FallingEdge, ReadOnly, RisingEdge, Timer

N = int(os.environ.get("N", 4))
SOFT_RST_CYCLES = int(os.environ.get("SOFT_RST_CYCLES", 1024))

A_CTRL = 0x0
A_TX_CFG = 0x1
A_HDR_ERR = 0x2
A_SM_RST = 0x3
A_SM_CFG = 0x4     # + s
A_SM_STATUS = 0x8  # + s
A_DIAG = 0xC
A_RESERVED = (0xD, 0xE, 0xF)

ALL_SM = (1 << N) - 1

RESET_CTRL = 0x0020
RESET_TX_CFG = 0x0104
RESET_SM_CFG = 0x2004


def field(bus, s, width):
    return (int(bus.value) >> (width * s)) & ((1 << width) - 1)


async def start(dut):
    cocotb.start_soon(Clock(dut.clk, 20, unit="ns").start())
    dut.rst_n.value = 0
    dut.csr_addr.value = 0
    dut.csr_din.value = 0
    dut.csr_wren.value = 0
    dut.soft_reset.value = 0
    dut.tx_fallback_event.value = 0
    dut.rx_drop_event.value = 0
    dut.st_hdr_err.value = 0
    dut.st_nack_cnt.value = 0
    dut.st_rx_level.value = 0
    dut.st_tx_level.value = 0
    await ClockCycles(dut.clk, 3)
    await FallingEdge(dut.clk)
    dut.rst_n.value = 1
    await FallingEdge(dut.clk)


async def read(dut, addr):
    """Combinational readback. Call between edges (after a FallingEdge)."""
    dut.csr_addr.value = addr
    await Timer(1, unit="ns")
    return int(dut.csr_dout.value)


async def write(dut, addr, data, expect_error=False):
    """One-cycle write. Returns the registered pulses seen right after the write edge,
    and checks they are gone one clock later. Starts and ends just after a FallingEdge."""
    dut.csr_addr.value = addr
    dut.csr_din.value = data
    dut.csr_wren.value = 1
    await RisingEdge(dut.clk)
    await ReadOnly()
    pulses = {
        "error": int(dut.csr_error.value),
        "clr_hdr_err": int(dut.clr_hdr_err.value),
        "clr_nack": int(dut.clr_nack.value),
    }
    await FallingEdge(dut.clk)
    dut.csr_wren.value = 0
    await RisingEdge(dut.clk)
    await ReadOnly()
    assert int(dut.csr_error.value) == 0, "csr_error must be a one-cycle pulse"
    assert int(dut.clr_hdr_err.value) == 0, "clr_hdr_err must be a one-cycle pulse"
    assert int(dut.clr_nack.value) == 0, "clr_nack must be a one-cycle pulse"
    await FallingEdge(dut.clk)
    assert pulses["error"] == int(expect_error), (
        f"write 0x{addr:x} = 0x{data:04x}: csr_error={pulses['error']}, expected {int(expect_error)}"
    )
    return pulses


async def snapshot(dut):
    """Readback of every address."""
    return {a: await read(dut, a) for a in range(16)}


@cocotb.test()
async def test_reset_values(dut):
    await start(dut)

    regs = await snapshot(dut)
    assert regs[A_CTRL] == RESET_CTRL, f"LINK_CTRL reset 0x{regs[A_CTRL]:04x}"
    assert regs[A_TX_CFG] == RESET_TX_CFG, f"LINK_TX_CFG reset 0x{regs[A_TX_CFG]:04x}"
    assert regs[A_HDR_ERR] == 0
    assert regs[A_SM_RST] == 0
    for s in range(4):
        exp = RESET_SM_CFG if s < N else 0
        assert regs[A_SM_CFG + s] == exp, f"LINK_SM_CFG[{s}] reset 0x{regs[A_SM_CFG + s]:04x}"
        assert regs[A_SM_STATUS + s] == 0
    assert regs[A_DIAG] == 0
    for a in A_RESERVED:
        assert regs[a] == 0

    assert int(dut.cfg_link_en.value) == 0
    assert int(dut.cfg_mode.value) == 0
    assert int(dut.cfg_sclk_sel.value) == 0
    assert int(dut.cfg_miso_dly.value) == 2
    assert int(dut.cfg_tx_batch.value) == 4
    assert int(dut.cfg_tx_age.value) == 16
    for s in range(N):
        assert field(dut.cfg_ack_every, s, 8) == 4
        assert field(dut.cfg_ack_timeout, s, 8) == 32
    assert int(dut.sm_rst.value) == 0
    assert int(dut.csr_error.value) == 0
    assert int(dut.clr_hdr_err.value) == 0
    assert int(dut.clr_nack.value) == 0


@cocotb.test()
async def test_rw_registers(dut):
    await start(dut)

    # LINK_CTRL: only [5:0] are stored
    await write(dut, A_CTRL, 0xFFFF)
    assert await read(dut, A_CTRL) == 0x003F
    assert int(dut.cfg_link_en.value) == 1
    assert int(dut.cfg_mode.value) == 1
    assert int(dut.cfg_sclk_sel.value) == 3
    assert int(dut.cfg_miso_dly.value) == 3

    await write(dut, A_CTRL, 0x0019)   # link_en, sclk_sel = 2, miso_dly = 1
    assert await read(dut, A_CTRL) == 0x0019
    assert int(dut.cfg_link_en.value) == 1
    assert int(dut.cfg_mode.value) == 0
    assert int(dut.cfg_sclk_sel.value) == 2
    assert int(dut.cfg_miso_dly.value) == 1

    # LINK_TX_CFG: [3:0] tx_batch, [11:4] tx_age
    await write(dut, A_TX_CFG, 0xFA57)
    assert await read(dut, A_TX_CFG) == 0x0A57
    assert int(dut.cfg_tx_batch.value) == 0x7
    assert int(dut.cfg_tx_age.value) == 0xA5

    # LINK_SM_RST: [N-1:0]
    await write(dut, A_SM_RST, 0xFFFF)
    assert await read(dut, A_SM_RST) == ALL_SM
    assert int(dut.sm_rst.value) == ALL_SM
    await write(dut, A_SM_RST, 0x0001)
    assert await read(dut, A_SM_RST) == 0x0001
    assert int(dut.sm_rst.value) == 0x0001
    await write(dut, A_SM_RST, 0x0000)
    assert int(dut.sm_rst.value) == 0

    # LINK_SM_CFG[s]: [7:0] ack_every, [15:8] ack_timeout; each block is independent
    for s in range(N):
        await write(dut, A_SM_CFG + s, ((0x40 + s) << 8) | (0x10 + s))
    for s in range(N):
        val = await read(dut, A_SM_CFG + s)
        assert val == ((0x40 + s) << 8) | (0x10 + s), f"LINK_SM_CFG[{s}] = 0x{val:04x}"
        assert field(dut.cfg_ack_every, s, 8) == 0x10 + s
        assert field(dut.cfg_ack_timeout, s, 8) == 0x40 + s

    # None of these writes touched the other registers
    assert await read(dut, A_CTRL) == 0x0019
    assert await read(dut, A_TX_CFG) == 0x0A57


@cocotb.test()
async def test_status_readback(dut):
    await start(dut)

    dut.st_hdr_err.value = 0xA5
    nack = sum((0x30 + s) << (8 * s) for s in range(N))
    rx = sum(((s + 1) & 0xF) << (4 * s) for s in range(N))
    tx = sum(((8 - s) & 0xF) << (4 * s) for s in range(N))
    dut.st_nack_cnt.value = nack
    dut.st_rx_level.value = rx
    dut.st_tx_level.value = tx

    assert await read(dut, A_HDR_ERR) == 0x00A5
    for s in range(4):
        val = await read(dut, A_SM_STATUS + s)
        exp = (((8 - s) << 12) | ((s + 1) << 8) | (0x30 + s)) if s < N else 0
        assert val == exp, f"LINK_SM_STATUS[{s}] = 0x{val:04x}, expected 0x{exp:04x}"


@cocotb.test()
async def test_clear_strobes(dut):
    await start(dut)

    # LINK_HDR_ERR: write bit 0 = 1 pulses clr_hdr_err; other bits do nothing
    p = await write(dut, A_HDR_ERR, 0x0001)
    assert p["clr_hdr_err"] == 1 and p["clr_nack"] == 0
    p = await write(dut, A_HDR_ERR, 0xFFFE)
    assert p["clr_hdr_err"] == 0

    # LINK_SM_STATUS[s]: write bit 0 = 1 pulses clr_nack[s] only
    for s in range(N):
        p = await write(dut, A_SM_STATUS + s, 0x0001)
        assert p["clr_nack"] == 1 << s, f"clr_nack = {p['clr_nack']:#x} for SM {s}"
        assert p["clr_hdr_err"] == 0
        p = await write(dut, A_SM_STATUS + s, 0xFFFE)
        assert p["clr_nack"] == 0

    # Strobe writes leave the RW registers alone
    regs = await snapshot(dut)
    assert regs[A_CTRL] == RESET_CTRL
    assert regs[A_TX_CFG] == RESET_TX_CFG
    assert regs[A_SM_RST] == 0
    for s in range(N):
        assert regs[A_SM_CFG + s] == RESET_SM_CFG


@cocotb.test()
async def test_rejects(dut):
    await start(dut)

    before = await snapshot(dut)

    # Reserved 0x6D-0x6F: rejected, no effect
    for a in A_RESERVED:
        p = await write(dut, a, 0xFFFF, expect_error=True)
        assert p["clr_hdr_err"] == 0 and p["clr_nack"] == 0

    # SM blocks s >= N: rejected, no effect, read 0
    for s in range(N, 4):
        await write(dut, A_SM_CFG + s, 0xFFFF, expect_error=True)
        p = await write(dut, A_SM_STATUS + s, 0xFFFF, expect_error=True)
        assert p["clr_nack"] == 0
        assert await read(dut, A_SM_CFG + s) == 0
        assert await read(dut, A_SM_STATUS + s) == 0

    assert await snapshot(dut) == before

    # Writable addresses never reject (expect_error=False is checked inside write())
    await write(dut, A_CTRL, RESET_CTRL)
    await write(dut, A_TX_CFG, RESET_TX_CFG)
    await write(dut, A_HDR_ERR, 0)
    await write(dut, A_SM_RST, 0)
    await write(dut, A_DIAG, 0)
    for s in range(N):
        await write(dut, A_SM_CFG + s, RESET_SM_CFG)
        await write(dut, A_SM_STATUS + s, 0)

    # A read of a reserved address does not reject
    dut.csr_addr.value = 0xF
    await ClockCycles(dut.clk, 2)
    await ReadOnly()
    assert int(dut.csr_error.value) == 0


async def pulse_soft_reset(dut):
    """Drive soft_reset for exactly one rising edge, starting after a FallingEdge. Returns at
    the next FallingEdge; the stretch is then already running."""
    dut.soft_reset.value = 1
    await RisingEdge(dut.clk)
    await FallingEdge(dut.clk)
    dut.soft_reset.value = 0


async def count_stretch(dut, mask):
    """Count rising edges, from the next one on, after which sm_rst has all of mask set."""
    count = 0
    while True:
        await RisingEdge(dut.clk)
        await ReadOnly()
        if (int(dut.sm_rst.value) & mask) != mask:
            return count
        count += 1
        assert count <= SOFT_RST_CYCLES + 4, "stretch does not end"


@cocotb.test()
async def test_soft_reset_stretch(dut):
    await start(dut)

    await write(dut, A_CTRL, 0x0011)

    # One-clock soft_reset holds every SM in reset for exactly SOFT_RST_CYCLES clocks
    dut.soft_reset.value = 1
    await RisingEdge(dut.clk)
    await ReadOnly()
    assert int(dut.sm_rst.value) == ALL_SM, "sm_rst must rise in the clock after soft_reset"
    await FallingEdge(dut.clk)
    dut.soft_reset.value = 0
    n = 1 + await count_stretch(dut, ALL_SM)
    assert n == SOFT_RST_CYCLES, f"stretch lasted {n} clocks, expected {SOFT_RST_CYCLES}"
    assert int(dut.sm_rst.value) == 0

    # Soft reset changed no register
    await FallingEdge(dut.clk)
    assert await read(dut, A_CTRL) == 0x0011
    assert await read(dut, A_SM_RST) == 0

    # LINK_SM_RST bits are ORed in and stay after the stretch ends
    if N > 1:
        await write(dut, A_SM_RST, 0x2)
        await pulse_soft_reset(dut)
        n = 1 + await count_stretch(dut, ALL_SM)
        assert n == SOFT_RST_CYCLES
        assert int(dut.sm_rst.value) == 0x2
        await FallingEdge(dut.clk)
        await write(dut, A_SM_RST, 0)
        assert int(dut.sm_rst.value) == 0

    # A new strobe during the stretch restarts it
    await pulse_soft_reset(dut)
    await ClockCycles(dut.clk, SOFT_RST_CYCLES // 2)
    await FallingEdge(dut.clk)
    await pulse_soft_reset(dut)
    n = 1 + await count_stretch(dut, ALL_SM)
    assert n == SOFT_RST_CYCLES, f"restarted stretch lasted {n} clocks"

    # rst_n clears the stretch
    await FallingEdge(dut.clk)
    await pulse_soft_reset(dut)
    await ClockCycles(dut.clk, 5)
    dut.rst_n.value = 0
    await Timer(1, unit="ns")
    assert int(dut.sm_rst.value) == 0, "rst_n must clear the stretch"
    await FallingEdge(dut.clk)
    dut.rst_n.value = 1
    await ClockCycles(dut.clk, 3)
    await ReadOnly()
    assert int(dut.sm_rst.value) == 0


async def pulse_events(dut, fb, drop):
    dut.tx_fallback_event.value = fb
    dut.rx_drop_event.value = drop
    await RisingEdge(dut.clk)
    await FallingEdge(dut.clk)
    dut.tx_fallback_event.value = 0
    dut.rx_drop_event.value = 0


def diag(fb, drop):
    return fb | (drop << 4)


@cocotb.test()
async def test_diag_sticky(dut):
    await start(dut)

    # Each event pulse sets its sticky bit, and it stays set
    for s in range(N):
        await pulse_events(dut, 1 << s, 0)
        await pulse_events(dut, 0, 1 << s)
        assert await read(dut, A_DIAG) == diag((2 << s) - 1, (2 << s) - 1)
    await ClockCycles(dut.clk, 5)
    await FallingEdge(dut.clk)
    assert await read(dut, A_DIAG) == diag(ALL_SM, ALL_SM)

    # Write 1 clears only the bits written; writing 1 to unused bits is harmless
    await write(dut, A_DIAG, 0x0001 | 0xFF00)
    assert await read(dut, A_DIAG) == diag(ALL_SM & ~1, ALL_SM)
    await write(dut, A_DIAG, 0x0010)
    assert await read(dut, A_DIAG) == diag(ALL_SM & ~1, ALL_SM & ~1)

    # An event in the same cycle as its clear wins (both high for exactly one edge)
    dut.csr_addr.value = A_DIAG
    dut.csr_din.value = 0x00FF
    dut.csr_wren.value = 1
    dut.tx_fallback_event.value = 1 << (N - 1)
    await RisingEdge(dut.clk)
    await FallingEdge(dut.clk)
    dut.csr_wren.value = 0
    dut.tx_fallback_event.value = 0
    assert await read(dut, A_DIAG) == diag(1 << (N - 1), 0)

    await write(dut, A_DIAG, 0x00FF)
    assert await read(dut, A_DIAG) == 0
