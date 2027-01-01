# pem_link block-level verification — findings

Results from the cocotb block-level testbench in this directory. Written for the
module owner; every claim cites the section of
[`docs/pem-link_documentation.md`](../../../docs/pem-link_documentation.md) it
rests on.

**Status:** 61 tests, 60 pass, 0 fail, 1 skip at N = 4; 61/61 at N = 2 and 3
(see [Test accounting](#test-accounting)). Verified across N = 2/3/4, both modes,
clk = 12/30/50 MHz, all four SCLK dividers and all three MISO sample delays.

**Update:** all three defects in §1 were fixed in `7581ff5` ("Implement
st_hdr_err and skip ss >= N records in pem_link_rx"). The four gap-register tests
(`FRM-03`, `FRM-04`, `FRM-05`, `STS-01`) now assert the requirement directly, and
`STS-01` also covers saturation at 255. No gap-register entries remain open.

**Update (code coverage):** the suite now runs under Questa with code coverage.
Merged with the TX suite at N = 4, every RX miss that remains is either
unreachable at N = 4 or a simulation-only check; three tests (`RST-12`,
`RST-13`, `SEQ-13`) were added to close the rest. See
[Code coverage](#code-coverage-n--4).

The specification is the single source of truth. Tests are derived from it, never
from the RTL, so a failing test is a bug report against `src/` rather than a test
to relax. Nothing under `src/` has been modified.

---

## 1. Confirmed RTL defects (all fixed in `7581ff5`)

Kept as the record of what the bench found. The `pem_link_rx.sv` line numbers
refer to the RTL before the fix.

### 1.1 `st_hdr_err` is not implemented — fixed

`pem_link_rx.sv:85-86`

```systemverilog
// TODO: placeholder driver, not implemented yet
assign st_hdr_err = 8'd0;
```

`clr_hdr_err` is wired in from the top level but never read inside
`pem_link_rx`. No counter exists anywhere in `src/`.

Required by:
- §4.5 rule 1 — a non-header value, a reserved length code, or `ss >= N` "is a
  format error and increments `st_hdr_err`"
- §2.6 — "Saturates at 255; does not wrap"
- §2.5 — `clr_hdr_err` is a "single-cycle pulse; clears `st_hdr_err`"

Recorded by `FRM-03`, `FRM-04`, `STS-01` (and `FRM-05`), which raised
`SpecNotImplemented` until the fix and now assert the counter. Verilator lint
also reported `UNUSEDSIGNAL` for `clr_hdr_err`.

Impact: the CSR cannot see MISO framing errors at all, so a mis-clocked or
corrupted link is indistinguishable from a healthy one.

### 1.2 The `ss >= N` record skip is not implemented — fixed

`pem_link_rx.sv:185` tests only the header prefix and the length code:

```systemverilog
if(shift_valid && shift_databus[7:6] == 2'b10 && shift_databus[3:0] < 4'd12) state_d = PARSE;
```

`ss` is never compared against `N`.

Required by §4.5 rule 1 — "With `ss >= N` the whole record is skipped using its
length code", and the format error increments `st_hdr_err`.

Recorded by `FRM-05`, which runs at N = 1/2/3 (and now passes at each) and is
skipped at N = 4 because
§4.5 notes `ss >= N` "cannot occur" there (`ss` is a 2-bit field).

### 1.3 SM index storage is sized to `N` but fed a fixed 2-bit field — fixed

`pem_link_rx.sv:61`, `:152`, `:153`

```systemverilog
logic [$clog2(N)-1 : 0] dest_fifo_q;                  // sized to N
dest_fifo_q <= shift_databus[5:4];                    // fed 2 bits
payload_len_q[shift_databus[5:4]] <= payload_len;     // N-element array, 2-bit index
```

§2.1 permits `N` = 1–4 and `pem_link.sv` elaboration-checks that range, so all
four values are supposed to work. §4.5 makes `ss` a fixed 2-bit field regardless
of `N`. Verilator lint reports two `WIDTHTRUNC` warnings here.

This is only *reachable* because 1.2 is missing, so 1.2 and 1.3 are one compound
defect: implement the `ss >= N` check and the sizing stops mattering; fix the
sizing alone and a record that §4.5 says to skip is still silently discarded
without incrementing `st_hdr_err`.

**Behaviour depends on `N`, and not monotonically:**

| N | `$clog2(N)` | Behaviour when `ss >= N` | Severity |
| --- | --- | --- | --- |
| 4 | 2 bits | Unreachable — `ss` 0–3 are all valid | None |
| 3 | 2 bits | `ss = 3` indexes past a 3-entry array. Icarus discards out-of-range writes, so the record *looks* correctly skipped | **Deceptive** — undefined behaviour imitating the fix |
| 2 | 1 bit | `ss = 2` → FIFO 0, `ss = 3` → FIFO 1. The record lands in a different, valid SM's FIFO | **Worst** — silent cross-SM corruption, no error raised |
| 1 | 0 bits → `[-1:0]` | Null range. Icarus tolerates it; another tool may not | Tool-dependent |

N = 3 deserves attention precisely because it *appears* to work. Nothing in
simulation can be relied on there: synthesis may write FIFO 0, optimise the index
away, or infer a latch. `FRM-05` therefore also checks `st_hdr_err`, so the N = 3
case cannot masquerade as a pass.

~~Until this is fixed, N = 4 is the only safe instantiation.~~ No longer
applies: `7581ff5` implements the `ss >= N` path and masks everything indexed by
the SM field while such a record is skipped, so the truncated index is never
used. `FRM-05` passes at N = 1, 2 and 3.

**Suggested direction** (owner's call): make the SM index 2 bits unconditionally,
since it holds a 2-bit protocol field and its width should not track `N`, and
implement §4.5 rule 1's `ss >= N` path. Then all four values of `N` behave
identically and `FRM-05` becomes a plain passing test at every `N`.

---

## 2. Claims withdrawn

Listed so nobody chases them. All three were raised earlier in review and did not
survive checking.

| Claim | Why it was wrong |
| --- | --- |
| "Both SCLKs free-run for a byte after reset, violating §4.2 step 1" | Misread the reset concatenation in `pem_link_clk.sv:41`. `{running, clk1_run, stop_pend, sclk_rx, sclk_tx} <= 5'b01000` — the set bit is `clk1_run`, the second field. `running` does reset to 0 and the clocks are genuinely quiet. `TIM-04a` asserts the requirement and passes. |
| "`st_link_busy` is generated then dropped at the top level" | The specification never mentions `st_link_busy`; §2.6 lists only `st_hdr_err`, `st_nack_cnt`, `st_rx_level`, `st_tx_level`. `pem_link_ctrl.sv:92` produces a signal nothing asks for and `pem_link.sv:94` leaves it unconnected. Dead code, not a dropped requirement. |
| "`rst_n` is flopped both synchronously and asynchronously" (lint `SYNCASYNCNET`) | Both clk-only blocks are legitimate. `pem_link_rx.sv:267` is inside `` `ifndef SYNTHESIS `` — the simulation-only `$error` guarding the mode-1 prediction, not a flop. `pem_link_fifo.sv:56` is the memory array write, which intentionally has no reset (standard RAM practice, and the reason an empty FIFO's head byte reads X). §2.2 asks for an asynchronous reset and both real reset blocks honour it. |

---

## 3. Style and configuration

| Item | Where | Note |
| --- | --- | --- |
| Missing `` `default_nettype none `` | `pem_link_clk.sv` | The other five sub-blocks set it |
| Missing timescale | `pem_link.sv:9`, `pem_link_ctrl.sv:19` | Lint `TIMESCALEMOD`; other modules have one |
| Missing newline at end of file | `pem_link_clk.sv:52` | Lint `EOFNEWLINE` |
| `clock_hz: 50` | `info.yaml:8` | The field is in **hertz**, so this declares 50 Hz. Should be `50000000` |
| Still the Tiny Tapeout template | `src/project.v` | `pem_link` is not instantiated; `clk`, `rst_n` and `ena` go to `_unused`. Expected at this stage, but the integration is outstanding |

---

## 4. Design note, not a defect

In `pem_link_rx.sv`'s `RECEIVE` state, `nack_req` on a full FIFO has no `mode_q`
gate, while §6 forbids FIFO-full NACKs in mode 1 entirely ("no data is dropped
for FIFO-full reasons"). The branch is unreachable while the `clk1_hold`
prediction works — that is what the `$error` at `pem_link_rx.sv:265-270` guards —
but the mode-1 invariant is not expressed in the RTL, so a prediction failure
degrades into a specification violation rather than a clean stall.

---

## 5. Open questions for the owner

1. **Throughput target vs base clock (§6).** §6 asks for 10 Mbit/s. `TIM-01`
   measures 7.4999 MHz at clk = 30 MHz ÷4 — the ISA's base clock cannot reach the
   target, which needs the 50 MHz PLL (12.5 Mbit/s). Is 10 Mbit/s conditional on
   the PLL?
2. **FIFO depth.** §2.1 says "8 (fixed)" and §4.3 repeats it; the RTL agrees. An
   ISA document reportedly claims 4 entries. The ISA appears to need correcting.
3. **Nominal clk frequency.** §4.1's examples use 50 MHz; the ISA treats 30 MHz as
   the base requirement with 50 MHz as a stretch goal. The bench sweeps both
   rather than choose, but `info.yaml` has to state one.
4. **CSR layout (§2.5).** "CSR addresses and register packing are not defined
   yet", so nothing here verifies the register map.

---

## 6. What is and is not verified

**Well covered.** §4.5 (the MISO record parser) is the strongest area — header
framing, the length-code table, `E[s]` arithmetic including the modulus wrap, all
three `seq_diff` classes, the NACK-once-per-gap latch, partial-overlap
retransmissions, and exact drop positions. Also §4.4, §5 (mode 0), §7 (per-SM
reset) and the §6 pause rules including every documented exit path.

**Not covered at all.**

- **The entire TX path**, by construction: the bench ties `tx_valid = 0` and
  `cfg_ack_every = 0`, so no TX record ever exists and ACKs are suppressed. The
  scheduler only ever selects NACK or idle. Untested: ACK generation and
  `ack_timeout` (§4.7), `tx_batch`/`tx_age` eligibility, scheduler priority and
  round-robin, largest-encodable-length selection (§4.6), `C[s]` and its wrap,
  TX FIFO and `tx_ready` backpressure (§4.3), `0x00` padding on `sm_clr` (§7),
  `st_tx_level` (§2.6). This is roughly half the module and needs its own plan.
- ~~`st_hdr_err` saturation cannot be tested until 1.1 lands.~~ Now covered by
  `STS-01`, alongside `st_nack_cnt` saturation in `STS-04`.
- **The TX path** is covered by its own suite in
  [`../L2-pem-link-tx`](../L2-pem-link-tx), not by this bench.

**Partially covered.** Mode 1 is exercised by nine tests but the
mode × divider × sample-delay cross product has not been run to completion;
a mode-1 timing-dependent prediction bug could still hide there.

### Test accounting

| N | Pass | Fail | Skip |
| --- | --- | --- | --- |
| 4 (default) | 60 | 0 | 1 |
| 3 | 61 | 0 | 0 |
| 2 | 61 | 0 | 0 |
| 1 | 56 | 0 | 5 |

N = 4 is also clean with `MODE=1`, `MISO_DLY=1` and `3` (both modes) and
`CLK_HZ=30000000`. The skip at N = 4 is `FRM-05`, where §4.5 states the stimulus
cannot exist. At N = 1 the five skips are the tests that need a second SM
(`SEQ-09`, `BUF-06`, `RST-08`, `BUF-12`, `RST-12`).

`BUF-13` used to fail at ÷4 with `MISO_DLY=3`: its wait for the first FIFO fill
allowed exactly the 11 byte times the bytes need on the wire, with nothing for
the sample delay. It now allows one byte more. The RTL was not at fault: with
the longer wait the FIFO fills four times, all 32 bytes arrive in order and no
NACK is sent. Every pass now verifies a requirement: the gap-register
tests that used to pass by raising `SpecNotImplemented` assert directly since
`7581ff5`.

### Code coverage (N = 4)

Only N = 4 is measured: it is the instantiation the chip uses, and the FIFO depth
is fixed at 8. Questa 2024.1 (`+cover=bcesf`), this suite at five points at ÷4
(mode 0 with `MISO_DLY` 1/2/3, mode 1 with 2/3), merged with the TX suite's five
N = 4 points, which include ÷32. `make cov-sweep` also has a mode-0 ÷32 point for
this suite; it adds no RX coverage and takes about two hours under Questa.

| Statements | Branches | Conditions | Expressions | FSM states | FSM transitions |
| --- | --- | --- | --- | --- | --- |
| 469/474 | 370/377 | 91/110 | 121/134 | 12/12 | 19/19 |

The first run of this suite left four RX items that the tests could reach but
did not. Each now has a test:

| RTL (`pem_link_rx.sv`) | Case | Test |
| --- | --- | --- |
| `PARSE`, `clr_cur` on the SEQ byte | `sm_rst` begins in the cycle the SEQ byte completes | `RST-12` |
| `RECEIVE`, `clr_cur` on the last payload byte | `sm_rst` begins in the cycle the last byte completes; the parser must return to `WAIT`, not `DISCARD` | `RST-12` |
| `RECEIVE`, FIFO full with `nack_sent` set | a resend at E[s] into a FIFO that is still full: dropped, no second NACK | `SEQ-13` |
| FSM `PARSE → WAIT` | `link_en` cleared while a header byte is in flight | `RST-13` |

Every item still missed falls in one of these groups:

| Where | Why it is not hit |
| --- | --- |
| rx: every `bad_ss_q` term, the `ss >= N` compare and its `err_raise` | `ss` is 2 bits, so `ss >= N` cannot occur at N = 4 (§4.5). `FRM-05` covers it at N < 4 |
| rx: the mode-1 `$error` guard (`` `ifndef SYNTHESIS ``) | A check that must never fire; hitting it would be a bug |
| rx FIFOs 0-3: `clr` and `do_wr` in the same cycle | The parser writes a FIFO only while `clr_cur` is 0, and `clr_cur` is that FIFO's `sm_clr`, which a flush also raises. Unreachable by design |
| tx, SM 1-3: `clr_nack` together with a NACK start, `st_nack_cnt` held at 255, TX FIFO `clr` with a push | Covered on SM 0; SMs 1-3 are the same generate block |
| tx: payload state with an empty FIFO and no clear; `case` default | Unreachable by design / defensive (TX plan) |
| clk: `ph` at its end value while stopped, `stop_pend` with `run_req`, `clk1_run` = 0 in mode 0 | Not reachable from the top level; defensive logic in `pem_link_clk` (TX plan) |
| ctrl: the `state_q == RUN` / `FLUSH` expression rows | Questa does not score these for a recognised FSM variable; all states and transitions are hit |

### Why the passes are trustworthy

Test suites can pass while testing nothing, so three independent checks were run:

- **Mutation testing** — six RTL mutants were injected into copies of `src/`
  (header prefix, reserved-code bound, SCLK divider, FIFO depth, the `nack_sent`
  latch, and a forced spurious pause). **All six were caught.** `src/` was never
  modified; the builds read from a scratch copy via a `SRC_DIR` override.
- **Negative control** — the suite was run with `cfg_link_en` never asserted, a
  testbench that cannot verify anything. **37 of 58 failed**, with only `TIM-04a`
  passing, which is correct because its subject *is* the disabled link. An earlier
  revision left three gap tests passing under this control, because cocotb's
  `expect_fail` accepts a failure for *any* reason — including a stimulus that
  never arrived. Those tests now raise a dedicated `SpecNotImplemented` exception
  and establish a positive control first, so a bench fault reports a real failure
  instead of masquerading as the expected gap.
- **Configuration sweep** — N = 2/3/4, both modes, 12/30/50 MHz, all four
  dividers, all three sample delays. Only 50 MHz was ever exercised before: an odd
  picosecond half-period made cocotb reject the clock at 30 MHz, aborting every
  test before the DUT was clocked.

### Note on the error ledger

Simulation found defects 1.1 and 1.2. Defect 1.3 came from Verilator lint and was
confirmed by the N sweep. The deeper interaction tests — partial overlaps, exact
drop positions, modulus-wrap boundaries, repeated pause/resume across a 32-byte
record, multi-SM asymmetric occupancy, dropped records meeting a full FIFO —
found **no further RTL defects**. Every failure they produced was a defect in the
test. The RX datapath appears genuinely correct, and that is a result rather than
a lack of effort. The remaining risk is concentrated in TX and in structural
coverage.

---

## 7. Tooling

**Simulator: Icarus Verilog 12.0** (`SIM=icarus`, the default). `-g2012` is
required, not optional, because the RTL uses `typedef enum`, `foreach`, `$clog2`
and casts. Icarus's 4-state logic matters here: `pem_link_fifo`'s storage array is
intentionally unreset, so an empty FIFO's head byte genuinely reads X, and §2.4
defines `rx_data` as meaningful only while `rx_valid` is high. A 2-state
simulator would read those bits as 0 and hide uninitialised-read bugs.

**Linting: Verilator 5.020 `--lint-only`** — works today and needs no cocotb, so
it is unaffected by the version gate below. It found defect 1.3 statically in
about a second, which the dynamic suite needed a mutation campaign and an `N`
sweep to reach. Worth adding as a CI gate; static and dynamic checks find
disjoint classes of bug.

```sh
verilator --lint-only -Wall -Wno-DECLFILENAME --top-module pem_link -GN=2 src/L1-PEm-system/L2-PEm-link/pem_link*.sv
```

**Coverage: Questa only.** cocotb 2.0.1 requires Verilator ≥ 5.036 and the
devcontainer ships 5.020 (Debian package `verilator 5.020-1`), so the suite
cannot run under Verilator, and Icarus has no coverage support. Code coverage
therefore comes from Questa (`make SIM=questa CODE_COV=1`, see
[Running it](#8-running-it)); results are in
[Code coverage](#code-coverage-n--4). Mutation testing complements it: it
measures whether a bug would be *caught*, not only whether a line was
*executed*.

**Assertions: unavailable on both tools.** Icarus 12.0 supports only immediate
`assert`; concurrent SVA and covergroups are syntax errors. Verilator 5.020
`--assert` handles simple concurrent properties but not `##N` delays, and has no
covergroups. The verification plan's A1–A10 assertion set cannot run on either,
and genuine functional coverage would need Questa, VCS or Xcelium.

---

## 8. Running it

```sh
export PATH=/ttsetup/venv/bin:$PATH          # devcontainer venv
cd test/block-level-tests/L2-pem-link

make                                          # full suite, ~10 s
make WAVES=1 && gtkwave pem_link.fst          # with waveform
make N=2                                      # exercises the ss >= N path
make MODE=1                                   # pull mode
make CLK_HZ=30000000                          # ISA base clock
make SCLK_SEL=3 MISO_DLY=3                    # /32 divider, k = 3
make clean

# Code coverage (needs vsim/vcover on PATH; about 15 min per point at /4)
make SIM=questa CODE_COV=1                    # one point, UCDB in cov/
make cov-sweep cov-report                     # the six N = 4 points, merged into cov/
```

Run Questa points one at a time per directory: cocotb's Questa flow maps its
library in `modelsim.ini` in the current directory, so two runs side by side in
the same directory overwrite each other's mapping.

`N` is the only real RTL parameter and is passed as `-P`. `MODE`, `SCLK_SEL` and
`MISO_DLY` are runtime `cfg_*` input ports, passed to Python through the
environment. `CLK_HZ` is bench-only: it sets the period of the clock cocotb
drives, modelling what the Tiny Tapeout harness supplies, since this block does
not generate `clk`.

Filtering a single test needs care — the Makefile does not quote
`COCOTB_TEST_FILTER`, so a `|` in the regex leaks to the recipe shell:

```sh
make COCOTB_TEST_FILTER="test_buf04.*"        # fine
```

`WAVES=1` compiles `wave_probe.sv` as a second top alongside the DUT. cocotb
drives `pem_link` directly with no testbench wrapper, matching the other
block-level tests, so no module exists to host `$dumpvars`; that file supplies
one. It dumps the whole hierarchy, which makes internal state visible for
debugging — the parser FSM, `E[s]`, `nack_sent`, `clk1_hold` — while the tests
themselves assert only on top-level ports.
