"""pem_link TX tests, one per scenario of local_docs/zh/pem_link_tx_testplan.md.

Scenario IDs (S0-1, SA-5, ...) match the plan. The always-on checkers live in
tx_bench.py; a test here only builds its scenario and adds the expectations the
plan lists for it. Every test ends with bench.finish(), which waits for TX to
drain and fails on any checker error.
"""

import random

import cocotb
from cocotb.triggers import FallingEdge, Timer

from tx_bench import (ACK_BASE, COV, MISO_DLY, MODE, N, NACK_BASE, BenchError, rd,
                      TxBench, setup)

MS = "ms"


def tst(timeout_ms=20, skip=False):
    return cocotb.test(timeout_time=timeout_ms, timeout_unit=MS, skip=skip)


def pattern(s, n, salt=0):
    """Payload data with every byte class of rule 0: 0x00, header-like, 0xD_, 0xE_."""
    specials = [0x00, 0x80 | (s << 4) | 7, ACK_BASE | s, NACK_BASE | s, 0xBF, 0x40 | s]
    out = []
    for i in range(n):
        if i % 3 == 0:
            out.append(specials[(i // 3 + salt) % len(specials)])
        else:
            out.append(((s + 1) * 37 + i * 11 + salt * 5) & 0xFF)
    return out


def nz(base, n):
    """Distinct non-zero bytes, so 0x00 padding is unambiguous."""
    return [((base + i) % 255) + 1 for i in range(n)]


async def blocker(b, sm, data=None):
    """Start an 8-byte record of SM sm that holds MOSI for 9 byte times.

    tx_batch = 8 and tx_age = 255 hold the 8 bytes until all are in, so the record
    is selected at the next boundary. Returns h, the MOSI byte of its header.
    """
    b.set_tx(batch=8, age=255)
    await b.wait_mid()
    h = b.byte_idx + 1
    b.push(sm, data if data is not None else nz(0x30 + 8 * sm, 8))
    b.expect_rec.append((sm, h))        # checked by finish()
    return h


def after_kinds(b, start, n):
    return [(i.kind, i.sm) for i in b.busy(after=start)][:n]


# ===================================================================== rule 0


@tst()
async def test_s0_1_interleaved_push(dut):
    b = await setup(dut)
    data = [pattern(s, 8) for s in range(N)]
    for i in range(8):
        for s in range(N):
            b.push(s, [data[s][i]])
            await b.wait_until(lambda s=s: not b.tx_src[s], 64, "push")
    await b.finish()


@tst()
async def test_s0_2_each_sm_continuous_push(dut):
    b = await setup(dut)
    for s in range(N):
        b.push(s, pattern(s, 20, salt=1))
        await b.wait_until(lambda s=s: not b.tx_src[s], 100 * b.bc, "pushes")
    await b.finish()


@tst()
async def test_s0_3_all_sms_push_same_cycle(dut):
    b = await setup(dut)
    for s in range(N):
        b.push(s, pattern(s, 20, salt=2))
    await b.finish()
    for s in range(N):
        for key in ("r0_full_then_resume", "r0_push_during_own_record", "r0_ptr_wrap"):
            assert COV[(key, s)] > 0, f"coverage point {key} not hit for SM {s}"


# ===================================================================== rule 1


@tst(timeout_ms=40)
async def test_r1_every_length_code(dut):
    """Added from coverage: length codes 0-7 for every SM (rule 1 coverage table)."""
    b = await setup(dut)
    for s in range(N):
        for L in range(1, 9):
            b.set_tx(batch=L, age=255)
            start = b.byte_idx
            await b.wait_mid()
            b.push(s, nz(16 * s + L, L))
            r = await b.wait_item(lambda i: i.kind == "rec" and i.sm == s and i.idx > start, 20)
            assert r.code + 1 == L, r
    await b.finish()


# ===================================================================== rule 2 / D


async def priority_case(b, want):
    A = N - 1
    ns, as_, rs = 0, min(1, N - 1), 0
    if "ack" in want:
        b.set_ack(as_, every=1, timeout=0)
        await b.feed_rx(as_, 1)
    h = await blocker(b, A)
    if "nack" in want:
        b.queue(b.gap_rec(ns), at=h + 1)
    if "ack" in want:
        await b.wait_mid(h + 2)
        b.rx_req[as_] += 1
    if "rec" in want:
        await b.wait_mid(h + 3)
        b.push(rs, [0x11, 0x22])
        b.set_tx(age=0)
    await b.wait_byte(h + 9 + 8)
    got = after_kinds(b, h + 9, len(want))
    exp = [(k, {"nack": ns, "ack": as_, "rec": rs}[k]) for k in ("nack", "ack", "rec") if k in want]
    assert got == exp, f"after the blocker: {got}, expected {exp}"
    assert b.busy(after=h + 9)[0].idx == h + 9, "first item did not follow the blocker"
    b.set_tx(age=0)
    await b.finish()


@tst()
async def test_s2_1_nack_beats_ack(dut):
    await priority_case(await setup(dut), {"nack", "ack"})


@tst()
async def test_s2_2_nack_beats_record(dut):
    await priority_case(await setup(dut), {"nack", "rec"})


@tst()
async def test_s2_3_ack_beats_record(dut):
    await priority_case(await setup(dut), {"ack", "rec"})


@tst()
async def test_s2_4_nack_ack_record(dut):
    await priority_case(await setup(dut), {"nack", "ack", "rec"})


@tst()
async def test_s2_5_nack_waits_for_ack_in_flight(dut):
    b = await setup(dut)
    ns, as_ = 0, min(1, N - 1)
    b.set_ack(as_, every=1, timeout=0)
    await b.feed_rx(as_, 1)
    await b.wait_mid()
    m = b.byte_idx + 2
    b.queue(b.gap_rec(ns), at=m)        # SEQ in byte m+1: NACK pending at boundary m+2
    await b.wait_mid(m)
    b.rx_req[as_] += 1                  # ACK pending at boundary m+1
    await b.wait_byte(m + 8)
    ack = b.of("ack", as_, after=m)[0]
    nack = b.of("nack", ns, after=m)[0]
    assert ack.idx == m + 1 and nack.idx == m + 3, f"{ack} {nack}, m={m}"
    await b.finish()


# ===================================================================== rule 3a


@tst()
async def test_s3a_1_ack_value_stable(dut):
    b = await setup(dut)
    b.set_ack(0, every=3, timeout=0)
    await b.feed_rx(0, 3)
    await b.pop(0, 3)
    await b.wait_bytes(4)
    acks = b.of("ack", 0)
    assert [a.value for a in acks] == [3], acks
    await b.finish()


@tst()
async def test_s3a_2_pop_during_ack_header(dut):
    b = await setup(dut)
    b.set_ack(0, every=1, timeout=0)
    await b.feed_rx(0, 2)
    await b.wait_mid()
    j = b.byte_idx
    b.rx_req[0] += 1
    await b.wait_mid(j + 1)
    b.rx_req[0] += 1
    await b.wait_byte(j + 6)
    acks = [(a.idx, a.value) for a in b.of("ack", 0)]
    assert acks == [(j + 1, 1), (j + 3, 2)], f"{acks}, j={j}"
    await b.finish()


@tst()
async def test_s3a_3_pop_at_selection_cycle(dut):
    b = await setup(dut)
    b.set_ack(0, every=1, timeout=0)
    for off in (-2, -1, 0, 1, 2):
        base = b.c[0]
        await b.feed_rx(0, 2)
        await b.wait_mid()
        j = b.byte_idx
        b.rx_req[0] += 1
        sel = b.bound[j] + b.bc                 # sample of boundary j+1 (ACK selection)
        target = sel - 1 + off                  # sample in which the second pop transfers
        await b.wait_until(lambda: b.cyc >= target - 1, 2 * b.bc, "pop cycle")
        b.rx_req[0] += 1
        await b.wait_byte(j + 8)
        vals = [a.value for a in b.of("ack", 0, after=j)]
        assert vals and vals[0] in ((base + 1) & 0xFF, (base + 2) & 0xFF), f"off {off}: {vals}"
        assert vals[-1] == (base + 2) & 0xFF, f"off {off}: pop lost, ACKs {vals}"
    await b.finish()


# ===================================================================== rule 3b


@tst()
async def test_s3b_1_nack_value_after_gap(dut):
    b = await setup(dut)
    await b.feed_rx(0, 4)
    b.queue(b.gap_rec(0))
    nack = await b.wait_item(lambda i: i.kind == "nack" and i.sm == 0, 40)
    assert nack.value == 4, nack
    await b.finish()


@tst(skip=MODE != 0)
async def test_s3b_2_nack_value_after_fifo_full_drop(dut):
    b = await setup(dut)
    await b.feed_rx(0, 8)
    b.queue(b.data_rec(0, [1, 2, 3, 4]))
    b.mcu_seq[0] = 8
    nack = await b.wait_item(lambda i: i.kind == "nack" and i.sm == 0, 40)
    assert nack.value == 8, nack
    await b.pop(0, 8)
    await b.finish()


@tst()
async def test_s3b_3_e_advances_during_nack_header(dut):
    b = await setup(dut)
    s, A = 0, N - 1
    h = await blocker(b, A)
    b.queue(b.gap_rec(s), at=h + 1)                       # NACK pending, held by the blocker
    b.queue(b.data_rec(s, [0x61, 0x62]), at=h + 6)        # payload in MISO bytes h+8, h+9
    await b.wait_byte(h + 14)
    nack = b.of("nack", s, after=h)[0]
    assert nack.idx == h + 9, f"{nack}, h={h}"
    want = {2} if MISO_DLY in (0, 1, 2) else {1, 2}
    assert nack.value in want, f"NACK value {nack.value}, expected one of {want} (E at load)"
    await b.pop(s, 2)
    b.set_tx(age=0)
    await b.finish()


# ===================================================================== rule 4


@tst(skip=N < 2)
async def test_s4_1_ack_lowest_index_first(dut):
    b = await setup(dut)
    sms = list(range(N))
    for s in sms:
        b.set_ack(s, every=1, timeout=0)
        await b.feed_rx(s, 1)
    h = await blocker(b, 0)
    for k, s in enumerate(reversed(sms)):
        await b.wait_mid(h + 1 + k)
        b.rx_req[s] += 1
    await b.wait_byte(h + 9 + 2 * N + 2)
    got = [i.sm for i in b.of("ack", after=h)]
    assert got == sms, f"ACK order {got}, expected {sms}"
    b.set_tx(age=0)
    await b.finish()


@tst(skip=N < 2)
async def test_s4_1_nack_lowest_index_first(dut):
    b = await setup(dut)
    rev = list(range(N))[::-1][:3]
    h = await blocker(b, 0)
    # SEQs at MISO bytes h+1, h+4, h+7: every request is in well before the
    # decision at h+9, whatever MISO_DLY is.
    b.queue(sum((b.gap_rec(s) for s in rev), []), at=h)
    await b.wait_byte(h + 9 + 2 * len(rev) + 2)
    got = [i.sm for i in b.of("nack", after=h)]
    assert got == sorted(rev), f"NACK order {got}, expected {sorted(rev)}"
    b.set_tx(age=0)
    await b.finish()


@tst(skip=N < 3)
async def test_s4_2_nack_newcomer_lower_index(dut):
    b = await setup(dut)
    hi, mid, low = N - 1, N - 2, 0
    h = await blocker(b, low)
    b.queue(b.gap_rec(hi) + b.gap_rec(mid), at=h + 1)
    b.queue(b.gap_rec(low), at=h + 8)                 # SEQ at h+9, while NACK(mid) is out
    await b.wait_byte(h + 18)
    got = [(i.idx, i.sm) for i in b.of("nack", after=h)]
    assert got == [(h + 9, mid), (h + 11, low), (h + 13, hi)], f"{got}, h={h}"
    b.set_tx(age=0)
    await b.finish()


@tst(skip=N < 3)
async def test_s4_2_ack_newcomer_lower_index(dut):
    b = await setup(dut)
    hi, mid, low = N - 1, N - 2, 0
    for s in (hi, mid, low):
        b.set_ack(s, every=1, timeout=0)
        await b.feed_rx(s, 1)
    h = await blocker(b, low)
    await b.wait_mid(h + 1)
    b.rx_req[hi] += 1
    await b.wait_mid(h + 2)
    b.rx_req[mid] += 1
    await b.wait_mid(h + 9)
    b.rx_req[low] += 1
    await b.wait_byte(h + 18)
    got = [(i.idx, i.sm) for i in b.of("ack", after=h)]
    assert got == [(h + 9, mid), (h + 11, low), (h + 13, hi)], f"{got}, h={h}"
    b.set_tx(age=0)
    await b.finish()


def check_fairness(b, recs):
    """Plan rule 4: between two consecutive records of SM s, every other SM that
    was eligible at every decision in between (and s too) sent exactly one."""
    def elig(t, s):
        h = b.lvl_hist[s]
        v = [h[u] > 0 for u in (t - 2, t - 1)]
        return True if all(v) else (False if not any(v) else None)
    decisions = sorted(i.hb for i in b.items if i.hb is not None)
    checked = 0
    for s in range(N):
        rs = [r for r in recs if r.sm == s]
        for r1, r2 in zip(rs, rs[1:]):
            ds = [d for d in decisions if r1.hb < d <= r2.hb]
            if not all(elig(d, s) is True for d in ds):
                continue
            for t in range(N):
                if t == s or not all(elig(d, t) is True for d in ds):
                    continue
                cnt = sum(1 for r in recs if r.sm == t and r1.hb < r.hb < r2.hb)
                assert cnt == 1, (f"fairness: SM {t} sent {cnt} records between "
                                  f"{r1} and {r2} of SM {s}")
                checked += 1
    return checked


@tst()
async def test_s4_3_single_sm_back_to_back(dut):
    b = await setup(dut)
    x = N - 1
    b.push(x, pattern(x, 80))
    await b.finish()
    rs = b.recs(x)
    mid = rs[1:-2]
    assert len(mid) >= 6
    for r1, r2 in zip(mid, mid[1:]):
        assert r2.idx == r1.end, f"gap between {r1} and {r2}"


@tst(skip=N < 3)
async def test_s4_4_two_sms_alternate(dut):
    b = await setup(dut)
    for s in (0, 2):
        b.push(s, pattern(s, 60))
    await b.finish()
    seq = [r.sm for r in b.recs()]
    assert set(seq) <= {0, 2}
    core = seq[1:-3]
    assert all(a != c for a, c in zip(core, core[1:])), f"not alternating: {seq}"


@tst(skip=N < 2)
async def test_s4_5_all_sms_round_robin(dut):
    b = await setup(dut)
    for s in range(N):
        b.push(s, pattern(s, 64))
    await b.finish()
    recs = b.recs()
    core = recs[N:-2 * N]
    seq = [r.sm for r in core]
    assert len(seq) >= 3 * N
    assert all(seq[i] == seq[i + N] for i in range(len(seq) - N)), f"order not periodic: {seq}"
    assert check_fairness(b, core) > 0


@tst(timeout_ms=40, skip=N < 2)
async def test_s4_6_round_robin_changing_set(dut):
    b = await setup(dut)
    rng = random.Random(46)
    on = [False] * N

    def hook(bench):
        for s in range(N):
            if rng.random() < 0.004:
                on[s] = not on[s]
            if on[s] and len(bench.tx_src[s]) < 2:
                bench.tx_src[s].append(rng.randrange(256))
    b.per_cycle_hook = hook
    await b.wait_bytes(600)
    b.per_cycle_hook = None
    await b.finish()
    assert check_fairness(b, b.recs()) > 0


# ===================================================================== rule 5


@tst()
async def test_s5_1_counts_pops_not_writes(dut):
    b = await setup(dut)
    b.set_ack(0, every=3, timeout=0)
    await b.feed_rx(0, 8)
    await b.pop(0, 3)
    await b.wait_bytes(4)
    assert [a.value for a in b.of("ack", 0)] == [3]
    await b.pop(0, 5)
    await b.finish()


@tst()
async def test_s5_2_ready_on_empty_fifo_not_counted(dut):
    b = await setup(dut)
    b.set_ack(0, every=2, timeout=0)
    b.rx_always[0] = True
    await b.tick(100)
    assert b.c[0] == 0
    await b.feed_rx(0, 2)
    await b.wait_bytes(3)
    b.rx_always[0] = False
    assert [a.value for a in b.of("ack", 0)] == [2]
    await b.finish()


@tst()
async def test_s5_3_back_to_back_pops(dut):
    b = await setup(dut)
    b.set_ack(0, every=8, timeout=0)
    await b.feed_rx(0, 8)
    b.rx_always[0] = True
    await b.wait_until(lambda: len(b.rx_popped[0]) == 8, 12, "8 consecutive pops")
    b.rx_always[0] = False
    await b.wait_bytes(3)
    assert [a.value for a in b.of("ack", 0)] == [8]
    await b.finish()


@tst()
async def test_s5_4_all_sms_pop_same_cycle(dut):
    b = await setup(dut)
    for s in range(N):
        b.set_ack(s, every=s + 2, timeout=0)
        await b.feed_rx(s, s + 2)
    for s in range(N):
        b.rx_always[s] = True
    await b.wait_bytes(2 * N + 3)
    for s in range(N):
        b.rx_always[s] = False
        assert [a.value for a in b.of("ack", s)] == [s + 2], b.of("ack", s)
    await b.finish()


@tst(timeout_ms=40)
async def test_s5_5_c_wraps_mod_256(dut):
    b = await setup(dut)
    b.set_ack(0, every=100, timeout=0)
    await b.feed_and_pop(0, 300, chunk=4)
    await b.wait_bytes(3)
    assert [a.value for a in b.of("ack", 0)] == [100, 200, 44]
    await b.finish()


# ===================================================================== rule A


@tst(timeout_ms=40)
async def test_sa_1_count_trigger_thresholds(dut):
    b = await setup(dut)
    evs = [1, 4, 100, 7]
    for s in range(N):
        b.set_ack(s, every=evs[s], timeout=0)
    for s in range(N):
        E = evs[s]
        start = b.byte_idx
        if E > 1:
            await b.feed_and_pop(s, E - 1)
        await b.wait_bytes(4)
        assert not b.of("ack", s, after=start), f"SM {s}: ACK before {E} pops"
        await b.feed_rx(s, 1)
        await b.wait_mid()
        j = b.byte_idx
        b.rx_req[s] += 1
        await b.wait_byte(j + 4)
        acks = b.of("ack", s, after=start)
        assert [(a.idx, a.value) for a in acks] == [(j + 1, E)], f"SM {s}: {acks}, j={j}"
    await b.finish()


@tst()
async def test_sa_2_threshold_overshoot(dut):
    b = await setup(dut)
    b.set_ack(0, every=4, timeout=0)
    await b.feed_rx(0, 6)
    h = await blocker(b, N - 1)
    await b.wait_mid(h + 1)
    b.rx_req[0] += 6
    await b.wait_byte(h + 13)
    acks = b.of("ack", 0)
    assert [(a.idx, a.value) for a in acks] == [(h + 9, 6)], f"{acks}, h={h}"
    b.set_tx(age=0)
    await b.finish()


@tst(timeout_ms=60)
async def test_sa_3_ack_every_zero_disables_then_enable(dut):
    b = await setup(dut)
    b.set_ack(0, every=0, timeout=1)
    await b.feed_and_pop(0, 300)
    await b.wait_bytes(300)
    assert not b.of("ack", 0), "ACK sent with ack_every = 0"
    await b.wait_mid()
    j = b.byte_idx
    b.set_ack(0, every=4)
    await b.wait_byte(j + 4)
    acks = b.of("ack", 0)
    assert [(a.idx, a.value) for a in acks] == [(j + 1, 300 % 256)], f"{acks}, j={j}"
    await b.finish()


@tst(timeout_ms=60)
async def test_sa_4_count_trigger_across_wrap(dut):
    b = await setup(dut)
    b.set_ack(0, every=7, timeout=0)
    for _ in range(38):
        await b.feed_rx(0, 8)
        for _ in range(8):
            await b.wait_mid()
            b.rx_req[0] += 1
            await b.wait_bytes(1)
    vals = [a.value for a in b.of("ack", 0)]
    diffs = [(y - x) & 0xFF for x, y in zip([0] + vals, vals)]
    assert len(vals) == 304 // 7 and all(d == 7 for d in diffs), vals
    assert any(y < x for x, y in zip(vals, vals[1:])), "no wrap seen"
    await b.finish()


async def timeout_case(b, s, T):
    Teff = 256 if T == 0 else T
    b.set_ack(s, every=255, timeout=T)
    await b.feed_rx(s, 2)
    start = b.byte_idx
    await b.pop(s, 1)
    ref = await b.wait_header(lambda i: i.kind == "ack" and i.sm == s and i.idx >= start,
                            Teff + 20, f"reference ACK of SM {s}")
    k = ref.idx
    await b.wait_mid(k + 1)
    b.rx_req[s] += 1
    nxt = await b.wait_item(lambda i: i.kind == "ack" and i.sm == s and i.idx > k,
                            Teff + 20, f"timeout ACK of SM {s}")
    assert nxt.idx == k + Teff + 1, f"T={T}: ACK at {nxt.idx}, expected {k + Teff + 1}"


@tst(timeout_ms=80)
async def test_sa_5_timeout_exact(dut):
    b = await setup(dut)
    Ts = [1, 32, 255, 0]
    for i, T in enumerate(Ts):
        s = i % N
        for t in range(N):                  # every SM a different T while it runs
            b.set_ack(t, every=255, timeout=Ts[(i + t) % 4] if t != s else T)
        await timeout_case(b, s, T)
    await b.finish()


@tst(timeout_ms=40)
async def test_sa_6_no_timeout_ack_without_unacked_bytes(dut):
    b = await setup(dut)
    for s in range(N):
        b.set_ack(s, every=4, timeout=1)
    await b.feed_rx(0, 2)
    await b.wait_bytes(600)
    assert not b.of("ack"), b.of("ack")
    await b.finish()


@tst()
async def test_sa_7_timeout_long_expired(dut):
    b = await setup(dut)
    b.set_ack(0, every=255, timeout=8)
    await b.feed_rx(0, 2)
    await b.wait_byte(50)
    await b.wait_mid()
    j = b.byte_idx
    b.rx_req[0] += 1
    await b.wait_byte(j + 4)
    assert [a.idx for a in b.of("ack", 0)] == [j + 1]
    await b.finish()


@tst()
async def test_sa_8a_first_ack_from_link_start(dut):
    b = TxBench(dut)
    await b.reset()
    b.set_ack(0, every=255, timeout=16)
    await b.start_link()
    b.queue(b.data_rec(0, [1]))
    await b.wait_mid(5)
    b.rx_req[0] += 1
    await b.wait_byte(20)
    assert [a.idx for a in b.of("ack", 0)] == [16], b.of("ack", 0)
    await b.finish()


@tst()
async def test_sa_8b_first_ack_from_sm_rst(dut):
    b = await setup(dut)
    b.set_ack(0, every=255, timeout=16)
    await b.wait_byte(4)
    await b.sm_reset(0)
    m = b.byte_idx                       # sm_rst (and sm_clr a cycle later) fell in byte m
    b.queue(b.data_rec(0, [1]))
    await b.wait_mid(m + 6)
    b.rx_req[0] += 1
    await b.wait_byte(m + 22)
    acks = [a.idx for a in b.of("ack", 0, after=m)]
    assert acks == [m + 1 + 16], f"{acks}, m={m}"
    await b.finish()


@tst()
async def test_sa_9_count_ack_restarts_timer(dut):
    b = await setup(dut)
    b.set_ack(0, every=2, timeout=20)
    await b.feed_rx(0, 3)
    await b.wait_mid()
    j = b.byte_idx
    b.rx_req[0] += 2
    await b.wait_mid(j + 2)
    b.rx_req[0] += 1
    await b.wait_byte(j + 26)
    acks = [(a.idx, a.value) for a in b.of("ack", 0)]
    assert acks == [(j + 1, 2), (j + 1 + 20 + 1, 3)], f"{acks}, j={j}"
    await b.finish()


# ===================================================================== rule B


async def merge_case(b, x_off):
    """First NACK held by a blocker; second request with its SEQ in MISO byte h+x_off."""
    s, A = 0, N - 1
    h = await blocker(b, A)
    b.queue(b.gap_rec(s), at=h + 1)                       # request 1 (SEQ h+2)
    b.queue(b.data_rec(s, [0x71]), at=h + 4)              # accepted: clears nack_sent
    b.queue(b.gap_rec(s), at=h + x_off - 1)               # request 2 (SEQ h+x_off)
    await b.wait_byte(h + x_off + 8)
    nacks = b.of("nack", s, after=h)
    assert all(n.value == b.mcu_seq[s] & 0xFF for n in nacks), nacks
    await b.pop(s, 1)
    b.set_tx(age=0)
    return h, nacks


@tst()
async def test_sb_1_request_before_start_merges(dut):
    b = await setup(dut)
    h, nacks = await merge_case(b, 8)            # SEQ completes in byte h+8 (< start at h+9)
    assert len(nacks) == 1 and nacks[0].idx == h + 9, nacks
    await b.finish()


@tst()
async def test_sb_2_3_request_before_second_byte_load_merges(dut):
    """Request lands at the NACK start (MISO_DLY 3) or in its first byte (MISO_DLY 1, 2)."""
    b = await setup(dut)
    h, nacks = await merge_case(b, 9)
    want = 1 if MISO_DLY in (0, 1, 2) else 2
    assert len(nacks) == want, f"{nacks}: expected {want} NACK(s) at MISO_DLY {MISO_DLY}"
    await b.finish()


@tst()
async def test_sb_4_request_after_second_byte_load_resends(dut):
    b = await setup(dut)
    h, nacks = await merge_case(b, 10)
    assert len(nacks) == 2, nacks
    await b.finish()


@tst(timeout_ms=150)
async def test_sb_5_nack_count_saturates(dut):
    b = await setup(dut)
    b.rx_always[0] = True
    stream = []
    for _ in range(260):
        stream += b.data_rec(0, [0x33]) + b.gap_rec(0)
    b.queue(stream)
    await b.drain_miso(limit_bytes=2000)
    await b.wait_bytes(4)
    b.rx_always[0] = False
    assert len(b.of("nack", 0)) == 260
    assert b._slice(rd(dut.st_nack_cnt), 0, 8) == 255
    await b.finish()


@tst(skip=N < 2)
async def test_sb_6_clr_nack_one_sm(dut):
    """clr_nack[s] clears only SM s; done for every SM in turn."""
    b = await setup(dut)
    b.queue([x for s in range(N) for x in b.gap_rec(s)])
    await b.wait_item(lambda i: i.kind == "nack" and i.sm == N - 1, 20 * N)
    await b.wait_bytes(2)
    for s in range(N):
        await b.pulse_clr_nack(s)
        await b.wait_bytes(1)
        nc = rd(dut.st_nack_cnt)
        got = [b._slice(nc, i, 8) for i in range(N)]
        assert got == [0] * (s + 1) + [1] * (N - s - 1), f"after clr_nack[{s}]: {got}"
    await b.finish()


@tst()
async def test_sb_7_clr_nack_same_cycle_as_nack_start(dut):
    b = await setup(dut)
    b.queue(b.gap_rec(0))
    await b.wait_item(lambda i: i.kind == "nack" and i.sm == 0, 40)
    await b.feed_rx(0, 1)                          # accepted byte re-arms nack_sent
    h = await blocker(b, N - 1)
    b.queue(b.gap_rec(0), at=h + 1)
    await b.wait_byte(h)
    start = b.bound[h] + 9 * b.bc                  # boundary sample of the NACK header
    # NACK start = the edge between samples start-1 and start. A value written after
    # sample start-1 is taken at exactly that edge.
    await b.wait_until(lambda: b.cyc >= start - 1, 12 * b.bc, "cycle before NACK start")
    dut.clr_nack.value = 1
    await b.tick()
    dut.clr_nack.value = 0
    await b.wait_byte(h + 12)
    assert b.of("nack", 0, after=h)[0].idx == h + 9
    assert b._slice(rd(dut.st_nack_cnt), 0, 8) == 1
    await b.pop(0, 1)
    b.set_tx(age=0)
    await b.finish()


@tst()
async def test_sb_8_sm_rst_keeps_nack_count(dut):
    b = await setup(dut)
    b.rx_always[0] = True
    b.queue(b.gap_rec(0) + b.data_rec(0, [1]) + b.gap_rec(0))
    await b.drain_miso()
    await b.wait_bytes(4)
    before = b._slice(rd(dut.st_nack_cnt), 0, 8)
    assert before == 2
    await b.sm_reset(0)
    await b.wait_bytes(2)
    assert b._slice(rd(dut.st_nack_cnt), 0, 8) == before
    b.rx_always[0] = False
    await b.finish()


# ===================================================================== rule C


async def push_mid(b, sm, data):
    await b.wait_mid()
    j = b.byte_idx
    b.push(sm, data)
    return j


async def next_rec(b, sm, after, limit=300):
    return await b.wait_item(lambda i: i.kind == "rec" and i.sm == sm and i.idx > after,
                             limit, f"record of SM {sm} after byte {after}")


@tst()
async def test_sc_1_batch_threshold(dut):
    b = await setup(dut)
    for B in (1, 4, 8):
        b.set_tx(batch=B, age=255)
        start = b.byte_idx
        if B > 1:
            await push_mid(b, 0, nz(B, B - 1))
            await b.wait_bytes(5)
            assert not b.recs(0, after=start), f"batch {B}: sent with {B - 1} bytes"
        j = await push_mid(b, 0, [0x99])
        r = await next_rec(b, 0, start)
        assert (r.idx, r.code + 1) == (j + 1, B), f"batch {B}: {r}, j={j}"
    await b.finish()


@tst()
async def test_sc_2_batch_clamp(dut):
    b = await setup(dut)
    b.set_tx(batch=0, age=255)
    start = b.byte_idx
    j = await push_mid(b, 0, [0x41])
    r = await next_rec(b, 0, start)
    assert (r.idx, r.code + 1) == (j + 1, 1), r
    for B in (9, 15):
        b.set_tx(batch=B, age=255)
        start = b.byte_idx
        await push_mid(b, 0, nz(B, 7))
        await b.wait_bytes(5)
        assert not b.recs(0, after=start), f"batch {B} sent with 7 bytes"
        j = await push_mid(b, 0, [0x42])
        r = await next_rec(b, 0, start)
        assert (r.idx, r.code + 1) == (j + 1, 8), f"batch {B}: {r}"
    await b.finish()


@tst()
async def test_sc_3_age_zero(dut):
    b = await setup(dut)
    b.set_tx(batch=8, age=0)
    start = b.byte_idx
    j = await push_mid(b, 0, [0x51])
    r = await next_rec(b, 0, start)
    assert (r.idx, r.code + 1) == (j + 1, 1), r
    await b.finish()


@tst(timeout_ms=40)
async def test_sc_4_age_exact(dut):
    b = await setup(dut)
    for A in (1, 16, 255):
        b.set_tx(batch=8, age=A)
        start = b.byte_idx
        k = await push_mid(b, 0, [A & 0xFF or 1])
        r = await next_rec(b, 0, start)
        assert (r.idx, r.code + 1) == (k + 1 + A, 1), f"age {A}: {r}, k={k}"
    await b.finish()


@tst()
async def test_sc_5_age_from_oldest_byte(dut):
    b = await setup(dut)
    b.set_tx(batch=8, age=16)
    start = b.byte_idx
    k = await push_mid(b, 0, [0x61])
    await b.wait_mid(k + 3)
    b.push(0, [0x62])
    await b.wait_mid(k + 6)
    b.push(0, [0x63])
    r = await next_rec(b, 0, start)
    assert (r.idx, r.code + 1) == (k + 17, 3), f"{r}, k={k}"
    await b.finish()


@tst(timeout_ms=40, skip=N < 2)
async def test_sc_8_age_expired_while_blocked(dut):
    """A byte whose tx_age (255) expires while another SM's record holds MOSI is
    sent as soon as that record ends, not 256 byte times later. Every SM in turn."""
    b = await setup(dut)
    for s in range(N):
        t = (s + 1) % N
        b.set_tx(batch=8, age=255)
        start = b.byte_idx
        k = await push_mid(b, s, [0x40 + s])     # eligible from byte k + 256 on
        await b.wait_mid(k + 250)
        h = await blocker(b, t)                  # holds MOSI over bytes h .. h + 8
        assert h + 8 > k + 256, f"blocker {h} ends before the age expires"
        r = await next_rec(b, s, start)
        assert (r.idx, r.code + 1) == (h + 9, 1), f"SM {s}: {r}, k={k}, h={h}"
    await b.finish()


@tst()
async def test_sc_6_push_during_record(dut):
    b = await setup(dut)
    b.set_tx(batch=4, age=255)
    start = b.byte_idx
    j = await push_mid(b, 0, nz(0x10, 4))
    r1 = await b.wait_header(lambda i: i.kind == "rec" and i.sm == 0 and i.idx > start, 20)
    assert (r1.idx, r1.code + 1) == (j + 1, 4), r1
    b.set_tx(age=6)
    await b.wait_mid(j + 2)
    p = b.byte_idx
    b.push(0, [0x21, 0x22])
    r2 = await next_rec(b, 0, r1.idx)
    assert r1.code + 1 == 4 and r2.code + 1 == 2, (r1, r2)
    assert r2.idx <= p + 1 + 6, f"{r2}: later than push byte {p} + 1 + tx_age"
    await b.finish()


@tst()
async def test_sc_7_threshold_change_not_latched(dut):
    b = await setup(dut)
    b.set_tx(batch=8, age=255)
    for knob in ("age", "batch"):
        start = b.byte_idx
        await push_mid(b, 0, nz(0x70, 3))
        await b.wait_bytes(3)
        assert not b.recs(0, after=start)
        await b.wait_mid()
        j = b.byte_idx
        b.set_tx(**({"age": 0} if knob == "age" else {"batch": 3}))
        r = await next_rec(b, 0, start)
        assert (r.idx, r.code + 1) == (j + 1, 3), f"{knob}: {r}, j={j}"
        b.set_tx(batch=8, age=255)
    b.set_tx(age=0)
    await b.finish()


# ===================================================================== rule E


@tst(timeout_ms=60)
async def test_se_1_every_sclk_divider(dut):
    b = await setup(dut)
    for sel in (0, 1, 2, 3):
        await b.restart(sclk_sel=sel)
        for s in range(N):
            b.push(s, pattern(s, 12, salt=sel))
        await b.finish(limit_bytes=200)
        assert b.recs(), f"no records at sclk_sel {sel}"


@tst(timeout_ms=40)
async def test_se_2_mode1_clk1_pause_keeps_mosi(dut):
    b = await setup(dut)
    await b.restart(mode=1)
    s = 0
    t = 1 if N > 1 else None
    if t is not None:
        b.set_ack(t, every=1, timeout=0)
        await b.feed_rx(t, 2)
    await b.feed_rx(s, 8)
    b.queue(b.data_rec(s, [1, 2, 3, 4]))                # CLK1 must pause before byte 1
    await b.wait_bytes(4)
    rx0, tx0, i0 = b.miso_idx, b.byte_idx, b.byte_idx
    b.push(N - 1, nz(0x40, 16))
    if t is not None:
        await b.pop(t, 2)
    await b.wait_bytes(20)
    assert b.miso_idx == rx0, "CLK1 ran although RX FIFO was full"
    assert b.byte_idx >= tx0 + 20, "CLK2 stopped"
    assert b.recs(N - 1, after=i0), "no TX record while CLK1 was paused"
    if t is not None:
        assert b.of("ack", t, after=i0), "no ACK while CLK1 was paused"
    await b.pop(s, 12)
    await b.finish()


@tst()
async def test_se_3_first_byte_after_start_is_header(dut):
    b = await setup(dut)
    await b.stop_link()
    await b.tick(40)
    b.push(0, [0x81, 0x82, 0x83])
    await b.tick(40)
    await b.start_link()
    await b.wait_bytes(6)
    first = b.items[b.session_start_item]
    assert first.kind == "rec" and first.idx == 0 and first.data == [0x81, 0x82, 0x83], first
    await b.finish()


# ===================================================================== rule F


@tst()
async def test_sf_1_non_blocking_push_when_full(dut):
    b = await setup(dut)
    b.push(0, [(i * 7 + 1) & 0xFF for i in range(400)], blocking=False)
    await b.finish()
    assert b.tx_dropped[0], "FIFO never became full"


@tst(skip=N < 2)
async def test_sf_2_full_fifo_does_not_affect_others(dut):
    b = await setup(dut)
    b.set_tx(batch=8, age=255)
    await b.wait_mid()
    b.push(0, nz(1, 8))
    await b.wait_until(lambda: b.lvl_hist[0][-1] == 8, 40, "FIFO 0 full")
    ready = rd(dut.tx_ready)
    for t in range(1, N):
        assert (ready >> t) & 1 and b.lvl_hist[t][-1] == 0
    await b.finish()


# ===================================================================== rule G


@tst()
async def test_sg_1_reset_mid_payload_pads(dut):
    b = await setup(dut)
    h = await blocker(b, 0)
    await b.wait_mid(h + 4)
    b.set_rst(0, 1)
    await b.tick(b.bc)
    b.set_rst(0, 0)
    r = await next_rec(b, 0, h - 1)
    assert r.idx == h and r.code == 7
    assert r.data[:4] == nz(0x30, 4) and r.data[4:] == [0] * 4, r.data
    b.set_tx(age=0)
    await b.finish()


@tst()
async def test_sg_2_reset_during_header_pads_all(dut):
    b = await setup(dut)
    h = await blocker(b, 0)
    await b.wait_mid(h)
    b.set_rst(0, 1)
    await b.tick(b.bc)
    b.set_rst(0, 0)
    r = await next_rec(b, 0, h - 1)
    assert r.idx == h and r.data == [0] * 8, r.data
    b.set_tx(age=0)
    await b.finish()


@tst()
async def test_sg_3_reset_after_ack_nack_first_byte(dut):
    b = await setup(dut)
    b.set_ack(0, every=1, timeout=0)
    await b.feed_rx(0, 1)
    await b.wait_mid()
    j = b.byte_idx
    b.rx_req[0] += 1
    await b.wait_mid(j + 1)
    b.set_rst(0, 1)
    await b.tick(b.bc)
    b.set_rst(0, 0)
    b.mcu_seq[0] = 0
    await b.wait_bytes(3)
    ack = b.of("ack", 0, after=j)[0]
    assert ack.idx == j + 1 and ack.value == 0, ack
    await b.wait_mid()
    m = b.byte_idx + 1
    b.queue(b.gap_rec(0), at=m)
    hdr = await b.wait_header(lambda i: i.kind == "nack" and i.sm == 0 and i.idx >= m, 10)
    await b.wait_mid(hdr.idx + 1)
    b.set_rst(0, 1)
    await b.tick(b.bc)
    b.set_rst(0, 0)
    b.mcu_seq[0] = 0
    await b.wait_bytes(3)
    nack = b.of("nack", 0, after=m)[0]
    assert nack.value == 0, nack
    await b.finish()


@tst(skip=N < 2)
async def test_sg_4_reset_clears_pending_items(dut):
    b = await setup(dut)
    s, A = 0, N - 1
    b.set_ack(s, every=1, timeout=0)
    await b.feed_rx(s, 1)
    h = await blocker(b, A)
    b.queue(b.gap_rec(s), at=h + 1)
    await b.wait_mid(h + 1)
    b.rx_req[s] += 1
    b.push(s, nz(0x50, 8))
    await b.wait_mid(h + 6)
    b.set_rst(s, 1)
    await b.tick(b.bc)
    b.set_rst(s, 0)
    b.mcu_seq[s] = 0
    await b.wait_byte(h + 30)
    assert not [i for i in b.busy(after=h + 1) if i.sm == s], b.busy(after=h + 1)
    b.set_tx(age=0)
    await b.finish()


@tst()
async def test_sg_5_pushes_dropped_while_reset(dut):
    b = await setup(dut)
    await b.wait_mid()
    b.set_rst(0, 1)
    await b.tick(4)
    start = b.byte_idx
    b.push(0, nz(0x60, 20))
    await b.wait_until(lambda: not b.tx_src[0], 100, "pushes during reset")
    await b.wait_bytes(5)
    assert max(b.lvl_hist[0][-5 * b.bc:]) == 0
    assert (rd(dut.tx_ready) & 1) == 1
    b.set_rst(0, 0)
    await b.wait_bytes(10)
    assert not b.recs(0, after=start)
    await b.finish()


@tst()
async def test_sg_6_short_reset_then_new_data(dut):
    b = await setup(dut)
    h = await blocker(b, 0)
    await b.wait_mid(h + 3)
    b.set_rst(0, 1)
    await b.tick(b.bc)
    b.set_rst(0, 0)
    await b.tick(2)
    b.push(0, [0x21, 0x22, 0x23, 0x24])
    b.set_tx(age=0)
    r = await next_rec(b, 0, h - 1)
    assert r.idx == h and r.data[3:] == [0] * 5, r.data
    r2 = await next_rec(b, 0, h)
    await b.finish()
    new = [x for i in b.recs(0, after=h + 1) for x in i.data]
    assert new == [0x21, 0x22, 0x23, 0x24], new


@tst()
async def test_sg_7_c_restarts_after_reset(dut):
    b = await setup(dut)
    await b.feed_and_pop(0, 6)
    await b.sm_reset(0)
    await b.tick(4)
    b.set_ack(0, every=5, timeout=0)
    await b.feed_rx(0, 5)
    await b.pop(0, 5)
    await b.wait_bytes(3)
    assert [a.value for a in b.of("ack", 0)] == [5]
    await b.finish()


@tst(skip=N < 2)
async def test_sg_8_reset_other_sm_no_effect(dut):
    b = await setup(dut)
    s, t = 0, 1
    h = await blocker(b, s)
    await b.wait_mid(h + 3)
    b.set_rst(t, 1)
    await b.tick(b.bc)
    b.set_rst(t, 0)
    r = await next_rec(b, s, h - 1)
    assert r.data == nz(0x30, 8)
    b.set_ack(s, every=1, timeout=0)
    await b.feed_rx(s, 1)
    await b.wait_mid()
    j = b.byte_idx
    b.rx_req[s] += 1
    await b.wait_mid(j + 1)
    b.set_rst(t, 1)
    await b.tick(b.bc)
    b.set_rst(t, 0)
    await b.wait_bytes(2)
    assert b.of("ack", s, after=j)[0].value == 1
    b.set_tx(age=0)
    await b.finish()


# ===================================================================== rule H


@tst()
async def test_sh_1_mosi_low_after_reset(dut):
    b = TxBench(dut)
    await b.reset()
    for _ in range(300):
        await b.tick()
        assert rd(dut.mosi) == 0 and rd(dut.sclk_tx) == 0


async def stop_case(b, quick_restart):
    s, t = 0, min(1, N - 1)
    b.set_ack(t, every=1, timeout=0)
    await b.feed_rx(t, 2)
    h = await blocker(b, s)
    b.queue(b.gap_rec(t), at=h + 1)
    await b.wait_mid(h + 3)
    b.rx_req[t] += 1
    await b.wait_mid(h + 4)
    if quick_restart:
        dut = b.dut
        dut.cfg_link_en.value = 0
        await b.tick(3)
        dut.cfg_link_en.value = 1
        await b.wait_until(lambda: b.stop_events, 3 * b.bc, "stop")
        await b.wait_until(lambda: not b.stopped, 3 * b.bc, "automatic restart")
    else:
        await b.stop_link()
        for _ in range(100):
            await b.tick()
            assert int(b.dut.mosi.value) == 0
        assert int(b.dut.st_tx_level.value) == 0 and int(b.dut.st_rx_level.value) == 0
        await b.start_link()
    first = b.session_start_item
    await b.wait_bytes(30)
    old = [i for i in b.items[first:] if i.kind != "idle"]
    assert not old, f"items after restart: {old}"
    b.set_ack(t, every=2)
    await b.feed_rx(t, 2)
    await b.pop(t, 2)
    await b.wait_bytes(3)
    acks = [i for i in b.items[first:] if i.kind == "ack"]
    assert [(a.sm, a.value) for a in acks] == [(t, 2)], acks
    b.set_tx(age=0)
    await b.finish()


@tst()
async def test_sh_2_stop_mid_record(dut):
    await stop_case(await setup(dut), quick_restart=False)


@tst()
async def test_sh_3_link_en_back_before_stop_completes(dut):
    await stop_case(await setup(dut), quick_restart=True)


async def global_reset(b):
    """Pull rst_n low mid-traffic (the CSR block resets link_en with it), check the
    reset values on every output, release, and return a fresh bench on a new link."""
    dut = b.dut
    b.retire()
    dut.rst_n.value = 0
    dut.cfg_link_en.value = 0
    dut.tx_valid.value = 0
    dut.rx_ready.value = 0
    dut.miso.value = 0
    await Timer(1, "ns")                           # asynchronous: no clock edge needed
    for cyc in range(4):
        got = {k: rd(getattr(dut, k)) for k in
               ("sclk_tx", "sclk_rx", "mosi", "tx_ready", "rx_valid",
                "st_tx_level", "st_rx_level", "st_nack_cnt", "st_hdr_err")}
        want = dict.fromkeys(got, 0)
        want["tx_ready"] = (1 << N) - 1
        assert got == want, f"cycle {cyc} of reset: {got}"
        await FallingEdge(dut.clk)
    nb = TxBench(dut, start_clock=False)
    await nb.reset()
    await nb.start_link()
    return nb


async def traffic_after_reset(b):
    """Records, ACK values, NACK values and counts all start again from 0."""
    for s in range(N):
        b.set_ack(s, every=1, timeout=0)
        b.push(s, nz(0x20 + 8 * s, 3))
    for s in range(N):
        await b.feed_and_pop(s, 2)
    b.queue(b.gap_rec(0))
    await b.wait_item(lambda i: i.kind == "nack" and i.sm == 0, 40)
    for s in range(N):
        assert [a.value for a in b.of("ack", s)][-1:] == [2], f"SM {s}: {b.of('ack', s)}"
    assert b.of("nack", 0)[-1].value == 2


@tst(timeout_ms=40)
async def test_sh_4_global_reset_mid_traffic(dut):
    """rst_n mid-record, then rst_n while the link is stopping (ctrl in STOP)."""
    b = await setup(dut)
    b.set_ack(0, every=1, timeout=0)
    await b.feed_and_pop(0, 3)
    b.queue(b.gap_rec(0))
    await b.wait_item(lambda i: i.kind == "nack" and i.sm == 0, 40)
    h = await blocker(b, N - 1)
    b.push(0, nz(0x90, 4))
    await b.wait_mid(h + 3)                        # record payload on MOSI
    b.expect_rec.clear()
    b = await global_reset(b)
    await traffic_after_reset(b)

    h = await blocker(b, N - 1)
    await b.wait_mid(h + 3)
    b.dut.cfg_link_en.value = 0                    # stop requested, waits for the byte end
    await b.tick(3)
    assert not b.stopped, "link already stopped: reset would not hit the STOP state"
    b.expect_rec.clear()
    b = await global_reset(b)
    await traffic_after_reset(b)
    await b.finish()


# ===================================================================== E2E


class McuModel:
    """MCU firmware model: credit from ACKs, resend from E[s] on NACK (section 8)."""

    def __init__(self, b, rng, n, credit, cheat=0.0, mode=0):
        self.b, self.rng, self.credit, self.cheat = b, rng, credit, cheat
        self.data = [[rng.randrange(256) for _ in range(n)] for _ in range(N)]
        self.next = [0] * N
        self.acked = [0] * N
        self.seen = 0
        self.rr = 0
        self.nacks = 0
        self.cheats = 0
        self.recover = [-1] * N   # E of the last NACK; no overrun until ACKs pass it

    @staticmethod
    def unwrap(base, v):
        return base + ((v - base) & 0xFF)

    def done(self):
        return all(self.acked[s] >= len(self.data[s]) for s in range(N))

    async def run(self):
        b = self.b
        while not self.done():
            await b.tick()
            for it in b.items[self.seen:]:
                if it.kind == "ack":
                    self.acked[it.sm] = max(self.acked[it.sm], self.unwrap(self.acked[it.sm], it.value))
                elif it.kind == "nack":
                    self.nacks += 1
                    e = self.unwrap(self.acked[it.sm], it.value)
                    self.next[it.sm] = e
                    self.recover[it.sm] = e
            self.seen = len(b.items)
            if b.miso_pending() == 0:
                for k in range(N):
                    s = (self.rr + k) % N
                    left = len(self.data[s]) - self.next[s]
                    room = self.credit - (self.next[s] - self.acked[s])
                    # Overrun only once the last NACK has been recovered from: an overrun
                    # while nack_sent is still set is dropped with no NACK (section 4.7),
                    # and the data would be lost for good.
                    if (self.cheat and self.cheats < 12 and self.acked[s] > self.recover[s]
                            and self.rng.random() < self.cheat):
                        room = 8
                        self.cheats += 1
                    n = min(8, left, room)
                    if n > 0:
                        seq = self.next[s]
                        b.queue(b.rec(s, seq, self.data[s][seq:seq + n]))
                        self.next[s] += n
                        self.rr = s + 1
                        break


async def e2e(dut, seed, credit, cheat=0.0, n=48, pop_rate=(0.02, 0.3)):
    b = await setup(dut)
    rng = random.Random(seed)
    b.set_tx(batch=rng.randint(1, 8), age=rng.randint(0, 20))
    for s in range(N):
        b.set_ack(s, every=rng.randint(1, 6), timeout=rng.randint(1, 40))
    tx_left = [n] * N
    # Rates are per clk, tuned for /4 (32 clk per byte); scale them so the
    # traffic per byte time stays the same at slower dividers.
    k = 32 / b.bc
    p_pop = [rng.uniform(*pop_rate) * k for _ in range(N)]
    p_push = 0.05 * k

    def hook(bench):
        for s in range(N):
            bench.rx_always[s] = rng.random() < p_pop[s]
            if tx_left[s] and not bench.tx_src[s] and rng.random() < p_push:
                bench.tx_src[s].append(rng.randrange(256))
                tx_left[s] -= 1
    b.per_cycle_hook = hook
    mcu = McuModel(b, rng, n, credit, cheat)
    task = cocotb.start_soon(mcu.run())
    try:
        await b.wait_until(lambda: mcu.done() and not any(tx_left), 4000 * b.bc, "E2E traffic")
    except BenchError:
        cocotb.log.error(f"E2E stuck: next={mcu.next} acked={mcu.acked} "
                         f"popped={[len(p) for p in b.rx_popped]} tx_left={tx_left} "
                         f"nacks={mcu.nacks} cheats={mcu.cheats} rx_level={rd(b.dut.st_rx_level):#x} "
                         f"last items={b.items[-6:]} miso_tail={b.miso_log[-40:]}")
        raise
    task.cancel()
    b.per_cycle_hook = None
    for s in range(N):
        b.rx_always[s] = False
    await b.finish()
    for s in range(N):
        assert b.rx_popped[s] == mcu.data[s], f"SM {s}: RX data differs"
    return b, mcu


@tst(timeout_ms=200, skip=MODE != 0)
async def test_e2e_1_mode0_random(dut):
    b, mcu = await e2e(dut, 1, credit=8)
    assert mcu.nacks == 0, f"{mcu.nacks} NACKs although the MCU kept to its credit"


@tst(timeout_ms=200, skip=MODE != 1)
async def test_e2e_2_mode1_random(dut):
    b, mcu = await e2e(dut, 2, credit=24)
    assert mcu.nacks == 0, f"{mcu.nacks} NACKs in mode 1"


@tst(timeout_ms=200, skip=MODE != 0)
async def test_e2e_3_mode0_overflow_recovers(dut):
    b, mcu = await e2e(dut, 3, credit=8, cheat=0.5, pop_rate=(0.003, 0.01))
    assert mcu.nacks > 0, "no overflow happened; the scenario did not test recovery"


# ===================================================================== coverage


@tst()
async def test_zz_coverage_summary(dut):
    """Rule 0 and rule 1 coverage points, over every test of this run."""
    need = ["item_idle"] + [(f"item_{k}", s) for k in ("rec", "ack", "nack") for s in range(N)]
    need += [("len_code", c) for c in range(8)]
    need += [(k, s) for k in ("r0_full_then_resume", "r0_push_during_own_record", "r0_ptr_wrap")
             for s in range(N)]
    missing = [k for k in need if COV[k] == 0]
    cocotb.log.info("coverage: " + ", ".join(f"{k}={COV[k]}" for k in need))
    assert not missing, f"coverage points not hit: {missing}"
