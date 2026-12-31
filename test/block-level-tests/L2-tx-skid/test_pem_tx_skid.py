"""Block-level tests for pem_tx_skid (core -> link buffer, one per core in pem_system).

cocotb drives in_* like a core (push only while in_ready is high, as pem_core does)
and out_ready like the link TX FIFO (not full), and checks that every byte comes
out once, in order, with nothing dropped.

Inputs change after the falling edge. Outputs are sampled in the same half clock,
so each loop step below is one clock.
"""

import random

import cocotb
from cocotb.clock import Clock
from cocotb.triggers import ClockCycles, FallingEdge, ReadOnly


async def start(dut):
    cocotb.start_soon(Clock(dut.clk, 20, unit="ns").start())
    dut.rst.value = 1
    dut.clr.value = 0
    dut.in_data.value = 0
    dut.in_valid.value = 0
    dut.out_ready.value = 0
    await ClockCycles(dut.clk, 3)
    await FallingEdge(dut.clk)
    dut.rst.value = 0


async def step(dut, in_valid, in_data, out_ready, clr=0):
    """Drive one clock. Returns (pushed, popped byte or None, in_ready, out_valid)."""
    await FallingEdge(dut.clk)
    return await step_inline(dut, in_valid, in_data, out_ready, clr)


async def step_inline(dut, in_valid, in_data, out_ready, clr=0):
    """step() without the leading FallingEdge (the caller is already there)."""
    dut.in_valid.value = int(bool(in_valid))
    dut.in_data.value = in_data
    dut.out_ready.value = out_ready
    dut.clr.value = clr
    await ReadOnly()
    in_ready = int(dut.in_ready.value)
    out_valid = int(dut.out_valid.value)
    pushed = bool(in_valid and in_ready)
    popped = int(dut.out_data.value) if (out_ready and out_valid) else None
    return pushed, popped, in_ready, out_valid


@cocotb.test()
async def test_reset_state(dut):
    """After reset the buffer is empty and ready."""
    await start(dut)
    _, _, in_ready, out_valid = await step(dut, 0, 0, 0)
    assert in_ready == 1, "in_ready should be 1 after reset"
    assert out_valid == 0, "out_valid should be 0 after reset"


@cocotb.test()
async def test_full_rate(dut):
    """Push every clock with the link always ready: one byte per clock, one clock late."""
    await start(dut)
    sent, got = [], []
    for i in range(40):
        pushed, popped, in_ready, _ = await step(dut, 1, i, 1)
        assert in_ready == 1, f"in_ready dropped at clock {i} with the link always ready"
        if pushed:
            sent.append(i)
        if popped is not None:
            got.append(popped)
    for _ in range(3):
        _, popped, _, _ = await step(dut, 0, 0, 1)
        if popped is not None:
            got.append(popped)
    assert got == sent, f"bytes out {got} != bytes in {sent}"


@cocotb.test()
async def test_fill_and_drain(dut):
    """Link not ready: two bytes fit, then in_ready is low and a held push is not taken."""
    await start(dut)
    accepted = []
    for i, b in enumerate((0x11, 0x22, 0x33, 0x44)):
        pushed, popped, in_ready, _ = await step(dut, 1, b, 0)
        assert popped is None
        assert in_ready == (1 if i < 2 else 0), f"in_ready {in_ready} after {i} bytes"
        if pushed:
            accepted.append(b)
    assert accepted == [0x11, 0x22]
    # out_data shows the oldest byte and holds it while the link is full
    _, _, _, out_valid = await step(dut, 0, 0, 0)
    assert out_valid == 1 and int(dut.out_data.value) == 0x11
    got = []
    for _ in range(4):
        _, popped, _, _ = await step(dut, 0, 0, 1)
        if popped is not None:
            got.append(popped)
    assert got == [0x11, 0x22]
    _, _, in_ready, out_valid = await step(dut, 0, 0, 0)
    assert in_ready == 1 and out_valid == 0


@cocotb.test()
async def test_random_backpressure(dut):
    """Random pushes and random link stalls: every byte comes out once, in order."""
    await start(dut)
    rng = random.Random(1234)
    sent, got = [], []
    stalls = full_seen = both = 0
    for n in range(20000):
        want = rng.random() < 0.7
        ready = rng.random() < (0.2 if (n // 500) % 2 else 0.9)  # bursts of heavy stall
        await FallingEdge(dut.clk)
        in_ready_now = int(dut.in_ready.value)
        data = rng.randrange(256)
        # Like pem_core: assert valid only while ready is high
        pushed, popped, in_ready, out_valid = await step_inline(dut, want and in_ready_now, data, ready)
        if not in_ready:
            full_seen += 1
        if not ready and out_valid:
            stalls += 1
        if pushed:
            sent.append(data)
        if popped is not None:
            got.append(popped)
        if pushed and popped is not None:
            both += 1
    for _ in range(4):
        _, popped, _, _ = await step(dut, 0, 0, 1)
        if popped is not None:
            got.append(popped)
    assert got == sent, f"mismatch: {len(sent)} in, {len(got)} out"
    assert full_seen > 100 and stalls > 100 and both > 100, (full_seen, stalls, both)
    dut._log.info(f"{len(sent)} bytes; full {full_seen} clocks; stalled {stalls}; push+pop {both}")


@cocotb.test()
async def test_clr_timing(dut):
    """clr in clock T empties the buffer at the end of T+1 (same clock as the link FIFO,
    which sees sm_rst one clock late). Pushes in T and T+1 are gone; a push in T+2 stays."""
    await start(dut)
    await step(dut, 1, 0xA1, 0)
    await step(dut, 1, 0xA2, 0)            # full now
    _, _, in_ready, out_valid = await step(dut, 0, 0, 0, clr=1)    # clock T
    assert in_ready == 0 and out_valid == 1, "clr must not act in the clock it is seen"
    _, _, in_ready, out_valid = await step(dut, 0, 0, 0)           # clock T+1
    assert in_ready == 0 and out_valid == 1, "buffer empties at the end of T+1, not before"
    _, _, in_ready, out_valid = await step(dut, 1, 0xB1, 0)        # clock T+2
    assert in_ready == 1 and out_valid == 0, "buffer should be empty in T+2"
    got = []
    for _ in range(3):
        _, popped, _, _ = await step(dut, 0, 0, 1)
        if popped is not None:
            got.append(popped)
    assert got == [0xB1], f"after clr expected only the T+2 byte, got {got}"

    # A push in T+1 (one byte in, link stalled) is dropped too.
    await step(dut, 0, 0, 0, clr=1)        # T
    await step(dut, 1, 0xC1, 0)            # T+1: taken, then cleared at the end of T+1
    _, _, _, out_valid = await step(dut, 0, 0, 1)
    assert out_valid == 0, "byte pushed in T+1 should have been cleared"
