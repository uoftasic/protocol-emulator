"""Black-box bench for the TX direction of pem_link (SM -> TX FIFO -> MOSI).

Test plan: local_docs/zh/pem_link_tx_testplan.md. Spec: docs/pem-link_documentation.md.

One coroutine runs the whole bench, once per clk cycle:

* just after the rising edge it drives the SM side (tx_valid/tx_data, rx_ready);
* at the falling edge, when every signal is stable, it samples all ports, drives
  MISO on CLK1 falling edges, reassembles MOSI bytes on CLK2 rising edges, splits
  them into items and runs the always-on checkers of the plan:
  TX scoreboard, MOSI format, MOSI timing, FIFO state, ACK value, NACK value and
  NACK count.

Only ports are read. Internal state the checkers need is rebuilt from ports:
C[s] counts rx_valid && rx_ready transfers, and E[s] = C[s] + st_rx_level[s]
(bytes written to RX FIFO[s] = bytes pulled + bytes still in it).

Time base. MOSI bytes are numbered from 0 at link start. Byte k starts at the
CLK2 falling edge that follows the 8th rising edge of byte k-1 ("boundary").
Samples are numbered by self.cyc. Checks near a boundary allow a few cycles of
slack, as the plan decides (S3a-3, S3b); tests put their events mid-byte.
"""

import os
from collections import Counter, deque

import cocotb
from cocotb.clock import Clock
from cocotb.triggers import Event, FallingEdge, RisingEdge

N = int(os.environ.get("N", "4"))
MODE = int(os.environ.get("MODE", "0"))
SCLK_SEL = int(os.environ.get("SCLK_SEL", "0"))
MISO_DLY = int(os.environ.get("MISO_DLY", "2"))
CLK_HZ = int(os.environ.get("CLK_HZ", "50000000"))
CLK_PERIOD_PS = 2 * round(5e11 / CLK_HZ)

FIFO_DEPTH = 8
NACK_BASE = 0xE0
ACK_BASE = 0xD0
IDLE = 0x00

#: Coverage points, accumulated over every test of one simulation run.
COV = Counter()


def divider(sclk_sel):
    return 4 << sclk_sel


def header(sm, length):
    """TX/RX record header 10ss llll for a payload of 1..8, 12, 16, 24 or 32 bytes."""
    long_codes = {12: 8, 16: 9, 24: 10, 32: 11}
    assert 1 <= length <= 8 or length in long_codes, f"no length code for {length} bytes"
    code = length - 1 if length <= 8 else long_codes[length]
    return 0x80 | (sm << 4) | code


class BenchError(AssertionError):
    pass


def rd(sig):
    """Read a signal as int, X/Z as 0 (RX FIFO memory is not reset)."""
    v = sig.value
    if v.is_resolvable:
        return int(v)
    return int(str(v).translate(str.maketrans("xXzZuUwW-", "000000000")), 2)


class Item:
    """One MOSI item: idle, ack, nack or rec."""

    def __init__(self, idx, kind, sm=None, code=None, hb=None):
        self.idx = idx            # MOSI byte index of the first byte
        self.kind = kind
        self.sm = sm
        self.code = code          # record length code
        self.data = []            # second byte (ack/nack) or payload (rec)
        self.hb = hb              # boundary sample of the first byte
        self.bounds = [hb]        # boundary sample of every byte

    @property
    def nbytes(self):
        if self.kind == "idle":
            return 1
        if self.kind == "rec":
            return 2 + self.code
        return 2

    @property
    def end(self):
        """Index of the first MOSI byte after this item."""
        return self.idx + self.nbytes

    @property
    def value(self):
        return self.data[0] if self.data else None

    def __repr__(self):
        if self.kind == "idle":
            return f"idle@{self.idx}"
        if self.kind == "rec":
            return f"rec{self.sm}[{self.code + 1}]@{self.idx}"
        return f"{self.kind}{self.sm}({self.value})@{self.idx}"


class TxBench:
    def __init__(self, dut, mode=MODE, sclk_sel=SCLK_SEL, miso_dly=MISO_DLY, start_clock=True):
        self.dut = dut
        self.mode = mode
        self.sclk_sel = sclk_sel
        self.miso_dly = miso_dly
        self.errors = []
        self.armed = False
        self.cyc = 0
        self._ev = Event()

        # CSR shadows (packed per-SM buses)
        self.ack_every = [0] * N
        self.ack_timeout = [0] * N
        self.sm_rst_v = 0

        # SM side drive state
        self.tx_src = [deque() for _ in range(N)]   # bytes the SM wants to push
        self.tx_block = [True] * N                  # wait for tx_ready (blocking PUSH)
        self.tx_dropped = [[] for _ in range(N)]    # non-blocking bytes offered while full
        self.rx_req = [0] * N                       # pops still wanted
        self.rx_always = [False] * N                # rx_ready held high
        self.rx_popped = [[] for _ in range(N)]
        self.per_cycle_hook = None                  # optional callable(bench), random tests
        self._drv_valid = 0
        self._drv_ready = 0

        # models
        self.txq = [deque() for _ in range(N)]      # TX scoreboard: accepted, not yet sent
        self.c = [0] * N                            # C[s] register value (unbounded)
        self.c_hist = [[0] for _ in range(N)]       # C[s] mod 256 per sample
        self.e_hist = [[0] for _ in range(N)]       # E[s] per sample
        self.lvl = [0] * N                          # st_tx_level model
        self.lvl_hist = [[0] for _ in range(N)]     # st_tx_level per sample (DUT)
        self.pushes_since_clr = [0] * N
        self.was_full = [False] * N
        self.pending_push = [0] * N
        self.nack_model = [0] * N
        self.clr_nack_last = [-(10 ** 9)] * N
        self.rst_hist = [0]                         # sm_rst sampled per sample
        self.rst_iv = [[] for _ in range(N)]        # [start, end] samples with sm_rst high
        self.last_clear = [-(10 ** 9)] * N          # sample where a clear became visible

        # MOSI monitor
        self.prev_tx = 0
        self.prev_rx = 0
        self.prev_mosi = 0
        self.bits = 0
        self.val = 0
        self.low_run = 0
        self.running = False
        self.stopped = True
        self.session = 0
        self.rises = 0
        self.byte_idx = 0
        self.bound = []
        self.wait_boundary = False
        self.items = []
        self.headers = []          # items, appended as soon as their first byte is parsed
        self.expect_rec = []       # (sm, idx) records that finish() must find
        self.mosi_bytes = []
        self.pstate = None
        self.stop_events = []
        self.session_start_item = 0
        self._predriven = False

        # MISO driver
        self.miso_q = deque()
        self.miso_sched = {}
        self.miso_bits = deque()
        self.miso_idx = 0
        self.miso_log = []
        self.mcu_seq = [0] * N

        self.half = divider(sclk_sel) // 2
        self.bc = 8 * divider(sclk_sel)
        if start_clock:
            Clock(dut.clk, CLK_PERIOD_PS, unit="ps").start(start_high=False)
        self._loop_task = cocotb.start_soon(self._loop())

    def retire(self):
        """Stop this bench's per-clk loop and checkers (a new bench takes over)."""
        self.assert_ok()
        self.armed = False
        self._loop_task.cancel()

    # ------------------------------------------------------------------ util

    def err(self, msg):
        self.errors.append(f"[cyc {self.cyc} byte {self.byte_idx}] {msg}")

    def check(self, cond, msg):
        if not cond:
            self.err(msg)

    def assert_ok(self):
        if self.errors:
            head = "\n".join(self.errors[:12])
            raise BenchError(f"{len(self.errors)} checker errors:\n{head}")

    @staticmethod
    def _slice(v, s, w):
        return (v >> (w * s)) & ((1 << w) - 1)

    def _rst_in(self, s, a, b):
        for lo, hi in self.rst_iv[s]:
            if lo <= b and hi >= a:
                return True
        return False

    # ------------------------------------------------------------ main loop

    async def _loop(self):
        dut = self.dut
        while True:
            await RisingEdge(dut.clk)
            self._drive()
            await FallingEdge(dut.clk)
            self.cyc += 1
            if self.armed:
                if len(self.rst_hist) < self.cyc:       # histories are indexed by sample
                    pad = self.cyc - len(self.rst_hist)
                    self.rst_hist += [0] * pad
                    for h in self.c_hist + self.e_hist + self.lvl_hist:
                        h += [0] * pad
                self._sample()
            ev, self._ev = self._ev, Event()
            ev.set()

    def _drive(self):
        if self.per_cycle_hook is not None:
            self.per_cycle_hook(self)
        v = d = 0
        for s in range(N):
            if self.tx_src[s]:
                v |= 1 << s
                d |= self.tx_src[s][0] << (8 * s)
        r = 0
        for s in range(N):
            if self.rx_always[s] or self.rx_req[s] > 0:
                r |= 1 << s
        self.dut.tx_valid.value = v
        self.dut.tx_data.value = d
        self.dut.rx_ready.value = r
        self._drv_valid = v
        self._drv_ready = r

    def _sample(self):
        dut = self.dut
        t = self.cyc
        sclk_tx = rd(dut.sclk_tx)
        sclk_rx = rd(dut.sclk_rx)
        mosi = rd(dut.mosi)
        tx_ready = rd(dut.tx_ready)
        rx_valid = rd(dut.rx_valid)
        rx_data = rd(dut.rx_data)
        txl = rd(dut.st_tx_level)
        rxl = rd(dut.st_rx_level)
        rst = rd(dut.sm_rst)
        clrn = rd(dut.clr_nack)
        self.rst_hist.append(rst)
        # Inputs written by a test (sm_rst, clr_nack, cfg_*) change just after a sample
        # and are taken by the DUT at the very next rising edge, so the value read at
        # sample t was already registered at the edge before t: sm_rst_q (= sm_clr) is
        # high in cycle t, and the FIFO clear it causes is visible from sample t+1.
        sm_clr = rst
        clr_prev = self.rst_hist[t - 1] if t >= 1 else 0

        for s in range(N):
            if (rst >> s) & 1:
                iv = self.rst_iv[s]
                if iv and iv[-1][1] == t - 1:
                    iv[-1][1] = t
                else:
                    iv.append([t, t])
            if (clrn >> s) & 1:
                self.nack_model[s] = 0
                self.clr_nack_last[s] = t

        # ---- TX FIFO level model: posedge between t-1 and t
        levels = [self._slice(txl, s, 4) for s in range(N)]
        for s in range(N):
            if (clr_prev >> s) & 1:
                self.lvl[s] = 0
                self.last_clear[s] = t
                self.pushes_since_clr[s] = 0
            else:
                self.lvl[s] += self.pending_push[s]
            self.pending_push[s] = 0
            self.lvl_hist[s].append(levels[s])
            # FIFO state checker, part 1: tx_ready == level < 8 (sections 2.4, 2.6)
            if ((tx_ready >> s) & 1) != (1 if levels[s] < FIFO_DEPTH else 0):
                self.err(f"tx_ready[{s}]={(tx_ready >> s) & 1} but st_tx_level={levels[s]}")
            if levels[s] == FIFO_DEPTH:
                self.was_full[s] = True

        # ---- SM pushes (transfer = tx_valid && tx_ready, section 2.4)
        for s in range(N):
            if not (self._drv_valid >> s) & 1:
                continue
            b = self.tx_src[s][0]
            if (tx_ready >> s) & 1:
                self.tx_src[s].popleft()
                if (sm_clr >> s) & 1:
                    COV[("push_dropped_in_reset", s)] += 1   # section 7: dropped
                    continue
                self.txq[s].append(b)
                self.pending_push[s] = 1
                self.pushes_since_clr[s] += 1
                if self.pushes_since_clr[s] > FIFO_DEPTH:
                    COV[("r0_ptr_wrap", s)] += 1
                if self.was_full[s] and levels[s] < FIFO_DEPTH:
                    COV[("r0_full_then_resume", s)] += 1
                    self.was_full[s] = False
                if self.pstate and self.pstate[1].sm == s and self.pstate[1].kind == "rec":
                    COV[("r0_push_during_own_record", s)] += 1
            elif not self.tx_block[s]:
                self.tx_src[s].popleft()
                self.tx_dropped[s].append(b)

        # ---- SM pops: C[s] and E[s] = C[s] + st_rx_level[s]
        for s in range(N):
            self.c_hist[s].append(self.c[s] & 0xFF)
            self.e_hist[s].append((self.c[s] + self._slice(rxl, s, 4)) & 0xFF)
            popped = 0
            if (self._drv_ready >> s) & 1 and (rx_valid >> s) & 1:
                popped = 1
                self.rx_popped[s].append(self._slice(rx_data, s, 8))
                if self.rx_req[s] > 0:
                    self.rx_req[s] -= 1
            if (sm_clr >> s) & 1:
                self.c[s] = 0
            else:
                self.c[s] += popped

        # ---- MISO: one bit per CLK1 falling edge
        if self.running and self.prev_rx == 1 and sclk_rx == 0:
            self._miso_next_bit()

        # ---- MOSI
        rise = sclk_tx == 1 and self.prev_tx == 0
        fall = sclk_tx == 0 and self.prev_tx == 1
        if mosi != self.prev_mosi:
            # MOSI timing checker (section 4.1): MOSI changes only on a CLK2 falling
            # edge, apart from bit 7 of byte 0 at start and the forced 0 at stop.
            starting = self.running and self.rises == 0
            stopping = self.low_run >= self.half or self.stopped
            if not (fall or starting or stopping):
                self.err(f"MOSI changed {self.prev_mosi}->{mosi} without a CLK2 falling edge")
        if rise:
            if self.stopped:
                self._new_session(t)
            if self.rises == 0 and not self.bound:
                self.bound.append(t - self.half)
            self.rises += 1
            self.val = ((self.val << 1) | mosi) & 0xFF
            self.bits += 1
            if self.bits == 8:
                self.bits = 0
                self._byte_done(self.val, t, levels)
                self.val = 0
                self.wait_boundary = True
        elif fall and self.wait_boundary:
            self.wait_boundary = False
            self.byte_idx += 1
            self.bound.append(t)
            self._boundary(t)
        self.low_run = self.low_run + 1 if sclk_tx == 0 else 0
        if self.running and not self.stopped and self.rises > 0 and self.low_run > self.half + 1:
            self._on_stop(t)
        self.prev_tx, self.prev_rx, self.prev_mosi = sclk_tx, sclk_rx, mosi
        # TX scoreboard: sm_clr in this cycle empties TX FIFO[s] at the next edge
        for s in range(N):
            if (sm_clr >> s) & 1:
                self.txq[s].clear()

    # ------------------------------------------------------- MOSI parsing

    def _new_session(self, t):
        self.session += 1
        self.running = True
        self.stopped = False
        self.rises = 0
        self.bits = 0
        self.val = 0
        self.byte_idx = 0
        self.bound = [t - self.half]
        self.wait_boundary = False
        self.pstate = None
        self.session_start_item = len(self.items)
        if not self._predriven:
            # Restart without start_link (link_en came back during the stop):
            # MISO byte 0 is an idle byte whose bit 7 (0) is already on the line.
            self.miso_idx = 1
            self.miso_bits = deque([0] * 7)
            self.miso_log.append(IDLE)
        self._predriven = False

    def _on_stop(self, t):
        """Clocks stopped: the link flushed (section 4.2 step 4)."""
        self.running = False
        self.stopped = True
        self.stop_events.append(t)
        if self.bits != 0:
            self.err(f"link stopped with {self.bits} bits of a MOSI byte sent")
        self.bits = 0
        self.pstate = None
        for s in range(N):
            self.txq[s].clear()
            self.lvl[s] = 0
            self.c[s] = 0
            self.pushes_since_clr[s] = 0
            self.mcu_seq[s] = 0
        self.miso_q.clear()
        self.miso_bits.clear()
        self.miso_sched.clear()
        self.dut.miso.value = 0

    def _boundary(self, t):
        """A MOSI byte starts. If it is a payload byte, the DUT popped it now."""
        st = self.pstate
        if st and st[0] == "pay":
            item = st[1]
            s = item.sm
            strict = self._rst_in(s, item.hb, t - 3)
            if not strict and self.txq[s]:
                st[2].append(self.txq[s].popleft())
                if self.last_clear[s] < t:
                    self.lvl[s] -= 1
            else:
                st[2].append(None)

    def _byte_done(self, b, t, levels):
        idx = self.byte_idx
        hb = self.bound[idx] if idx < len(self.bound) else t
        self.mosi_bytes.append(b)
        st = self.pstate
        if st is None:
            if b == IDLE:
                self.items.append(Item(idx, "idle", hb=hb))
                COV["item_idle"] += 1
            elif NACK_BASE <= b <= NACK_BASE + 3 or ACK_BASE <= b <= ACK_BASE + 3:
                s = b & 3
                kind = "nack" if b >= NACK_BASE else "ack"
                if s >= N:
                    self.err(f"{kind} for SM {s} >= N")
                item = Item(idx, kind, s, hb=hb)
                self.headers.append(item)
                self.pstate = ("2", item)
                # clr_nack read at sample c took effect at the edge before c; a NACK
                # loaded at that same edge (boundary sample hb == c) still counts (1).
                if kind == "nack" and s < N and hb >= self.clr_nack_last[s]:
                    self.nack_model[s] = min(255, self.nack_model[s] + 1)
            elif (b >> 6) == 2:
                s = (b >> 4) & 3
                code = b & 0xF
                if s >= N or code > 7:
                    self.err(f"bad record header {b:#04x} (N={N})")
                    self.items.append(Item(idx, "bad", hb=hb))
                else:
                    item = Item(idx, "rec", s, code, hb)
                    self.headers.append(item)
                    self.pstate = ("pay", item, [], code + 1)
            else:
                self.err(f"MOSI format error: item start byte {b:#04x}")
                self.items.append(Item(idx, "bad", hb=hb))
        elif st[0] == "2":
            item = st[1]
            item.data.append(b)
            item.bounds.append(hb)
            self.pstate = None
            self._check_second(item, b, hb)
            self.items.append(item)
            COV[(f"item_{item.kind}", item.sm)] += 1
        else:
            _, item, exps, rem = st
            item.data.append(b)
            item.bounds.append(hb)
            self._check_payload(item, b, hb, exps[-1] if exps else None)
            rem -= 1
            if rem == 0:
                self.pstate = None
                self.items.append(item)
                COV[("item_rec", item.sm)] += 1
                COV[("len_code", item.code)] += 1
            else:
                self.pstate = ("pay", item, exps, rem)
        # NACK count checker (section 2.6)
        nc = rd(self.dut.st_nack_cnt)
        for s in range(N):
            got = self._slice(nc, s, 8)
            if got != self.nack_model[s]:
                self.err(f"st_nack_cnt[{s}]={got}, expected {self.nack_model[s]}")
                self.nack_model[s] = got
        # FIFO state checker, part 2: st_tx_level equals the model, mid-byte
        for s in range(N):
            if self._rst_in(s, t - 2 * self.bc, t) or self.cyc - self.last_clear[s] < 4:
                self.lvl[s] = levels[s]
                continue
            if levels[s] != self.lvl[s]:
                self.err(f"st_tx_level[{s}]={levels[s]}, model {self.lvl[s]}")
                self.lvl[s] = levels[s]

    def _check_payload(self, item, b, bk, exp):
        s = item.sm
        strict = self._rst_in(s, item.hb, bk - 3)
        maybe = self._rst_in(s, item.hb - 3, bk + 1)
        if strict:
            self.check(b == 0, f"SM {s} payload after sm_rst is {b:#04x}, not 0x00 (section 7)")
            COV["rst_padding"] += 1
            return
        if maybe and b == 0 and exp != 0:
            COV["rst_padding"] += 1
            return
        if exp is None:
            self.err(f"rec{s}@{item.idx}: payload {b:#04x} but the SM pushed nothing more")
        elif b != exp:
            self.err(f"rec{s}@{item.idx}: payload {b:#04x}, expected {exp:#04x}")

    def _check_second(self, item, b, b2):
        s = item.sm
        if s >= N:
            return
        hb = item.hb
        if self._rst_in(s, hb - 3, b2 + 1) and b == 0:
            COV[f"rst_{item.kind}_zero"] += 1
            return
        if item.kind == "ack":
            # ACK value checker (section 4.6): C[s] at selection, one-cycle slack
            ok = {self.c_hist[s][u] for u in range(max(0, hb - 3), min(hb + 1, len(self.c_hist[s])))}
            if b not in ok:
                self.err(f"ACK{s}@{item.idx} value {b}, C[s] at selection in {sorted(ok)}")
        else:
            # NACK value checker (section 4.6, 3.4): E[s] at the second-byte load
            ok = {self.e_hist[s][u] for u in range(max(0, b2 - 3), min(b2 + 1, len(self.e_hist[s])))}
            if b not in ok:
                self.err(f"NACK{s}@{item.idx} value {b}, E[s] at load in {sorted(ok)}")

    # ------------------------------------------------------------ MISO / MCU

    def _miso_next_bit(self):
        if not self.miso_bits:
            sched = self.miso_sched.pop(self.miso_idx, None)
            if sched:
                self.miso_q.extendleft(reversed(sched))
            v = self.miso_q.popleft() if self.miso_q else IDLE
            self.miso_log.append(v)
            self.miso_idx += 1
            self.miso_bits = deque((v >> i) & 1 for i in range(7, -1, -1))
        self.dut.miso.value = self.miso_bits.popleft()

    def miso_pending(self):
        return len(self.miso_q) + sum(len(v) for v in self.miso_sched.values()) + (
            1 if self.miso_bits else 0)

    def queue(self, data, at=None):
        """Queue MISO bytes now, or so that the first one is MISO byte ``at``."""
        if at is None:
            self.miso_q.extend(data)
        else:
            assert at >= self.miso_idx, f"MISO byte {at} already started ({self.miso_idx})"
            self.miso_sched.setdefault(at, []).extend(data)

    def rec(self, sm, seq, payload):
        return [header(sm, len(payload)), seq & 0xFF] + list(payload)

    def data_rec(self, sm, payload):
        """Next in-order record for SM sm (SEQ = MCU position), advancing it."""
        r = self.rec(sm, self.mcu_seq[sm], payload)
        self.mcu_seq[sm] += len(payload)
        return r

    def gap_rec(self, sm, ahead=5, length=1):
        """A record ahead of E[s] (diff 1..127): dropped, raises a NACK."""
        return self.rec(sm, self.mcu_seq[sm] + ahead, [0x5A] * length)

    async def drain_miso(self, extra=2, limit_bytes=400):
        await self.wait_until(lambda: self.miso_pending() == 0, limit_bytes * self.bc,
                              "MISO queue to drain")
        await self.wait_bytes(extra)

    async def feed_rx(self, sm, n):
        """Send n in-order bytes to RX FIFO[sm] (n <= free space) and wait."""
        while n > 0:
            k = min(8, n)
            self.queue(self.data_rec(sm, [(self.mcu_seq[sm] + i) & 0xFF for i in range(k)]))
            n -= k
        await self.drain_miso()

    async def pop(self, sm, n, limit_bytes=200):
        self.rx_req[sm] += n
        await self.wait_until(lambda: self.rx_req[sm] == 0, limit_bytes * self.bc,
                              f"{n} pops from RX FIFO[{sm}]")

    async def feed_and_pop(self, sm, n, chunk=8):
        while n > 0:
            k = min(chunk, n)
            await self.feed_rx(sm, k)
            await self.pop(sm, k)
            n -= k

    # ------------------------------------------------------------- SM side

    def push(self, sm, data, blocking=True):
        self.tx_block[sm] = blocking
        self.tx_src[sm].extend(data)

    # ------------------------------------------------------------- CSR side

    def set_tx(self, batch=None, age=None):
        if batch is not None:
            self.dut.cfg_tx_batch.value = batch
        if age is not None:
            self.dut.cfg_tx_age.value = age

    def set_ack(self, sm, every=None, timeout=None):
        if every is not None:
            self.ack_every[sm] = every
        if timeout is not None:
            self.ack_timeout[sm] = timeout
        self.dut.cfg_ack_every.value = sum(v << (8 * i) for i, v in enumerate(self.ack_every))
        self.dut.cfg_ack_timeout.value = sum(v << (8 * i) for i, v in enumerate(self.ack_timeout))

    def set_rst(self, sm, v):
        if v:
            self.sm_rst_v |= 1 << sm
        else:
            self.sm_rst_v &= ~(1 << sm)
        self.dut.sm_rst.value = self.sm_rst_v

    async def sm_reset(self, sm, hold_cycles=None):
        """sm_rst[sm] high from mid-byte for hold_cycles (default one byte time)."""
        await self.wait_mid()
        self.set_rst(sm, 1)
        await self.tick(hold_cycles or self.bc)
        self.set_rst(sm, 0)
        self.mcu_seq[sm] = 0

    async def pulse_clr_nack(self, sm):
        self.dut.clr_nack.value = 1 << sm
        await self.tick()
        self.dut.clr_nack.value = 0

    # -------------------------------------------------------------- waiting

    async def tick(self, n=1):
        for _ in range(n):
            await self._ev.wait()

    async def wait_until(self, pred, limit, what):
        for _ in range(limit):
            if pred():
                return
            await self.tick()
        if not pred():
            raise BenchError(f"timed out after {limit} cycles waiting for {what}; "
                             f"errors so far: {self.errors[:5]}")

    async def wait_byte(self, idx):
        """Wait until MOSI byte idx has started."""
        await self.wait_until(lambda: self.byte_idx >= idx, (idx - self.byte_idx + 4) * self.bc,
                              f"MOSI byte {idx}")

    async def wait_bytes(self, n):
        await self.wait_byte(self.byte_idx + n)

    async def wait_mid(self, idx=None):
        """Wait for the middle of MOSI byte idx (default: the current or next byte)."""
        if idx is not None:
            await self.wait_byte(idx)
        if idx is not None and (self.byte_idx > idx or self.bits > 4):
            raise BenchError(f"mid of MOSI byte {idx} already passed (at byte "
                             f"{self.byte_idx}, bit {self.bits})")
        await self.wait_until(lambda: self.bits == 4, 2 * self.bc, "mid-byte")
        if idx is not None:
            assert self.byte_idx == idx, f"wanted mid of byte {idx}, at {self.byte_idx}"

    async def wait_header(self, pred, limit_bytes=300, what="item header"):
        """Like wait_item, but returns as soon as the item's first byte is parsed."""
        await self.wait_until(lambda: any(pred(i) for i in self.headers),
                              limit_bytes * self.bc, what)
        return next(i for i in self.headers if pred(i))

    async def wait_item(self, pred, limit_bytes=300, what="item"):
        await self.wait_until(lambda: any(pred(i) for i in self.items),
                              limit_bytes * self.bc, what)
        return next(i for i in self.items if pred(i))

    # --------------------------------------------------------- link control

    def _drive_defaults(self):
        d = self.dut
        d.cfg_link_en.value = 0
        d.cfg_mode.value = self.mode
        d.cfg_sclk_sel.value = self.sclk_sel
        d.cfg_miso_dly.value = self.miso_dly
        d.cfg_tx_batch.value = 1
        d.cfg_tx_age.value = 0
        self.set_ack(0)
        d.sm_rst.value = 0
        d.clr_hdr_err.value = 0
        d.clr_nack.value = 0
        d.miso.value = 0
        d.rx_ready.value = 0
        d.tx_data.value = 0
        d.tx_valid.value = 0

    async def reset(self):
        self._drive_defaults()
        self.dut.rst_n.value = 0
        await self.tick(3)
        self.dut.rst_n.value = 1
        await self.tick(2)
        self.armed = True
        await self.tick(6)

    async def start_link(self):
        d = self.dut
        d.cfg_mode.value = self.mode
        d.cfg_sclk_sel.value = self.sclk_sel
        d.cfg_miso_dly.value = self.miso_dly
        self.half = divider(self.sclk_sel) // 2
        self.bc = 8 * divider(self.sclk_sel)
        self.miso_idx = 0
        self.miso_bits.clear()
        self.running = True
        self.rises = 0
        self._predriven = True
        self._miso_next_bit()     # bit 7 of MISO byte 0 before the first rising edge
        d.cfg_link_en.value = 1
        await self.wait_until(lambda: not self.stopped, 4 * self.bc, "CLK2 to start")

    async def stop_link(self):
        self.dut.cfg_link_en.value = 0
        await self.wait_until(lambda: self.stopped, 3 * self.bc, "the link to stop")
        await self.tick(8)
        self.running = False

    async def restart(self, **cfg):
        await self.stop_link()
        for k, v in cfg.items():
            setattr(self, k, v)
        await self.start_link()

    async def finish(self, limit_bytes=400):
        """Let every pushed byte reach MOSI, then report checker errors."""
        def done():
            return (all(not q for q in self.tx_src) and all(not q for q in self.txq)
                    and self.pstate is None and self.miso_pending() == 0)
        await self.wait_until(done, limit_bytes * self.bc, "TX to drain")
        await self.wait_bytes(2)
        for sm, idx in self.expect_rec:
            if not any(i.kind == "rec" and i.sm == sm and i.idx == idx for i in self.headers):
                self.err(f"expected a record of SM {sm} to start at MOSI byte {idx}")
        self.assert_ok()

    # ------------------------------------------------------------- queries

    def recs(self, sm=None, after=0):
        return [i for i in self.items if i.kind == "rec" and i.idx >= after
                and (sm is None or i.sm == sm)]

    def of(self, kind, sm=None, after=0):
        return [i for i in self.items if i.kind == kind and i.idx >= after
                and (sm is None or i.sm == sm)]

    def busy(self, after=0):
        """Items other than idle, from MOSI byte ``after`` on."""
        return [i for i in self.items if i.kind != "idle" and i.idx >= after]


async def setup(dut, **kw):
    bench = TxBench(dut, **kw)
    await bench.reset()
    await bench.start_link()
    return bench
