"""cocotb block-level tests for clock_divider (PEm core, L4).

DUT ports: clk, rst (sync, top priority), i_enable (run/pause), divisor[15:0]
(UQ12.4) and clk_en (combinational).

Timing convention: inputs are driven on the falling edge and clk_en is read
1 ns later, after the combinational path settles. That is the value the next
rising edge sees.

Two kinds of checks:
  * cycle-exact comparison against DividerModel (the algorithm in Python)
  * properties that do not use the model: pulse spacing, average rate,
    clamp equivalence, and "paused ticks do not move the phase"
"""
import random

import cocotb
from cocotb.clock import Clock
from cocotb.triggers import FallingEdge, Timer

ONE = 0x10  # 1.0 in UQ12.4


class DividerModel:
    """Python twin of the RTL: phase resets to 0, pulse when (phase + 1.0) >= divisor."""

    def __init__(self):
        self.phase = 0

    def step(self, rst, i_enable, divisor):
        """Advance one clock; return the clk_en value seen during that clock."""
        div = max(divisor, ONE)
        total = self.phase + ONE
        bell = int((not rst) and i_enable and total >= div)
        if rst:
            self.phase = 0
        elif i_enable:
            self.phase = (total - div) if bell else total
        return bell


async def start(dut):
    cocotb.start_soon(Clock(dut.clk, 10, unit="ns").start())
    dut.rst.value = 0
    dut.i_enable.value = 1
    dut.divisor.value = ONE


async def tick(dut, rst=0, i_enable=1, divisor=ONE):
    """Run one clock cycle with these inputs; return the clk_en it produced."""
    await FallingEdge(dut.clk)
    dut.rst.value = rst
    dut.i_enable.value = i_enable
    dut.divisor.value = divisor
    await Timer(1, unit="ns")
    return dut.clk_en.value


async def reset(dut, cycles=2):
    for _ in range(cycles):
        await tick(dut, rst=1)


async def run_vs_model(dut, model, divisors, rsts=None, ens=None):
    """Drive one divisor per tick, compare clk_en with the model every tick."""
    stream = []
    for i, d in enumerate(divisors):
        rst = rsts[i] if rsts else 0
        en = ens[i] if ens else 1
        got = await tick(dut, rst=rst, i_enable=en, divisor=d)
        assert got.is_resolvable, f"clk_en is X/Z at tick {i}"
        want = model.step(rst, en, d)
        assert int(got) == want, (
            f"tick {i}: divisor=0x{d:04X} rst={rst} i_enable={en} "
            f"hardware={int(got)} model={want}"
        )
        stream.append(int(got))
    return stream


def gaps(stream):
    """Distances (in ticks) between consecutive pulses."""
    idx = [i for i, v in enumerate(stream) if v]
    return [b - a for a, b in zip(idx, idx[1:])]


@cocotb.test()
async def test_reset_state(dut):
    """clk_en is a clean 0 (not X/Z) while reset is held."""
    await start(dut)
    await reset(dut)
    got = await tick(dut, rst=1)
    assert got.is_resolvable and int(got) == 0


@cocotb.test()
async def test_div_1_0(dut):
    """Divisor 1.0: a pulse on every tick, starting with the first."""
    await start(dut)
    await reset(dut)
    s = await run_vs_model(dut, DividerModel(), [ONE] * 32)
    assert all(s), s


@cocotb.test()
async def test_div_integer(dut):
    """Whole-number divisors: first pulse on tick N-1, then exactly N ticks apart."""
    await start(dut)
    for n in (2, 3, 4, 7, 16, 100):
        await reset(dut)
        s = await run_vs_model(dut, DividerModel(), [n * 16] * (n * 12))
        g = gaps(s)
        assert s.index(1) == n - 1, f"n={n}: first pulse at tick {s.index(1)}"
        assert len(g) >= 8 and all(x == n for x in g), f"n={n}: gaps {g}"


@cocotb.test()
async def test_div_fractional(dut):
    """Fractional divisors: pulse gaps are floor/ceil of the divisor, rate is 1/div."""
    await start(dut)
    for raw in (0x18, 0x28, 0x11, 0x1F, 0x35, 0x123, 0x7F9):
        await reset(dut)
        n = 2000
        s = await run_vs_model(dut, DividerModel(), [raw] * n)
        d = raw / 16
        lo, hi = int(d), int(d) + (0 if d == int(d) else 1)
        g = gaps(s)
        assert all(lo <= x <= hi for x in g), f"raw=0x{raw:X}: gaps {sorted(set(g))}"
        assert abs(sum(s) - n / d) <= 2, (
            f"raw=0x{raw:X}: {sum(s)} pulses in {n} ticks, expected about {n / d:.1f}"
        )


@cocotb.test()
async def test_div_1_5_pattern(dut):
    """Divisor 1.5: the stream is exactly 0,1,1,0,1,1 (two pulses per three ticks)."""
    await start(dut)
    await reset(dut)
    s = await run_vs_model(dut, DividerModel(), [0x18] * 60)
    assert s[:6] == [0, 1, 1, 0, 1, 1], s[:6]
    assert sorted(set(gaps(s))) == [1, 2]


@cocotb.test()
async def test_clamp_below_one(dut):
    """Divisors below 1.0 (including 0) behave exactly like 1.0."""
    await start(dut)
    await reset(dut)
    ref = await run_vs_model(dut, DividerModel(), [ONE] * 24)
    for raw in (0x0000, 0x0001, 0x0008, 0x000F):
        await reset(dut)
        s = await run_vs_model(dut, DividerModel(), [raw] * 24)
        assert s == ref, f"divisor 0x{raw:04X} differs from 1.0: {s} vs {ref}"


@cocotb.test()
async def test_max_divisor(dut):
    """Divisor 0xFFFF: no overflow; first pulse when 16*(tick+1) reaches 0xFFFF (tick 4095)."""
    await start(dut)
    await reset(dut)
    s = await run_vs_model(dut, DividerModel(), [0xFFFF] * 4300)
    assert sum(s) == 1, sum(s)
    assert s.index(1) == 4095, s.index(1)


@cocotb.test()
async def test_enable_low_holds_phase(dut):
    """i_enable low: clk_en stays low and the phase freezes.

    Dropping the paused ticks from a run with random pauses must give exactly
    the pulse stream of a run that never paused.
    """
    await start(dut)
    for div in (0x10, 0x18, 0x28, 0x7F9):
        n = 300
        await reset(dut)
        base = await run_vs_model(dut, DividerModel(), [div] * n)

        rng = random.Random(div)  # same pauses on every run
        ens = []
        while sum(ens) < n:  # random run/pause bursts until n enabled ticks
            ens += [1] * rng.randrange(1, 9) + [0] * rng.randrange(0, 12)
        await reset(dut)
        s = await run_vs_model(dut, DividerModel(), [div] * len(ens), ens=ens)
        assert all(v == 0 for v, e in zip(s, ens) if not e), "clk_en high while paused"
        kept = [v for v, e in zip(s, ens) if e]
        assert kept[:n] == base, f"div=0x{div:X}: phase moved while paused"


@cocotb.test()
async def test_enable_low_after_reset(dut):
    """Held paused from reset: no pulses, then a normal start from an empty phase."""
    await start(dut)
    await reset(dut)
    s = await run_vs_model(dut, DividerModel(), [0x20] * 50, ens=[0] * 50)
    assert not any(s)
    s2 = await run_vs_model(dut, DividerModel(), [0x20] * 10)
    assert s2.index(1) == 1, s2  # divisor 2.0: first pulse on tick 1


@cocotb.test()
async def test_sync_reset_restarts_phase(dut):
    """rst mid-run empties the phase; the stream restarts as after power-up."""
    await start(dut)
    await reset(dut)
    first = await run_vs_model(dut, DividerModel(), [0x28] * 40)
    await reset(dut)
    second = await run_vs_model(dut, DividerModel(), [0x28] * 40)
    assert first == second, "stream after reset differs from stream after power-up"


@cocotb.test()
async def test_reset_priority(dut):
    """rst wins over i_enable (high or low): the phase is emptied either way."""
    await start(dut)
    await reset(dut)
    ref = await run_vs_model(dut, DividerModel(), [0x28] * 20)
    for en in (1, 0):
        m = DividerModel()
        await run_vs_model(dut, m, [0x28] * 7)  # phase is now non-zero
        s = await run_vs_model(dut, m, [0x28] * 3, rsts=[1] * 3, ens=[en] * 3)
        assert not any(s), "clk_en high during reset"
        s = await run_vs_model(dut, m, [0x28] * 20)
        assert s == ref, f"i_enable={en}: stream after reset is not a fresh start"


@cocotb.test()
async def test_midrun_divisor_change(dut):
    """Defined behavior if the divisor changes mid-run (the core avoids doing this)."""
    await start(dut)
    await reset(dut)
    m = DividerModel()
    seq = [0x1000] * 50 + [0x0020] * 200 + [0x0010] * 40 + [0x0640] * 300
    s = await run_vs_model(dut, m, seq)
    assert any(s)
    assert m.phase < (1 << 16)  # never needs more than the 16-bit phase register


@cocotb.test()
async def test_random_everything(dut):
    """Random divisors (including below 1.0), resets and pauses against the model."""
    await start(dut)
    await reset(dut)
    m = DividerModel()
    rng = random.Random(0xC0FFEE)
    for _ in range(60):
        d = rng.choice([rng.randrange(0, 0x40), rng.randrange(0x10, 0x400), rng.randrange(0, 0x10000)])
        n = rng.randrange(20, 300)
        rsts = [1 if rng.random() < 0.02 else 0 for _ in range(n)]
        ens = [0 if rng.random() < 0.2 else 1 for _ in range(n)]
        await run_vs_model(dut, m, [d] * n, rsts=rsts, ens=ens)