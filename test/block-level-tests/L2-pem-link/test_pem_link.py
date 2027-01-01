"""Block-level tests for pem_link, the L2 SPI link controller.

Scope
-----
Black-box verification of the whole link: the bench drives and observes only the
``pem_link`` top-level ports. There are no hierarchical reads into
``pem_link_rx``/``_tx``/``_clk``/``_ctrl``, matching the house style used by the
other block-level benches ("public ports only, no hierarchical reads").

Direction naming follows the spec and is from the PEm's point of view:
  * RX = MCU -> PEm -> SM, carried on MISO. The bench plays the MCU here.
  * TX = SM -> PEm -> MCU, carried on MOSI. The bench observes it.
The PEm is the SPI master, so MISO is the line the bench drives and both SCLKs
are DUT outputs.

Source of truth
---------------
Every constant below is derived from the RTL on branch ``L2/pem-link`` and cites
the file and line it came from. Where the RTL and
``docs/pem-link_documentation.md`` is the single source of truth. Every pass
criterion in this file is derived from a numbered section of that document, or
from a resolved open question answered by the module owner, and cites it. The
RTL is never the authority: when the RTL and the specification disagree, the
specification wins and the test fails, because the point of the bench is to
measure the RTL's conformance to the architecture rather than to describe it.

A consequence worth stating plainly: a failing test here is a bug report against
``src/``, not a test to be relaxed. A test may only be loosened by quoting the
specification clause that permits the RTL's behaviour - see RST-03, where
section 7 explicitly allows two outcomes. RTL file:line references appear only
in the gap register below, to say why a test is expected to fail.

Nothing in ``src/`` is modified by this bench.

Gap register: specification requirements the RTL does not yet meet
------------------------------------------------------------------
This list is the authoritative record of where the implementation lags the
architecture. A test for an open entry raises ``SpecNotImplemented``, which its
``expect_error`` accepts; when the RTL is fixed, the raise becomes a plain
assert and ``expect_error`` is dropped.

**No entries are open.** Closed entries, kept for the record:

1. **Format-error counting (section 4.5 rule 1, section 2.6).** ``st_hdr_err``
   was tied to zero and ``clr_hdr_err`` was never read. Implemented in
   ``7581ff5``. FRM-03, FRM-04, FRM-05 and STS-01 now assert it directly, and
   STS-01 also covers saturation at 255.
2. **Absent-SM records (section 4.5 rule 1).** A header with ``ss >= N`` was
   parsed into whichever FIFO the truncated index named (at N = 2, another
   SM's). Implemented in ``7581ff5``. FRM-05 asserts the skip at N < 4.
(An earlier draft of this bench also listed a
third, claiming the clocks free-run for a byte after reset; that was a misreading
of the reset concatenation in ``pem_link_clk.sv``, where the set bit belongs to
``clk1_run`` and ``running`` does reset to 0. TIM-04a asserts the requirement and
passes.)

Each format-error test is split in two: one asserting the observable
consequence (the byte is not accepted - level unchanged, no NACK) and a
companion asserting ``st_hdr_err`` itself. The split dates from when the counter
was unimplemented; it is kept because the two halves fail for different
reasons.

Simulator note
--------------
``pem_link_rx.sv:265-270`` contains a ``$error`` that fires in mode 1 when a
payload byte arrives for a full RX FIFO, i.e. when the ``clk1_hold`` prediction
failed. In cocotb that surfaces as a simulator-level error rather than a Python
exception, so a mode-1 test can report "pass" while the RTL raised it. Check the
simulator log for ``clk1_hold prediction failed`` when reading BUF-03/BUF-04
results.
"""

import os
from collections import deque

import cocotb
from cocotb.clock import Clock
from cocotb.triggers import FallingEdge, RisingEdge, Timer
from cocotb.utils import get_sim_time

# ---------------------------------------------------------------------------
# Bench configuration (see the Makefile for how these are supplied)
# ---------------------------------------------------------------------------

#: Number of SMs the DUT serves. This is the one real RTL parameter.
N = int(os.environ.get("N", "4"))

#: Frequency in Hz of the ``clk`` input, in the bench's model of it.
#:
#: This block does not generate ``clk`` and has no control over it: ``clk`` is a
#: Tiny Tapeout harness input, declared in the ``tt_um_*`` interface in
#: src/project.v and supplied by the carrier board, and ``info.yaml`` is where a
#: project states the frequency it wants. What this block *does* own is the
#: division of ``clk`` into SCLK (section 4.1), which is what SCLK_DIVIDERS and
#: TIM-01 cover.
#:
#: So this is a constraint to be swept, not a design choice: the RTL must work at
#: whatever the harness supplies. Section 4.1 states every timing relationship in
#: clk cycles ("SCLK = clk / divider", "k clk cycles later"), so changing it only
#: rescales simulated time - but a bench that runs at one frequency has still
#: only ever demonstrated one. See CLOCK_FREQUENCIES_OF_INTEREST.
CLK_HZ = int(os.environ.get("CLK_HZ", "50000000"))

#: cfg_sclk_sel: index into SCLK_DIVIDERS.
SCLK_SEL = int(os.environ.get("SCLK_SEL", "0"))

#: cfg_miso_dly: sample k clk cycles after each CLK1 falling edge.
MISO_DLY = int(os.environ.get("MISO_DLY", "2"))

#: cfg_mode: 0 = predictive, 1 = pull.
MODE = int(os.environ.get("MODE", "0"))

# ---------------------------------------------------------------------------
# Constants derived from the RTL
# ---------------------------------------------------------------------------

# Section numbers below refer to docs/pem-link_documentation.md.

#: Section 4.1: "8-bit bytes, MSB first".
BITS_PER_BYTE = 8

#: Section 2.5, cfg_sclk_sel: "0 = /4, 1 = /8, 2 = /16, 3 = /32". Section 4.1
#: gives the resulting rates at clk = 50 MHz and states 50% duty.
SCLK_DIVIDERS = (4, 8, 16, 32)

#: Section 2.5: cfg_sclk_sel default 0.
SCLK_SEL_RESET = 0

#: Section 2.5: cfg_miso_dly default 2.
MISO_DLY_RESET = 2

#: Section 2.5, cfg_miso_dly: "Value = k (1-3); 0 is treated as 1".
MISO_DLY_MIN = 1
MISO_DLY_MAX = 3

#: Section 2.1: "FIFO depth | 8 (fixed)". Section 4.3 repeats it as "an 8-byte
#: RX FIFO and an 8-byte TX FIFO". An ISA document reportedly claims 4 entries;
#: that contradicts this specification and is an escalation, not a value to use.
FIFO_DEPTH = 8

#: Section 2.6: st_rx_level / st_tx_level are 4N wide, "0-8 bytes" per SM.
LEVEL_SLICE_BITS = 4

#: Section 2.2 preamble: per-SM byte buses are 8N wide, SM s at [8s+7:8s].
BYTE_SLICE_BITS = 8

#: Section 4.5: the record header is "10ss llll", ss = SM index, llll = length
#: code. Section 4.5 rule 1: "any byte not matching 10xxxxxx is discarded".
HEADER_PREFIX = 0b10
HEADER_PREFIX_SHIFT = 6
HEADER_SM_SHIFT = 4
HEADER_SM_MASK = 0b11
HEADER_CODE_MASK = 0b1111

#: Section 4.4: length codes 12-15 are "Reserved". Section 4.5 rule 1 makes a
#: reserved code a format error, discarding only that one byte.
LENGTH_CODE_RESERVED_MIN = 12
LENGTH_CODE_MAX = 15

#: Section 4.4 length code table: codes 0-7 carry "1-8 (code + 1)" payload
#: bytes, then 8 -> 12, 9 -> 16, 10 -> 24, 11 -> 32.
PAYLOAD_LEN_BY_CODE = {
    0: 1, 1: 2, 2: 3, 3: 4, 4: 5, 5: 6, 6: 7, 7: 8,
    8: 12, 9: 16, 10: 24, 11: 32,
}

#: Section 4.5: a record is "a header, a SEQ byte, then the payload".
RECORD_OVERHEAD_BYTES = 2

#: Section 4.6 MOSI item table: NACK is "0xE0 + s" then E[s]; ACK is "0xD0 + s"
#: then C[s]; a TX record reuses the "10ss llll" header with no SEQ byte.
NACK_BYTE_BASE = 0xE0
ACK_BYTE_BASE = 0xD0
TX_HEADER_PREFIX = 0b10

#: Section 4.5 rule 1: "0x00 is the normal idle byte". Section 4.6 lists 0x00 as
#: the MOSI idle item.
IDLE_BYTE = 0x00

#: Section 4.5: SEQ is a stream position "modulo 256"; rule 2 computes
#: "diff = (SEQ - E[s]) mod 256".
SEQ_MODULUS = 256

#: Section 4.5 rule 2: "diff = 1-127" means the MCU is ahead, so the record is
#: dropped and a NACK is raised once per gap; "diff = 128-255" is a
#: retransmission of accepted bytes and is dropped silently.
SEQ_DIFF_AHEAD_MAX = 127

#: Section 2.6: st_hdr_err "Saturates at 255; does not wrap"; st_nack_cnt is
#: "Saturating".
STATUS_COUNT_MAX = 0xFF
NACK_COUNT_MAX = STATUS_COUNT_MAX
HDR_ERR_COUNT_MAX = STATUS_COUNT_MAX

#: Section 2.5, cfg_mode: "0 = predictive, 1 = pull".
MODE_PREDICTIVE = 0
MODE_PULL = 1

#: Section 2.5, cfg_ack_every: "0 = this SM sends no ACK at all". Section 6 notes
#: the MCU may use this in mode 1 since CLK1 provides back-pressure. The bench
#: sets it so MOSI carries only NACKs and TX records.
ACK_EVERY_DISABLED = 0

#: Section 3.4, clk1_hold prediction: hold when the FIFO level "plus 1 if byte n
#: is itself written to RX FIFO[s], is >= 8". Section 3.4 also states the
#: starvation bound: "a pause requires at least 7 bytes in the FIFO".
PAUSE_LEVEL_THRESHOLD = FIFO_DEPTH
PAUSE_MIN_LEVEL = FIFO_DEPTH - 1

#: Section 4.2 step 4: on a stop "the byte in flight completes, then the clocks
#: stop", so a shutdown is bounded by one byte time plus the ctrl walk.
STOP_MARGIN_CYCLES = 8

#: Observation window for the "quiet after reset" requirement of section 4.2
#: step 1, and the settle time LinkBench.reset allows before raising
#: cfg_link_en. One byte time at the reset divider: long enough that any clock
#: activity would have appeared, short enough to stay a bounded check. The reset
#: divider is the right one because section 2.5 latches cfg_sclk_sel only on the
#: rising edge of link_en, which has not happened yet.
RESET_QUIET_WINDOW_CYCLES = BITS_PER_BYTE * SCLK_DIVIDERS[SCLK_SEL_RESET]

# ---------------------------------------------------------------------------
# Timing helpers
# ---------------------------------------------------------------------------

#: Clock period in picoseconds, rounded to an even number.
#:
#: cocotb requires an even period when ``period_high`` is not given, because it
#: splits the period in half internally. An odd value raises ValueError before
#: the DUT is ever clocked - which is how 30 MHz (1e12/30e6 = 33333 ps, odd)
#: silently went untested until a config sweep found it. Rounding to even keeps
#: every frequency runnable.
CLOCK_PERIOD_PS = 2 * round(5e11 / CLK_HZ)

#: The frequency the bench actually models, after that rounding.
CLOCK_HZ_MODELLED = 1e12 / CLOCK_PERIOD_PS

#: Error introduced by the rounding, in parts per million. Asserted rather than
#: assumed: a frequency so low that the even-period rounding shifted it
#: materially would make the timing tests measure something other than what the
#: run claims to be testing. 100 ppm is far tighter than any real clock source
#: and still admits every frequency of interest (30 MHz costs 20 ppm, 50 MHz 0).
CLOCK_ROUNDING_ERROR_PPM = abs(CLOCK_HZ_MODELLED - CLK_HZ) / CLK_HZ * 1e6
CLOCK_ROUNDING_ERROR_PPM_MAX = 100
assert CLOCK_ROUNDING_ERROR_PPM <= CLOCK_ROUNDING_ERROR_PPM_MAX, (
    f"CLK_HZ={CLK_HZ} rounds to a {CLOCK_PERIOD_PS} ps even period, i.e. "
    f"{CLOCK_HZ_MODELLED:.0f} Hz, an error of {CLOCK_ROUNDING_ERROR_PPM:.0f} ppm "
    f"(limit {CLOCK_ROUNDING_ERROR_PPM_MAX}). Pick a frequency whose half-period "
    "is closer to a whole picosecond.")

#: Frequencies this block is expected to work at, for the config matrix.
#: 30 MHz is the ISA's base requirement and 50 MHz its PLL stretch goal; the SPI
#: specification's examples use 50 MHz. They disagree about which is nominal,
#: which is an open question for the module owner - so the bench sweeps both
#: rather than pick. 12 MHz is included as a low-rate corner: section 4.1 argues
#: a MISO sample delay k that works at the fastest divider works at every
#: divider, and that argument should hold at a slow clk too.
CLOCK_FREQUENCIES_OF_INTEREST = (12_000_000, 30_000_000, 50_000_000)

#: Delay inserted after a clk edge before reading DUT outputs, so that a read
#: never races the non-blocking assignments scheduled on that same edge. The
#: other block-level benches use the same technique.
SETTLE_PS = max(1, CLOCK_PERIOD_PS // 10)


def timeout_ps(cycles):
    """Convert a clk-cycle budget into the picoseconds cocotb wants."""
    return cycles * CLOCK_PERIOD_PS


def byte_cycles(sclk_sel):
    """clk cycles taken by one byte on the wire at the given divider."""
    return BITS_PER_BYTE * SCLK_DIVIDERS[sclk_sel]


#: Worst-case cycles for the longest single record (32-byte payload) at the
#: slowest divider, used to size the generic test budget.
_LONGEST_RECORD_BYTES = max(PAYLOAD_LEN_BY_CODE.values()) + RECORD_OVERHEAD_BYTES
_SLOWEST_BYTE_CYCLES = BITS_PER_BYTE * SCLK_DIVIDERS[-1]

#: Budget for a test that moves a handful of records. Deliberately generous: a
#: timeout is a safety net against a hang, not a performance assertion.
DEFAULT_TIMEOUT_CYCLES = 24 * _LONGEST_RECORD_BYTES * _SLOWEST_BYTE_CYCLES

#: Budget for the full header sweep (every ss x every valid length code).
SWEEP_TIMEOUT_CYCLES = 8 * len(PAYLOAD_LEN_BY_CODE) * N * \
    _LONGEST_RECORD_BYTES * _SLOWEST_BYTE_CYCLES

# ---------------------------------------------------------------------------
# Pure helpers (no DUT access, so they form an independent expectation)
# ---------------------------------------------------------------------------


def payload_len_for(code):
    """Payload byte count for a length code. Raises on a reserved code."""
    if code not in PAYLOAD_LEN_BY_CODE:
        raise ValueError(f"length code {code} is reserved, it has no payload length")
    return PAYLOAD_LEN_BY_CODE[code]


def code_for_payload_len(length):
    """Smallest length code encoding exactly ``length`` payload bytes."""
    for code, size in sorted(PAYLOAD_LEN_BY_CODE.items()):
        if size == length:
            return code
    raise ValueError(f"no length code encodes exactly {length} payload bytes")


def code_at_least(length):
    """Smallest length code whose payload holds at least ``length`` bytes.

    Returned with the exact payload size, because a record must carry exactly as
    many payload bytes as its length code declares - sending fewer leaves the
    parser mid-record and every later byte is misread.
    """
    for code, size in sorted(PAYLOAD_LEN_BY_CODE.items(), key=lambda kv: kv[1]):
        if size >= length:
            return code, size
    raise ValueError(f"no length code holds {length} payload bytes")


def make_header(sm, code):
    """Build a record header byte ``10ss_llll``."""
    return ((HEADER_PREFIX << HEADER_PREFIX_SHIFT)
            | ((sm & HEADER_SM_MASK) << HEADER_SM_SHIFT)
            | (code & HEADER_CODE_MASK))


def make_record(sm, seq, payload=None, code=None):
    """Build the on-wire bytes of one record: header, SEQ, then the payload.

    ``payload`` defaults to a recognisable ramp. ``code`` defaults to the
    smallest code that encodes the payload exactly, so a caller can pass a
    deliberately mismatched code to test the parser's length handling.
    """
    if payload is None:
        payload = [0x10 + i for i in range(payload_len_for(code if code is not None else 0))]
    payload = list(payload)
    if code is None:
        code = code_for_payload_len(len(payload))
    return [make_header(sm, code), seq & 0xFF] + payload


def is_header_byte(value):
    """True when ``value`` is a valid record header.

    Section 4.5 rule 1: a header matches ``10xxxxxx``; section 4.4 reserves
    length codes 12-15, and rule 1 makes a reserved code a format error rather
    than a header.
    """
    return ((value >> HEADER_PREFIX_SHIFT) == HEADER_PREFIX
            and (value & HEADER_CODE_MASK) < LENGTH_CODE_RESERVED_MIN)


def seq_diff(seq, expected):
    """diff = (SEQ - E[s]) mod 256, as section 4.5 rule 2 defines it."""
    return (seq - expected) % SEQ_MODULUS


def bits_msb_first(value, width=BITS_PER_BYTE):
    """Split a byte into its bits, most significant first (SPI wire order)."""
    return [(value >> (width - 1 - i)) & 1 for i in range(width)]


def slice_bus(bus_value, index, width):
    """Extract SM ``index``'s slice from an already-integer packed bus value."""
    return (bus_value >> (index * width)) & ((1 << width) - 1)


def signal_bits(signal):
    """Return a packed signal's value as a bit string, MSB first."""
    value = signal.value
    binstr = getattr(value, "binstr", None)      # cocotb 1.x BinaryValue
    return binstr if binstr is not None else str(value)


def slice_signal(signal, index, width, what):
    """Extract SM ``index``'s slice from a packed DUT bus, tolerating X elsewhere.

    Converting the whole bus to an integer first would fail whenever *any*
    other SM's slice holds X. That is the normal state of this DUT, and
    legitimately so: section 2.4 defines ``rx_data`` as the head byte of RX
    FIFO[s], which is meaningful only while ``rx_valid[s]`` is high, so an
    empty FIFO's slice is undefined. Slicing the bit string first keeps one
    empty
    FIFO from making every other SM's slice unreadable.
    """
    bits = signal_bits(signal)
    high = len(bits) - index * width
    chunk = bits[high - width:high]
    if len(chunk) != width or any(bit not in "01" for bit in chunk):
        raise ValueError(
            f"{what}[{index}] is not readable: slice {chunk!r} of {bits!r}. "
            "An X here means the value is undefined - for rx_data that is "
            "expected unless rx_valid is high.")
    return int(chunk, 2)


# ---------------------------------------------------------------------------
# Bench
# ---------------------------------------------------------------------------

#: The live clock task, or None. Several tests build a fresh bench per iteration
#: (to sweep a latched-at-startup setting) and must share one clock, because a
#: second Clock driving the same signal would fight the first. But cocotb reaps
#: every task when a test ends, so the clock cannot simply be started once for
#: the whole simulation: each test has to restart it. Hence "reuse it while it
#: is alive, restart it once it has been reaped", rather than a plain singleton.
_clock_task = None

#: MISO driver and MOSI monitor coroutines currently attached to the DUT. They
#: outlive the bench that started them, so they are cancelled before new ones
#: are attached - otherwise two drivers write dut.miso at once.
class SpecNotImplemented(Exception):
    """Raised when the RTL does not yet implement a specification requirement.

    Why this exists rather than ``expect_fail``: cocotb's ``expect_fail`` marks a
    test as succeeding when it fails *for any reason at all*. A test marked that
    way reports "passed: failed as expected" even when the bench itself is
    broken and the stimulus never reached the DUT - which was demonstrated by
    running the suite with the link deliberately never enabled, where all three
    expect_fail tests still reported success while 34 other tests failed.

    So a gap-register test must distinguish two outcomes:

    * the requirement is genuinely unimplemented -> raise this exception, which
      ``expect_error=SpecNotImplemented`` accepts, and the test reports success;
    * anything else, including a bench fault or a failed positive control ->
      an ordinary AssertionError, which does NOT satisfy the expectation and so
      reports a real failure.

    Every test using this must first establish a positive control with plain
    asserts, proving the link is running and the stimulus lands, before raising
    it. When the RTL implements the requirement, replace the raise with a plain
    assert and drop ``expect_error`` from the decorator.
    """


_agents = []


def _ensure_clock(dut):
    """Start the clock, or reuse the one already driving ``dut.clk``."""
    global _clock_task
    if _clock_task is None or _clock_task.done():
        _clock_task = Clock(dut.clk, CLOCK_PERIOD_PS, unit="ps").start(
            start_high=False)
    return _clock_task


def _stop_task(task):
    """Stop a running coroutine, across cocotb's task-API spellings."""
    if task.done():
        return
    for name in ("cancel", "kill"):
        stop = getattr(task, name, None)
        if stop is not None:
            stop()
            return
    raise RuntimeError("cocotb Task exposes neither cancel() nor kill()")


def _attach_agents(tasks):
    """Replace the live MCU-side agents with ``tasks``."""
    global _agents
    for task in _agents:
        _stop_task(task)
    _agents = list(tasks)


class LinkBench:
    """Drives pem_link's top-level ports and models the host MCU.

    The MCU model is driven by the DUT's own ``sclk_rx`` edges rather than by a
    clk-cycle count. That matters in mode 1: a paused byte produces no sample
    strobe, so a bench that counted clk cycles would desynchronise from the
    stream the instant CLK1 held. Reacting to ``sclk_rx`` is also what the real
    MCU slave does.
    """

    def __init__(self, dut, mode=MODE, sclk_sel=SCLK_SEL, miso_dly=MISO_DLY):
        self.dut = dut
        self.mode = mode
        self.sclk_sel = sclk_sel
        self.miso_dly = miso_dly

        #: Whole bytes queued for MISO but not yet started.
        self._miso_bytes = deque()
        #: Bits of the byte currently being shifted out, most significant first.
        self._bit_queue = deque()
        #: True while the byte in flight came from the queue rather than being a
        #: synthesised idle byte.
        self._byte_in_flight = False
        #: Count of queued bytes fully clocked out, for progress assertions.
        self.miso_bytes_sent = 0
        #: Bytes recovered from MOSI by the monitor, in order.
        self.mosi_bytes = []

        #: Description of the most recent bounded wait that expired, for
        #: diagnosing a failure that happened a few steps earlier.
        self.last_timeout = None

        self.clock_task = _ensure_clock(dut)

    # -- configuration ----------------------------------------------------

    @property
    def byte_cycles(self):
        """clk cycles per wire byte at the divider this bench is configured for."""
        return byte_cycles(self.sclk_sel)

    def _drive_config_defaults(self):
        """Drive every cfg_* port.

        None of the cfg_* inputs have reset values in the RTL, so leaving one
        unassigned leaves it at X and the DUT misbehaves in ways that look like
        RTL bugs. ACKs are disabled so that MOSI carries only NACKs and TX
        records, which keeps the NACK observation unambiguous.
        """
        dut = self.dut
        dut.cfg_link_en.value = 0
        dut.cfg_mode.value = self.mode
        dut.cfg_sclk_sel.value = self.sclk_sel
        dut.cfg_miso_dly.value = self.miso_dly
        dut.cfg_tx_batch.value = 1
        dut.cfg_tx_age.value = 0
        dut.cfg_ack_every.value = 0           # ACK_EVERY_DISABLED for every SM
        dut.cfg_ack_timeout.value = 0
        dut.sm_rst.value = 0
        dut.clr_hdr_err.value = 0
        dut.clr_nack.value = 0
        dut.miso.value = 0
        dut.rx_ready.value = 0
        dut.tx_data.value = 0
        dut.tx_valid.value = 0

    # -- reset and link control ------------------------------------------

    async def reset(self):
        """Apply reset and leave the DUT in the state section 4.2 step 1 describes.

        Step 1: "After reset, link_en = 0: both SCLKs are held low, and MOSI is
        0." Step 2 then has the MCU write the configuration *before* setting
        link_en, so this drives the cfg_* inputs and holds cfg_link_en low.

        The settle wait is not an accommodation for anything - the clocks are
        genuinely quiet here, which TIM-04a asserts - it just gives the
        configuration time on the inputs before start_link latches it. MISO sits
        at the spec's idle level 0x00 (section 4.5 rule 1) throughout.
        """
        self._drive_config_defaults()
        self.dut.rst_n.value = 0
        await self.cycles(2)
        self.dut.rst_n.value = 1
        await self.cycles(RESET_QUIET_WINDOW_CYCLES + STOP_MARGIN_CYCLES)

    async def start_link(self):
        """Latch the configuration and start the link.

        Section 4.2 step 3: on the rising edge of ``link_en`` the PEm latches
        mode, sclk_sel and miso_dly, "starts the divider from 0 and starts
        clocking", and both sides count bytes from the first SCLK rising edge.

        The first MISO bit needs care. Section 4.1 states the MCU "changes MISO
        on the CLK1 falling edge" and the PEm samples k clk later - but the
        first byte has no preceding falling edge, and section 4.1 requires for
        the MOSI direction that "bit 7 of the first byte is driven before the
        first rising edge". The owner's answer to the first-sample question
        (plan Q4) applies the same rule to MISO: the start cycle acts as a
        virtual falling edge, so the MCU must drive bit 7 before the first
        rising edge. This bench therefore pre-drives bit 7 before raising
        ``cfg_link_en``, and takes every later bit from a real falling edge.
        """
        self.mosi_bytes = []
        self._miso_bytes.clear()
        self._bit_queue.clear()
        self._byte_in_flight = False
        self.miso_bytes_sent = 0

        self.dut.cfg_mode.value = self.mode
        self.dut.cfg_sclk_sel.value = self.sclk_sel
        self.dut.cfg_miso_dly.value = self.miso_dly

        # Pre-drive bit 7 of the first byte, which is a synthesised idle byte:
        # the first sample lands before any falling edge exists to trigger on.
        self._shift_next_miso_bit()

        _attach_agents([cocotb.start_soon(self._miso_driver()),
                        cocotb.start_soon(self._mosi_monitor())])

        self.dut.cfg_link_en.value = 1
        await self.step()

    async def stop_link(self):
        """Clear cfg_link_en and wait for the stop and flush to complete.

        Section 4.2 step 4: "When link_en is cleared, the byte in flight
        completes, then the clocks stop. All FIFOs are flushed, and every SM's
        link state (E, C, last-reported value, pending flags) is cleared." So
        the wait is bounded by one byte time plus a small margin.
        """
        self.dut.cfg_link_en.value = 0
        await self.cycles(self.byte_cycles + STOP_MARGIN_CYCLES)
        _attach_agents([])

    # -- low-level waiting -----------------------------------------------

    async def step(self):
        """Advance one clk cycle and settle, so a following read is safe.

        Reading a DUT output immediately after ``RisingEdge(clk)`` races the
        non-blocking assignments scheduled on that same edge; the short Timer
        puts the read after them.
        """
        await RisingEdge(self.dut.clk)
        await Timer(SETTLE_PS, unit="ps")

    async def cycles(self, count):
        """Advance ``count`` clk cycles."""
        for _ in range(count):
            await self.step()

    async def measure_sclk_phases(self):
        """Return (high, low) clk-cycle counts for one CLK2 period.

        Counted from a CLK2 rising edge, so the first cycle of the high phase is
        included and the two counts sum to the divider period. CLK2 is used
        rather than CLK1 because section 6 states CLK2 "runs continuously" while
        only CLK1 may be held low, so this is a clean divider measurement in
        either mode.
        """
        limit = SCLK_DIVIDERS[-1] * 2
        await RisingEdge(self.dut.sclk_tx)

        high = 0
        while int(self.dut.sclk_tx.value) == 1:
            high += 1
            assert high <= limit, (
                f"CLK2 high phase ran past {limit} clk cycles; the divider is "
                "not producing a bounded period")
            await self.step()

        low = 0
        while int(self.dut.sclk_tx.value) == 0:
            low += 1
            assert low <= limit, (
                f"CLK2 low phase ran past {limit} clk cycles; the clock stopped "
                "mid-period")
            await self.step()

        return high, low

    async def measure_sclk_period_ps(self):
        """Return one CLK2 period in picoseconds, measured edge to edge.

        Deliberately independent of measure_sclk_phases: that one counts clk
        cycles by stepping the clock, which measures the divider ratio, while
        this one reads the simulated clock between two consecutive CLK2 rising
        edges, which measures absolute time. Together they catch a run whose clk
        is not the frequency it claims - a correct ratio of a wrong clock.
        """
        await RisingEdge(self.dut.sclk_tx)
        start_ps = get_sim_time("ps")
        await RisingEdge(self.dut.sclk_tx)
        return get_sim_time("ps") - start_ps

    async def count_sclk_rising_edges(self, cycles):
        """Count rising edges on CLK1 and CLK2 over ``cycles`` clk cycles.

        This is how a CLK1 pause is observed from the ports. ``clk1_hold`` is
        internal, but section 6 requires CLK2 to run "continuously" while CLK1
        "is either run or held low", so the two edge counts are equal exactly
        when CLK1 never paused, and CLK1 falls behind by one count per paused
        byte. Section 3.4 adds that a pause lasts a whole byte, so a deficit is
        always a multiple of the bits per byte.

        Returns (clk1_edges, clk2_edges).
        """
        rx_edges = tx_edges = 0
        prev_rx = int(self.dut.sclk_rx.value)
        prev_tx = int(self.dut.sclk_tx.value)
        for _ in range(cycles):
            await self.step()
            now_rx = int(self.dut.sclk_rx.value)
            now_tx = int(self.dut.sclk_tx.value)
            rx_edges += (now_rx == 1) and (prev_rx == 0)
            tx_edges += (now_tx == 1) and (prev_tx == 0)
            prev_rx, prev_tx = now_rx, now_tx
        return rx_edges, tx_edges

    async def wait_until(self, predicate, limit_cycles, what):
        """Wait for ``predicate()`` to hold, for at most ``limit_cycles``.

        Returns True if it held, False on expiry. Every wait in this bench is
        bounded this way so that no test can hang: a stalled DUT fails with a
        message naming what was being waited for, rather than running into the
        cocotb timeout with no explanation.
        """
        for _ in range(limit_cycles):
            if predicate():
                return True
            await self.step()
        if not predicate():
            self.last_timeout = what
            return False
        return True

    async def expect_until(self, predicate, limit_cycles, what):
        """``wait_until`` that asserts instead of returning False."""
        ok = await self.wait_until(predicate, limit_cycles, what)
        assert ok, f"timed out after {limit_cycles} clk cycles waiting for {what}"

    # -- MCU model: MISO ---------------------------------------------------

    def queue_bytes(self, data):
        """Append whole bytes to the MISO stream.

        Queueing is byte-granular on purpose. The DUT frames bytes from the
        link-start cycle onward in fixed groups of eight samples, so a record
        whose first bit lands mid-group is misparsed. Driving only whole bytes -
        synthesising idle bytes in the gaps - means anything queued always
        begins on the DUT's byte boundary, no matter when the test queues it.
        """
        self._miso_bytes.extend(data)

    def queue_idle(self, count=1):
        """Append ``count`` idle bytes (0x00) to the MISO stream."""
        self.queue_bytes([IDLE_BYTE] * count)

    def _shift_next_miso_bit(self):
        """Put the next MISO bit on the wire, starting a new byte if needed.

        When nothing is queued an idle byte (0x00) is synthesised, which is what
        the spec says fills the gaps between records. Because the gap filler is
        a whole byte too, byte framing is preserved across it.
        """
        if not self._bit_queue:
            if self._miso_bytes:
                value = self._miso_bytes.popleft()
                self._byte_in_flight = True
            else:
                value = IDLE_BYTE
                self._byte_in_flight = False
            self._bit_queue = deque(bits_msb_first(value))

        self.dut.miso.value = self._bit_queue.popleft()

        if not self._bit_queue and self._byte_in_flight:
            self._byte_in_flight = False
            self.miso_bytes_sent += 1

    async def _miso_driver(self):
        """Drive one MISO bit per CLK1 falling edge, for the life of the link.

        A mode-1 pause holds sclk_rx low for a whole byte, so no falling edge
        arrives and this coroutine simply stalls with the bit already presented -
        which is the correct behaviour, since the bit is sampled whenever CLK1
        resumes.
        """
        while True:
            await FallingEdge(self.dut.sclk_rx)
            self._shift_next_miso_bit()

    @property
    def miso_bytes_pending(self):
        """Queued bytes not yet fully clocked out, the one in flight included."""
        return len(self._miso_bytes) + (1 if self._byte_in_flight else 0)

    async def drain_miso(self, extra_bytes=2):
        """Wait until the queued MISO stream has been clocked out.

        ``extra_bytes`` of slack lets the parser commit the final byte: a byte is
        deserialised over a whole byte time (section 4.1: 8-bit bytes, MSB
        first) and the parser acts on it only once complete, so the effect of
        the last byte appears shortly after its final bit is sampled.

        Returns True if the stream drained. It may legitimately not drain in
        mode 1, where CLK1 pauses until an SM pops, so the caller decides
        whether that is a failure.
        """
        budget = (self.miso_bytes_pending + extra_bytes) * self.byte_cycles
        drained = await self.wait_until(
            lambda: self.miso_bytes_pending == 0, budget,
            "the MISO stream to drain")
        if drained:
            await self.cycles(extra_bytes * self.byte_cycles)
        return drained

    async def send(self, data, extra_bytes=2):
        """Queue bytes on MISO and wait for them to be clocked out."""
        self.queue_bytes(data)
        assert await self.drain_miso(extra_bytes), (
            f"MISO stream did not drain: {self.miso_bytes_pending} bytes left. "
            "In mode 1 this means CLK1 is paused; use drain_miso directly if "
            "that is the behaviour under test.")

    # -- MCU model: MOSI ---------------------------------------------------

    async def _mosi_monitor(self):
        """Recover MOSI bytes by sampling on CLK2 rising edges, MSB first.

        Section 4.1: "MOSI changes on the SCLK falling edge. Bit 7 of the
        first byte is driven before the first rising edge." So sampling on CLK2
        rising edges recovers whole bytes in order from the first edge onward.
        Section 6 adds that CLK2 runs continuously even while CLK1 is paused, so
        this monitor stays byte-aligned in mode 1 too.
        """
        bit_index = 0
        value = 0
        while True:
            await RisingEdge(self.dut.sclk_tx)
            value = ((value << 1) | int(self.dut.mosi.value)) & 0xFF
            bit_index += 1
            if bit_index == BITS_PER_BYTE:
                self.mosi_bytes.append(value)
                bit_index = 0
                value = 0

    def mosi_items(self):
        """MOSI bytes with leading and trailing idle bytes removed."""
        items = list(self.mosi_bytes)
        while items and items[0] == IDLE_BYTE:
            items.pop(0)
        while items and items[-1] == IDLE_BYTE:
            items.pop()
        return items

    def find_nack(self, sm):
        """Return the second byte (E[s]) of the first NACK seen for ``sm``.

        Section 4.6: a NACK is the two-byte item ``0xE0 + s`` followed by
        E[s]. Section 3.4 adds that E[s] is read when TX loads that second
        byte. Returns None if no NACK was seen.
        """
        want = NACK_BYTE_BASE | sm
        for index, value in enumerate(self.mosi_bytes[:-1]):
            if value == want:
                return self.mosi_bytes[index + 1]
        return None

    # -- SM model ----------------------------------------------------------

    async def pop_rx(self, sm, count=1):
        """Pull ``count`` bytes out of RX FIFO[sm], returning them in order.

        Section 4.3: "The SM pulls or pushes one byte per transfer", and
        section 4.6 defines a transfer as ``rx_valid[s] && rx_ready[s]``. So
        rx_ready is a one-cycle pulse that has effect only while the FIFO is
        non-empty.
        """
        popped = []
        for _ in range(count):
            await self.expect_until(
                lambda: self.rx_valid(sm), self.byte_cycles * 2,
                f"rx_valid[{sm}] before popping")
            popped.append(self.rx_data(sm))
            self.dut.rx_ready.value = 1 << sm
            await self.step()
            self.dut.rx_ready.value = 0
            await self.step()
        return popped

    async def pulse_sm_rst(self, sm, cycles=None):
        """Hold sm_rst[sm] high, then release it.

        Section 2.5 defines ``sm_rst`` as level-sensitive, and section 7
        requires it to "stay high for at least one full MISO byte time", which
        is the default used here.
        """
        if cycles is None:
            cycles = self.byte_cycles
        self.dut.sm_rst.value = 1 << sm
        await self.cycles(cycles)
        self.dut.sm_rst.value = 0
        await self.step()

    async def pulse_clr_nack(self, sm):
        """Single-cycle clr_nack[sm] pulse."""
        self.dut.clr_nack.value = 1 << sm
        await self.step()
        self.dut.clr_nack.value = 0
        await self.step()

    async def pulse_clr_hdr_err(self):
        """Single-cycle clr_hdr_err pulse."""
        self.dut.clr_hdr_err.value = 1
        await self.step()
        self.dut.clr_hdr_err.value = 0
        await self.step()

    # -- observation -------------------------------------------------------

    def rx_level(self, sm):
        """RX FIFO[sm] occupancy, 0..FIFO_DEPTH."""
        return slice_signal(self.dut.st_rx_level, sm, LEVEL_SLICE_BITS,
                            "st_rx_level")

    def tx_level(self, sm):
        return slice_signal(self.dut.st_tx_level, sm, LEVEL_SLICE_BITS,
                            "st_tx_level")

    def rx_data(self, sm):
        """Head byte of RX FIFO[sm]. Only defined while rx_valid[sm] is high."""
        return slice_signal(self.dut.rx_data, sm, BYTE_SLICE_BITS, "rx_data")

    def rx_valid(self, sm):
        return slice_signal(self.dut.rx_valid, sm, 1, "rx_valid")

    def nack_count(self, sm):
        return slice_signal(self.dut.st_nack_cnt, sm, BYTE_SLICE_BITS,
                            "st_nack_cnt")

    def hdr_err(self):
        return int(self.dut.st_hdr_err.value)

    def all_rx_levels(self):
        return [self.rx_level(sm) for sm in range(N)]


async def setup(dut, **kwargs):
    """Build a bench, reset the DUT and start the link."""
    bench = LinkBench(dut, **kwargs)
    await bench.reset()
    await bench.start_link()
    return bench


# ---------------------------------------------------------------------------
# TIM: clocking and sampling
# ---------------------------------------------------------------------------


@cocotb.test(timeout_time=timeout_ps(DEFAULT_TIMEOUT_CYCLES), timeout_unit="ps")
async def test_tim01_sclk_divider_period_and_duty(dut):
    """TIM-01: each cfg_sclk_sel gives a 50% duty SCLK at clk / divider.

    Section 2.5 for the divider per select value, and section 4.1: "SCLK = clk /
    divider, 50% duty cycle", with "at /4, SCLK is high for 2 clk and low for 2
    clk".

    Checked in two independent ways. Counting clk cycles verifies the divider
    ratio, which is what this block owns. Measuring elapsed simulated time
    verifies the resulting SCLK frequency against CLK_HZ, which is what the
    board supplies - so a run whose clk is not the frequency it claims cannot
    report a correct divider and pass silently.
    """
    for sel, divider in enumerate(SCLK_DIVIDERS):
        bench = LinkBench(dut, sclk_sel=sel)
        await bench.reset()
        await bench.start_link()

        high, low = await bench.measure_sclk_phases()
        period_ps = await bench.measure_sclk_period_ps()

        assert high + low == divider, (
            f"sel={sel}: period {high + low} clk cycles, expected {divider}")
        assert high == low, (
            f"sel={sel}: duty {high}/{high + low}, expected 50%")

        # The same period in absolute time, which must equal `divider` clk
        # periods. A mismatch means the ratio is right but the clock is not the
        # frequency this run assumes.
        expected_ps = divider * CLOCK_PERIOD_PS
        assert period_ps == expected_ps, (
            f"sel={sel}: SCLK period {period_ps} ps, expected {expected_ps} ps "
            f"({divider} x {CLOCK_PERIOD_PS} ps). Either the divider is wrong or "
            f"clk is not running at the {CLK_HZ} Hz this run assumes.")

        sclk_hz = 1e12 / period_ps
        dut._log.info(
            "sel=%d: SCLK = %.4f MHz (clk %.4f MHz / %d)",
            sel, sclk_hz / 1e6, CLOCK_HZ_MODELLED / 1e6, divider)

        await bench.stop_link()


@cocotb.test(timeout_time=timeout_ps(DEFAULT_TIMEOUT_CYCLES), timeout_unit="ps")
async def test_tim02_miso_sample_delay_sweep(dut):
    """TIM-02: a record is received correctly for every miso_dly k in 1..3.

    The bench drives MISO on CLK1 falling edges and holds each bit for the whole
    period, so the sample point moving by k clk cycles must not change the data.
    A sample taken at the wrong phase would corrupt the header or SEQ and the
    record would not be accepted at all.
    """
    for k in range(MISO_DLY_MIN, MISO_DLY_MAX + 1):
        bench = LinkBench(dut, miso_dly=k)
        await bench.reset()
        await bench.start_link()

        payload = [0xA5, 0x5A, 0xFF, 0x00]
        await bench.send(make_record(sm=0, seq=0, payload=payload))

        assert bench.rx_level(0) == len(payload), (
            f"k={k}: level {bench.rx_level(0)}, expected {len(payload)}")
        assert await bench.pop_rx(0, len(payload)) == payload, (
            f"k={k}: payload corrupted, sample phase is wrong")
        await bench.stop_link()


@cocotb.test(timeout_time=timeout_ps(DEFAULT_TIMEOUT_CYCLES), timeout_unit="ps")
async def test_tim03_miso_dly_zero_behaves_as_one(dut):
    """TIM-03: cfg_miso_dly = 0 samples where k = 1 does.

    Section 2.5, cfg_miso_dly: "Value = k (1-3); 0 is treated as 1".
    """
    payload = [0xC3, 0x3C]
    received = {}
    for k in (0, MISO_DLY_MIN):
        bench = LinkBench(dut, miso_dly=k)
        await bench.reset()
        await bench.start_link()
        await bench.send(make_record(sm=0, seq=0, payload=payload))
        received[k] = await bench.pop_rx(0, len(payload))
        await bench.stop_link()

    assert received[0] == received[MISO_DLY_MIN] == payload, (
        f"k=0 gave {received[0]}, k=1 gave {received[MISO_DLY_MIN]}, "
        f"expected both to be {payload}")


@cocotb.test(timeout_time=timeout_ps(DEFAULT_TIMEOUT_CYCLES), timeout_unit="ps")
async def test_tim04_sclk_runs_only_while_link_enabled(dut):
    """TIM-04: both SCLKs stop low when the link is disabled, and the divider
    restarts cleanly on the next cfg_link_en rise.

    Section 4.2 step 4 for the stop; step 3 ("starts the divider from 0") for
    the restart. The separate requirement that the clocks are already low
    *immediately* after reset is TIM-04a, because this test reaches its subject
    only after LinkBench.reset has waited out the RTL's reset transient.
    """
    bench = LinkBench(dut)
    await bench.reset()

    await bench.start_link()
    await bench.expect_until(
        lambda: int(dut.sclk_tx.value) == 1, bench.byte_cycles,
        "sclk_tx to toggle once the link is enabled")

    await bench.stop_link()
    assert int(dut.sclk_tx.value) == 0, "sclk_tx not parked low after stop"
    assert int(dut.sclk_rx.value) == 0, "sclk_rx not parked low after stop"

    # Restart and confirm the divider restarts cleanly: the first full period
    # after re-enable must match the configured divider, not a partial one.
    await bench.start_link()
    high, low = await bench.measure_sclk_phases()
    expected = SCLK_DIVIDERS[bench.sclk_sel]
    assert high + low == expected, (
        f"period {high + low} clk cycles after re-enable, expected {expected}: "
        "the divider did not restart from zero")
    assert high == low, (
        f"duty {high}/{high + low} after re-enable, expected 50%")


@cocotb.test(timeout_time=timeout_ps(DEFAULT_TIMEOUT_CYCLES), timeout_unit="ps")
async def test_tim04a_both_sclks_held_low_after_reset(dut):
    """TIM-04a: after reset, with the link disabled, both SCLKs are low and
    MOSI is 0.

    Section 4.2 step 1: "After reset, link_en = 0: both SCLKs are held low, and
    MOSI is 0."

    This deliberately does not call LinkBench.reset, which allows a settle time
    before starting. It checks the requirement from the cycle reset is released,
    which is the only way to catch a reset value that lets the divider run
    before it is asked to.
    """
    bench = LinkBench(dut)

    # Drive the configuration inputs but hold the link disabled throughout:
    # section 4.2 step 1 describes exactly this state.
    bench._drive_config_defaults()
    dut.rst_n.value = 0
    await bench.cycles(2)
    dut.rst_n.value = 1

    # One full byte time at the reset divider is long enough for any spurious
    # activity to appear, and short enough to stay a bounded check.
    for cycle in range(RESET_QUIET_WINDOW_CYCLES):
        assert int(dut.sclk_tx.value) == 0, (
            f"sclk_tx went high {cycle} clk after reset release while "
            "cfg_link_en = 0; section 4.2 step 1 requires both SCLKs held low")
        assert int(dut.sclk_rx.value) == 0, (
            f"sclk_rx went high {cycle} clk after reset release while "
            "cfg_link_en = 0; section 4.2 step 1 requires both SCLKs held low")
        assert int(dut.mosi.value) == 0, (
            f"mosi went high {cycle} clk after reset release; section 4.2 "
            "step 1 requires MOSI = 0")
        await bench.step()


# ---------------------------------------------------------------------------
# FRM: framing and the record parser
# ---------------------------------------------------------------------------


@cocotb.test(timeout_time=timeout_ps(DEFAULT_TIMEOUT_CYCLES), timeout_unit="ps")
async def test_frm01_idle_bytes_change_nothing(dut):
    """FRM-01: 0x00 idle bytes produce no FIFO writes and no status change."""
    bench = await setup(dut)
    before = bench.all_rx_levels()

    bench.queue_idle(4)
    assert await bench.drain_miso(), "idle bytes did not clock out"

    assert bench.all_rx_levels() == before, (
        f"idle bytes changed RX levels: {before} -> {bench.all_rx_levels()}")
    assert all(bench.nack_count(sm) == 0 for sm in range(N)), (
        "idle bytes produced a NACK")


@cocotb.test(timeout_time=timeout_ps(SWEEP_TIMEOUT_CYCLES), timeout_unit="ps")
async def test_frm02_header_sweep_every_sm_and_length_code(dut):
    """FRM-02: every valid ss x llll header yields the documented payload length.

    Only ss < N is swept. For ss >= N the skip rule is unimplemented, which
    FRM-05 covers separately.

    Pinned to mode 0: the longer length codes exceed the FIFO depth, and the
    point here is the parser's length handling, not back-pressure. In mode 1
    those records would pause CLK1 instead of dropping, which BUF-03 covers.
    """
    for sm in range(N):
        for code, length in sorted(PAYLOAD_LEN_BY_CODE.items()):
            bench = LinkBench(dut, mode=MODE_PREDICTIVE)
            await bench.reset()
            await bench.start_link()

            payload = [(0x40 + i) & 0xFF for i in range(length)]
            await bench.send(make_record(sm=sm, seq=0, payload=payload, code=code))

            expected_level = min(length, FIFO_DEPTH)
            assert bench.rx_level(sm) == expected_level, (
                f"sm={sm} code={code} (L={length}): level {bench.rx_level(sm)}, "
                f"expected {expected_level}")

            # The first min(L, DEPTH) bytes must arrive in order.
            got = await bench.pop_rx(sm, expected_level)
            assert got == payload[:expected_level], (
                f"sm={sm} code={code}: payload mismatch, got {got}")
            await bench.stop_link()


@cocotb.test(timeout_time=timeout_ps(DEFAULT_TIMEOUT_CYCLES), timeout_unit="ps")
async def test_frm03_reserved_length_code_is_not_accepted(dut):
    """FRM-03: a reserved length code (12..15) is not treated as a header.

    This asserts the observable consequence only. The st_hdr_err increment the
    spec also requires is asserted by
    ``test_frm03_reserved_length_code_increments_hdr_err``.
    """
    bench = await setup(dut)
    before = bench.all_rx_levels()

    for code in range(LENGTH_CODE_RESERVED_MIN, LENGTH_CODE_MAX + 1):
        header = make_header(sm=0, code=code)
        assert not is_header_byte(header), (
            f"reserved code {code} should not form a valid header")
        await bench.send([header])

    assert bench.all_rx_levels() == before, (
        f"a reserved length code produced FIFO writes: {bench.all_rx_levels()}")
    assert all(bench.nack_count(sm) == 0 for sm in range(N)), (
        "a reserved length code produced a NACK")


@cocotb.test(timeout_time=timeout_ps(DEFAULT_TIMEOUT_CYCLES), timeout_unit="ps")
async def test_frm03_reserved_length_code_increments_hdr_err(dut):
    """FRM-03: st_hdr_err counts a reserved length code.

    Section 4.5 rule 1: "a reserved length code (12-15) ... is a format error
    and increments st_hdr_err". Section 2.6 defines the counter.

    Formerly gap register 1, closed by 7581ff5.
    """
    bench = await setup(dut)

    # Positive control: prove the link runs and the stimulus lands, so a
    # st_hdr_err failure below is about the counter and not the bench.
    control = [0xC1, 0xC2]
    await bench.send(make_record(sm=0, seq=0, payload=control))
    assert await bench.pop_rx(0, len(control)) == control, (
        "positive control failed: a valid record was not received, so this "
        "test cannot say anything about st_hdr_err")
    assert bench.hdr_err() == 0, (
        f"st_hdr_err = {bench.hdr_err()} before any bad byte was sent")

    await bench.send([make_header(sm=0, code=LENGTH_CODE_RESERVED_MIN)])
    assert bench.hdr_err() == 1, (
        f"st_hdr_err = {bench.hdr_err()}, expected 1 after one reserved "
        "length code (section 4.5 rule 1)")


@cocotb.test(timeout_time=timeout_ps(DEFAULT_TIMEOUT_CYCLES), timeout_unit="ps")
async def test_frm04_non_header_bytes_are_not_accepted(dut):
    """FRM-04: a non-zero, non-header byte is ignored while waiting for a header.

    Observable consequence only; the counter half is
    ``test_frm04_non_header_byte_increments_hdr_err``.
    """
    bench = await setup(dut)
    before = bench.all_rx_levels()

    # One sample from each non-header region: below the 10xxxxxx prefix and above.
    for value in (0x01, 0x7F, 0xC0, 0xFF):
        assert not is_header_byte(value), f"{value:#04x} is actually a header"
        await bench.send([value])

    assert bench.all_rx_levels() == before, (
        f"a non-header byte produced FIFO writes: {bench.all_rx_levels()}")
    assert all(bench.nack_count(sm) == 0 for sm in range(N)), (
        "a non-header byte produced a NACK")


@cocotb.test(timeout_time=timeout_ps(DEFAULT_TIMEOUT_CYCLES), timeout_unit="ps")
async def test_frm04_non_header_byte_increments_hdr_err(dut):
    """FRM-04: st_hdr_err counts a non-header byte.

    Section 4.5 rule 1: "Any other non-header value ... is a format error and
    increments st_hdr_err". 0x01 is not 0x00, so it is not the idle byte.

    Formerly gap register 1, closed by 7581ff5.
    """
    bench = await setup(dut)

    control = [0xD1, 0xD2]
    await bench.send(make_record(sm=0, seq=0, payload=control))
    assert await bench.pop_rx(0, len(control)) == control, (
        "positive control failed: a valid record was not received, so this "
        "test cannot say anything about st_hdr_err")
    assert bench.hdr_err() == 0, (
        f"st_hdr_err = {bench.hdr_err()} before any bad byte was sent")

    await bench.send([0x01])
    assert bench.hdr_err() == 1, (
        f"st_hdr_err = {bench.hdr_err()}, expected 1 after one non-header "
        "byte (section 4.5 rule 1)")


@cocotb.test(timeout_time=timeout_ps(DEFAULT_TIMEOUT_CYCLES), timeout_unit="ps",
             skip=N >= 4)
async def test_frm05_header_for_absent_sm_is_skipped(dut):
    """FRM-05: a header with ss >= N is skipped by length code.

    Section 4.5 rule 1: "With ss >= N the whole record is skipped using its
    length code", and the format error increments st_hdr_err. Skipped entirely
    at N = 4, where section 4.5 notes ss >= N "cannot occur" because ss is a
    2-bit field.

    Formerly gap register 2, closed by 7581ff5. Before that fix the behaviour
    depended on N: at N = 2 the truncated index wrote the record into another
    SM's FIFO, and at N = 3 Icarus discarded the out-of-range write, so the
    record only *looked* skipped. The st_hdr_err check below is what tells a
    real skip from that accident, so it must stay.
    """
    bench = await setup(dut)
    before = bench.all_rx_levels()

    control = [0xF1, 0xF2]
    await bench.send(make_record(sm=0, seq=0, payload=control))
    assert await bench.pop_rx(0, len(control)) == control, (
        "positive control failed: a valid record for SM 0 was not received, so "
        "this test cannot say anything about absent-SM handling")

    before = bench.all_rx_levels()
    payload = [0x11, 0x22]
    await bench.send(make_record(sm=N, seq=0, payload=payload))

    assert bench.all_rx_levels() == before, (
        f"a record for absent SM {N} reached a FIFO: levels went from "
        f"{before} to {bench.all_rx_levels()}; section 4.5 rule 1 requires "
        "the whole record to be skipped by its length code")
    assert bench.hdr_err() == 1, (
        f"st_hdr_err = {bench.hdr_err()} after one header for absent SM {N}, "
        "expected 1; section 4.5 rule 1 counts it as a format error")

    assert all(bench.nack_count(sm) == 0 for sm in range(N)), (
        "a record for an absent SM produced a NACK")


@cocotb.test(timeout_time=timeout_ps(DEFAULT_TIMEOUT_CYCLES), timeout_unit="ps")
async def test_frm06_payload_bytes_that_look_like_headers(dut):
    """FRM-06: payload bytes in 0x80..0xBF are data, not headers."""
    bench = await setup(dut)

    # Every byte here would be a valid header if the parser misread it as one.
    payload = [make_header(sm=0, code=code) for code in range(4)]
    assert all(is_header_byte(b) for b in payload), "payload is not header-shaped"

    await bench.send(make_record(sm=0, seq=0, payload=payload))

    assert bench.rx_level(0) == len(payload), (
        f"level {bench.rx_level(0)}, expected {len(payload)}: header-shaped "
        "payload bytes were not treated as data")
    assert await bench.pop_rx(0, len(payload)) == payload


@cocotb.test(timeout_time=timeout_ps(DEFAULT_TIMEOUT_CYCLES), timeout_unit="ps")
async def test_frm07_back_to_back_records(dut):
    """FRM-07: two records with no idle byte between them both parse."""
    bench = await setup(dut)

    first = [0x01, 0x02]
    second = [0x03, 0x04]
    stream = (make_record(sm=0, seq=0, payload=first)
              + make_record(sm=0, seq=len(first), payload=second))
    await bench.send(stream)

    expected = first + second
    assert bench.rx_level(0) == len(expected), (
        f"level {bench.rx_level(0)}, expected {len(expected)}")
    assert await bench.pop_rx(0, len(expected)) == expected


# ---------------------------------------------------------------------------
# SEQ: sequence checking and recovery
# ---------------------------------------------------------------------------


@cocotb.test(timeout_time=timeout_ps(DEFAULT_TIMEOUT_CYCLES), timeout_unit="ps")
async def test_seq01_in_order_records_advance_expected_position(dut):
    """SEQ-01: SEQ == E[s] is accepted and E[s] advances one per payload byte."""
    bench = await setup(dut)

    expected = 0
    for payload in ([0xA0, 0xA1], [0xB0, 0xB1, 0xB2]):
        await bench.send(make_record(sm=0, seq=expected, payload=payload))
        got = await bench.pop_rx(0, len(payload))
        assert got == payload, f"seq={expected}: got {got}, expected {payload}"
        expected = (expected + len(payload)) % SEQ_MODULUS

    # A record at the new E[s] is still accepted, which only holds if E[s]
    # advanced by exactly one per accepted byte.
    tail = [0xC0]
    await bench.send(make_record(sm=0, seq=expected, payload=tail))
    assert await bench.pop_rx(0, len(tail)) == tail, (
        f"record at E[s]={expected} was not accepted, so E[s] did not track "
        "the accepted byte count")


@cocotb.test(timeout_time=timeout_ps(DEFAULT_TIMEOUT_CYCLES), timeout_unit="ps")
async def test_seq02_diff_boundary_classes(dut):
    """SEQ-02: each (SEQ - E[s]) mod 256 boundary value lands in its class.

    diff 0           -> accept
    diff 1..127      -> drop the record, one NACK
    diff 128..255    -> drop the record silently
    """
    payload = [0xD0, 0xD1]
    for diff in (0, 1, SEQ_DIFF_AHEAD_MAX, SEQ_DIFF_AHEAD_MAX + 1, SEQ_MODULUS - 1):
        bench = await setup(dut)
        accepted = diff == 0
        expects_nack = 1 <= diff <= SEQ_DIFF_AHEAD_MAX

        await bench.send(make_record(sm=0, seq=diff, payload=payload))

        level = bench.rx_level(0)
        assert level == (len(payload) if accepted else 0), (
            f"diff={diff}: level {level}, expected "
            f"{len(payload) if accepted else 0}")
        assert bench.nack_count(0) == (1 if expects_nack else 0), (
            f"diff={diff}: nack count {bench.nack_count(0)}, expected "
            f"{1 if expects_nack else 0}")
        await bench.stop_link()


@cocotb.test(timeout_time=timeout_ps(DEFAULT_TIMEOUT_CYCLES), timeout_unit="ps")
async def test_seq03_expected_position_wraps_mod_256(dut):
    """SEQ-03: E[s] wraps 255 -> 0, including a gap that straddles the wrap."""
    bench = await setup(dut)

    # Walk E[0] up to just below the wrap using full-depth records.
    chunk = FIFO_DEPTH
    sent = 0
    while sent + chunk <= SEQ_MODULUS - chunk:
        payload = [(sent + i) & 0xFF for i in range(chunk)]
        await bench.send(make_record(sm=0, seq=sent % SEQ_MODULUS, payload=payload))
        assert await bench.pop_rx(0, chunk) == payload, f"mismatch at seq {sent}"
        sent += chunk

    # One more record carries E[0] across the 255 -> 0 boundary.
    payload = [(sent + i) & 0xFF for i in range(chunk)]
    await bench.send(make_record(sm=0, seq=sent % SEQ_MODULUS, payload=payload))
    assert await bench.pop_rx(0, chunk) == payload, "record straddling the wrap"
    sent += chunk

    wrapped = sent % SEQ_MODULUS
    assert wrapped < chunk, f"test did not actually cross the wrap (E={wrapped})"

    # And the stream continues from the wrapped position.
    tail = [0xEE]
    await bench.send(make_record(sm=0, seq=wrapped, payload=tail))
    assert await bench.pop_rx(0, len(tail)) == tail, (
        f"record at wrapped E[0]={wrapped} was rejected")


@cocotb.test(timeout_time=timeout_ps(DEFAULT_TIMEOUT_CYCLES), timeout_unit="ps")
async def test_seq04_gap_drops_record_and_nacks_with_expected_position(dut):
    """SEQ-04: diff in 1..127 drops the whole record and NACKs with E[s].

    Section 4.5 rule 2 for the drop and the NACK; section 4.6 for the NACK
    carrying E[s] as its second byte, which is the only way to observe E[s]
    from the top-level ports.
    """
    bench = await setup(dut)

    # Establish a non-zero E[0] so the NACK payload is distinguishable from 0.
    primer = [0x70, 0x71, 0x72]
    await bench.send(make_record(sm=0, seq=0, payload=primer))
    assert await bench.pop_rx(0, len(primer)) == primer
    expected_pos = len(primer)

    gap_payload = [0x80, 0x81]
    ahead = (expected_pos + 5) % SEQ_MODULUS
    await bench.send(make_record(sm=0, seq=ahead, payload=gap_payload))

    assert bench.rx_level(0) == 0, (
        f"an out-of-order record was written to the FIFO (level "
        f"{bench.rx_level(0)})")
    assert bench.nack_count(0) == 1, (
        f"nack count {bench.nack_count(0)}, expected exactly 1 for one gap")

    # Let the NACK finish shifting out, then read E[s] from its second byte.
    await bench.send([IDLE_BYTE] * RECORD_OVERHEAD_BYTES)
    reported = bench.find_nack(0)
    assert reported is not None, f"no NACK on MOSI; saw {bench.mosi_items()}"
    assert reported == expected_pos, (
        f"NACK reported E[0]={reported}, expected {expected_pos}")


@cocotb.test(timeout_time=timeout_ps(DEFAULT_TIMEOUT_CYCLES), timeout_unit="ps")
async def test_seq05_only_one_nack_per_gap(dut):
    """SEQ-05: while nack_sent[s] is set, further gaps raise no new NACK."""
    bench = await setup(dut)

    for seq in (10, 20, 30):
        await bench.send(make_record(sm=0, seq=seq, payload=[0x01, 0x02]))

    assert bench.nack_count(0) == 1, (
        f"nack count {bench.nack_count(0)} after three gaps, expected 1: the "
        "NACK-once-per-gap latch is not holding")

    # Suppressing the NACK is only half the rule. Section 4.5 rule 2 requires
    # every one of these records to be dropped, and section 4.7 that E[s] stay
    # put so the MCU knows where to resume - without these, RTL that accepted
    # out-of-order data while staying quiet would pass the count assertion.
    assert bench.rx_level(0) == 0, (
        f"level {bench.rx_level(0)} after three out-of-order records, expected "
        "0: a record ahead of E[s] must be dropped, not accepted")
    assert not bench.rx_valid(0), "rx_valid asserted with nothing accepted"
    assert bench.find_nack(0) == 0, (
        f"the NACK reported E[0] = {bench.find_nack(0)}, expected 0: E[s] must "
        "not advance on a dropped record")


@cocotb.test(timeout_time=timeout_ps(DEFAULT_TIMEOUT_CYCLES), timeout_unit="ps")
async def test_seq06_nack_rearms_after_an_accepted_byte(dut):
    """SEQ-06: nack_sent clears on an accepted payload byte, re-arming the NACK."""
    bench = await setup(dut)

    await bench.send(make_record(sm=0, seq=50, payload=[0x01, 0x02]))
    assert bench.nack_count(0) == 1, "first gap did not NACK"

    # Resend from E[0], which is still 0 because nothing was accepted.
    recovery = [0x03, 0x04]
    await bench.send(make_record(sm=0, seq=0, payload=recovery))
    assert await bench.pop_rx(0, len(recovery)) == recovery, "recovery rejected"

    # A new gap must now produce a second NACK.
    await bench.send(make_record(sm=0, seq=99, payload=[0x05, 0x06]))
    assert bench.nack_count(0) == 2, (
        f"nack count {bench.nack_count(0)}, expected 2: the latch did not clear "
        "on the accepted byte")


@cocotb.test(timeout_time=timeout_ps(DEFAULT_TIMEOUT_CYCLES), timeout_unit="ps")
async def test_seq07_retransmission_is_dropped_silently(dut):
    """SEQ-07: diff in 128..255 drops the record with no NACK and no E[s] change."""
    bench = await setup(dut)

    primer = [0x60, 0x61]
    await bench.send(make_record(sm=0, seq=0, payload=primer))
    assert await bench.pop_rx(0, len(primer)) == primer
    expected_pos = len(primer)

    # A SEQ "behind" E[s] is a retransmission of already-accepted bytes.
    behind = (expected_pos - 1) % SEQ_MODULUS
    assert seq_diff(behind, expected_pos) > SEQ_DIFF_AHEAD_MAX, (
        "test vector is not in the retransmission class")
    await bench.send(make_record(sm=0, seq=behind, payload=[0x62, 0x63]))

    assert bench.rx_level(0) == 0, "a retransmission was written to the FIFO"
    assert bench.nack_count(0) == 0, "a retransmission produced a NACK"

    # E[s] is unchanged, so a record at the original position is still accepted.
    resume = [0x64]
    await bench.send(make_record(sm=0, seq=expected_pos, payload=resume))
    assert await bench.pop_rx(0, len(resume)) == resume, (
        f"E[0] moved: record at {expected_pos} was rejected")


@cocotb.test(timeout_time=timeout_ps(DEFAULT_TIMEOUT_CYCLES), timeout_unit="ps",
             skip=N < 2)
async def test_seq09_gap_on_one_sm_does_not_disturb_another(dut):
    """SEQ-09: a gap on SM 0 leaves SM 1's expected position untouched."""
    bench = await setup(dut)

    await bench.send(make_record(sm=0, seq=77, payload=[0x01, 0x02]))
    assert bench.nack_count(0) == 1, "gap on SM 0 did not NACK"

    payload = [0x31, 0x32]
    await bench.send(make_record(sm=1, seq=0, payload=payload))
    assert await bench.pop_rx(1, len(payload)) == payload, (
        "SM 1 rejected a record at its own E[1] = 0 after a gap on SM 0")
    assert bench.nack_count(1) == 0, "SM 1 NACKed because of SM 0's gap"


# ---------------------------------------------------------------------------
# BUF: buffering and back-pressure
# ---------------------------------------------------------------------------


@cocotb.test(timeout_time=timeout_ps(DEFAULT_TIMEOUT_CYCLES), timeout_unit="ps")
async def test_buf02_mode0_drops_overflow_and_nacks(dut):
    """BUF-02: in mode 0 a byte for a full FIFO is dropped with the rest of its
    record, a NACK is raised, and E[s] stops at the first dropped byte."""
    bench = LinkBench(dut, mode=MODE_PREDICTIVE)
    await bench.reset()
    await bench.start_link()

    # One record longer than the FIFO, so the tail must be dropped. The record
    # carries exactly as many payload bytes as its length code declares.
    code, overflow = code_at_least(FIFO_DEPTH + 1)
    payload = [(0x50 + i) & 0xFF for i in range(overflow)]
    await bench.send(make_record(sm=0, seq=0, payload=payload, code=code))

    assert bench.rx_level(0) == FIFO_DEPTH, (
        f"level {bench.rx_level(0)}, expected the FIFO to stop at {FIFO_DEPTH}")
    assert bench.nack_count(0) == 1, (
        f"nack count {bench.nack_count(0)}, expected 1 on overflow")

    got = await bench.pop_rx(0, FIFO_DEPTH)
    assert got == payload[:FIFO_DEPTH], f"accepted bytes wrong: {got}"

    # E[0] stopped at the first dropped byte, so a resend from there is accepted.
    resume = [0x90, 0x91]
    await bench.send(make_record(sm=0, seq=FIFO_DEPTH, payload=resume))
    assert await bench.pop_rx(0, len(resume)) == resume, (
        f"resend from E[0]={FIFO_DEPTH} was rejected, so E[0] did not stop at "
        "the first dropped byte")


@cocotb.test(timeout_time=timeout_ps(DEFAULT_TIMEOUT_CYCLES), timeout_unit="ps")
async def test_buf03_mode1_pauses_clk1_without_data_loss(dut):
    """BUF-03: in mode 1 CLK1 pauses rather than dropping, and the stream
    resumes with no data loss and no NACK once an SM pops.

    Section 6: "no data is dropped for FIFO-full reasons", CLK1 "is either run
    or held low", and CLK2 "runs continuously". The pause itself is not a port,
    so the observable form of that requirement is sclk_rx held low while
    sclk_tx keeps toggling.
    """
    bench = LinkBench(dut, mode=MODE_PULL)
    await bench.reset()
    await bench.start_link()

    code, overflow = code_at_least(FIFO_DEPTH + 1)
    payload = [(0x30 + i) & 0xFF for i in range(overflow)]
    bench.queue_bytes(make_record(sm=0, seq=0, payload=payload, code=code))

    # The stream must stall with the FIFO full: mode 1 pauses instead of dropping.
    await bench.expect_until(
        lambda: bench.rx_level(0) == FIFO_DEPTH,
        (overflow + RECORD_OVERHEAD_BYTES * 2) * bench.byte_cycles,
        f"RX FIFO 0 to fill to {FIFO_DEPTH}")

    assert not await bench.wait_until(
        lambda: bench.miso_bytes_pending == 0, bench.byte_cycles * 2,
        "the stream to keep running"), (
        "mode 1 did not pause: the whole record was clocked in even though the "
        "FIFO filled")

    # CLK1 is held low while CLK2 keeps running.
    assert int(dut.sclk_rx.value) == 0, "sclk_rx is not held low during the pause"
    await bench.expect_until(
        lambda: int(dut.sclk_tx.value) == 1, bench.byte_cycles,
        "sclk_tx to keep toggling through the CLK1 pause")

    assert bench.nack_count(0) == 0, (
        f"mode 1 raised a NACK ({bench.nack_count(0)}); it should pause instead")

    # Popping releases the pause and the rest of the record arrives intact.
    first = await bench.pop_rx(0, FIFO_DEPTH)
    assert await bench.drain_miso(), "CLK1 did not resume after the FIFO drained"
    rest = await bench.pop_rx(0, overflow - FIFO_DEPTH)

    assert first + rest == payload, (
        f"data lost across the pause: got {first + rest}, expected {payload}")
    assert bench.nack_count(0) == 0, "a NACK appeared after the pause released"


@cocotb.test(timeout_time=timeout_ps(DEFAULT_TIMEOUT_CYCLES), timeout_unit="ps")
async def test_buf04_mode1_does_not_pause_below_threshold(dut):
    """BUF-04: mode 1 does not pause while the FIFO has headroom.

    Section 3.4 states the prediction rule - hold when the FIFO level, plus 1
    if byte n is itself written, is >= 8 - and bounds it with "a pause requires
    at least 7 bytes in the FIFO". Section 6 adds that "headers, SEQ bytes and
    idle bytes never cause a pause", and that a record exactly filling the FIFO
    to 8 bytes pauses CLK1 only "before the next payload byte". A record whose
    payload ends at exactly 8 has no next payload byte, so it must clock
    straight through.
    """
    bench = LinkBench(dut, mode=MODE_PULL)
    await bench.reset()
    await bench.start_link()

    payload = [(0x20 + i) & 0xFF for i in range(FIFO_DEPTH)]
    record = make_record(sm=0, seq=0, payload=payload)
    bench.queue_bytes(record)

    # Watch both clocks for the whole record. A pause is only visible as CLK1
    # losing rising edges against CLK2, so counting them is the check; the data
    # assertions below cannot see a pause at all, because mode 1 loses no data
    # whether it pauses or not.
    span = (len(record) + 1) * bench.byte_cycles
    clk1_edges, clk2_edges = await bench.count_sclk_rising_edges(span)

    assert clk1_edges == clk2_edges, (
        f"CLK1 paused during a record that only fills the FIFO to "
        f"{FIFO_DEPTH}: {clk1_edges} CLK1 edges vs {clk2_edges} CLK2 edges, a "
        f"deficit of {clk2_edges - clk1_edges} bits "
        f"({(clk2_edges - clk1_edges) / BITS_PER_BYTE:.2f} byte times). Section "
        "6 pauses only before a *next* payload byte, and an exact fill has none")

    assert await bench.drain_miso(), "the record did not clock out"
    assert bench.rx_level(0) == FIFO_DEPTH, (
        f"level {bench.rx_level(0)}, expected an exact fill of {FIFO_DEPTH}")
    assert await bench.pop_rx(0, FIFO_DEPTH) == payload, "payload corrupted"
    assert bench.nack_count(0) == 0, "an exact fill produced a NACK"


@cocotb.test(timeout_time=timeout_ps(DEFAULT_TIMEOUT_CYCLES), timeout_unit="ps")
async def test_buf05_pop_on_empty_fifo_is_ignored(dut):
    """BUF-05: rx_ready while the FIFO is empty does nothing."""
    bench = await setup(dut)

    assert bench.rx_valid(0) == 0, "FIFO 0 is not empty at the start"
    dut.rx_ready.value = (1 << N) - 1
    await bench.cycles(BITS_PER_BYTE)
    dut.rx_ready.value = 0
    await bench.step()

    assert bench.all_rx_levels() == [0] * N, (
        f"popping an empty FIFO changed levels: {bench.all_rx_levels()}")

    # The FIFO still works afterwards.
    payload = [0x77]
    await bench.send(make_record(sm=0, seq=0, payload=payload))
    assert await bench.pop_rx(0, len(payload)) == payload


@cocotb.test(timeout_time=timeout_ps(DEFAULT_TIMEOUT_CYCLES), timeout_unit="ps",
             skip=N < 2)
async def test_buf06_fifo_order_preserved_across_sms(dut):
    """BUF-06: interleaved records keep per-SM order and do not cross over."""
    bench = await setup(dut)

    payloads = {sm: [(0x10 * (sm + 1) + i) & 0xFF for i in range(2)]
                for sm in range(N)}
    stream = []
    for sm in range(N):
        stream += make_record(sm=sm, seq=0, payload=payloads[sm])
    await bench.send(stream)

    for sm in range(N):
        assert bench.rx_level(sm) == len(payloads[sm]), (
            f"sm={sm}: level {bench.rx_level(sm)}, expected {len(payloads[sm])}")
        got = await bench.pop_rx(sm, len(payloads[sm]))
        assert got == payloads[sm], f"sm={sm}: got {got}, expected {payloads[sm]}"


# ---------------------------------------------------------------------------
# CFG: configuration latching
# ---------------------------------------------------------------------------


@cocotb.test(timeout_time=timeout_ps(DEFAULT_TIMEOUT_CYCLES), timeout_unit="ps")
async def test_cfg01_config_changes_mid_run_are_ignored(dut):
    """CFG-01: writing cfg_sclk_sel while the link runs has no effect.

    Section 2.5: cfg_mode, cfg_sclk_sel and cfg_miso_dly "change bit timing,
    so they are latched on the rising edge of link_en", and for cfg_sclk_sel
    specifically "changes while running are ignored".

    The starting mode is pinned rather than taken from the MODE environment
    variable, because the mode check below asks for the *other* mode mid-run and
    then looks for mode-0 behaviour. Inheriting the default made this test fail
    under MODE=1, where pausing is correct and the leak it looks for is
    indistinguishable from compliance.
    """
    bench = LinkBench(dut, sclk_sel=0, mode=MODE_PREDICTIVE)
    await bench.reset()
    await bench.start_link()

    running_divider = SCLK_DIVIDERS[bench.sclk_sel]

    # Ask for a different value of all three latched fields while running.
    dut.cfg_sclk_sel.value = len(SCLK_DIVIDERS) - 1
    dut.cfg_miso_dly.value = MISO_DLY_MAX
    dut.cfg_mode.value = MODE_PULL
    await bench.cycles(running_divider)

    # 1. sclk_sel: the divider must not change.
    high, low = await bench.measure_sclk_phases()
    assert high + low == running_divider, (
        f"period {high + low} clk cycles, expected {running_divider}: the "
        "divider changed while the link was running")

    # 2. miso_dly: sampling must stay where it was, so a record still arrives
    #    intact. A leaked delay shifts the sample point and corrupts the byte.
    payload = [0x5A, 0xA5, 0x3C]
    await bench.send(make_record(sm=0, seq=0, payload=payload))
    assert await bench.pop_rx(0, len(payload)) == payload, (
        "a record was corrupted after cfg_miso_dly changed mid-run: the sample "
        "delay is not latched")

    # 3. mode: the link must still behave as mode 0, which section 5 makes
    #    observable - a full FIFO drops and NACKs, where mode 1 would pause
    #    CLK1 and lose nothing. This is the only one of the three whose leak
    #    changes behaviour rather than timing.
    code, overflow = code_at_least(FIFO_DEPTH + 1)
    over = [(0x60 + i) & 0xFF for i in range(overflow)]
    await bench.send(make_record(sm=0, seq=len(payload), payload=over, code=code))

    assert bench.nack_count(0) == 1, (
        f"nack count {bench.nack_count(0)}, expected 1: an overflowing record "
        "must drop and NACK in mode 0. If the link paused instead, cfg_mode "
        "leaked through while running")
    assert bench.rx_level(0) == FIFO_DEPTH, (
        f"level {bench.rx_level(0)}, expected {FIFO_DEPTH}")


@cocotb.test(timeout_time=timeout_ps(DEFAULT_TIMEOUT_CYCLES), timeout_unit="ps")
async def test_cfg04_new_config_takes_effect_on_next_enable(dut):
    """CFG-04: a configuration written while disabled is latched on the next rise."""
    slow_sel = len(SCLK_DIVIDERS) - 1
    bench = LinkBench(dut, sclk_sel=0)
    await bench.reset()
    await bench.start_link()
    await bench.stop_link()

    # Reconfigure while the link is down, then restart.
    bench.sclk_sel = slow_sel
    await bench.start_link()

    expected = SCLK_DIVIDERS[slow_sel]
    high, low = await bench.measure_sclk_phases()
    assert high + low == expected, (
        f"period {high + low} clk cycles, expected {expected}: the new "
        "cfg_sclk_sel was not latched on the cfg_link_en rise")
    assert high == low, f"duty {high}/{high + low}, expected 50%"


@cocotb.test(timeout_time=timeout_ps(DEFAULT_TIMEOUT_CYCLES), timeout_unit="ps")
async def test_cfg03_inactive_sm_slices_stay_quiet(dut):
    """CFG-03: only the addressed SM's bus slice moves."""
    bench = await setup(dut)

    payload = [0x01, 0x02]
    await bench.send(make_record(sm=0, seq=0, payload=payload))

    assert bench.rx_level(0) == len(payload), "SM 0 did not receive"
    for sm in range(1, N):
        assert bench.rx_level(sm) == 0, (
            f"SM {sm} level {bench.rx_level(sm)}, expected 0: packed-bus slice "
            "crosstalk")
        assert bench.rx_valid(sm) == 0, f"SM {sm} rx_valid asserted unexpectedly"


# ---------------------------------------------------------------------------
# RST: reset, per-SM reset, and re-alignment
# ---------------------------------------------------------------------------


@cocotb.test(timeout_time=timeout_ps(DEFAULT_TIMEOUT_CYCLES), timeout_unit="ps")
async def test_rst01_link_disable_stops_clocks_and_flushes(dut):
    """RST-01: cfg_link_en falling completes the byte in flight, stops both
    clocks, and flushes the FIFOs and E[s]."""
    bench = await setup(dut)

    payload = [0x01, 0x02, 0x03]
    await bench.send(make_record(sm=0, seq=0, payload=payload))
    assert bench.rx_level(0) == len(payload), "setup record was not received"

    await bench.stop_link()

    assert int(dut.sclk_tx.value) == 0, "sclk_tx not parked low after disable"
    assert int(dut.sclk_rx.value) == 0, "sclk_rx not parked low after disable"
    assert bench.all_rx_levels() == [0] * N, (
        f"FIFOs not flushed on disable: {bench.all_rx_levels()}")

    # E[s] was cleared, so a fresh stream starting at SEQ 0 is accepted.
    await bench.start_link()
    restart = [0x04, 0x05]
    await bench.send(make_record(sm=0, seq=0, payload=restart))
    assert await bench.pop_rx(0, len(restart)) == restart, (
        "a restarted stream at SEQ 0 was rejected, so E[0] was not cleared")


@cocotb.test(timeout_time=timeout_ps(DEFAULT_TIMEOUT_CYCLES), timeout_unit="ps")
async def test_rst02_sm_rst_mid_payload_skips_rest_of_record(dut):
    """RST-02: sm_rst mid-payload skips the remainder silently - no NACK, no
    header error - and the next SEQ starts from 0."""
    bench = await setup(dut)

    payload = [(0xA0 + i) & 0xFF for i in range(FIFO_DEPTH)]
    bench.queue_bytes(make_record(sm=0, seq=0, payload=payload))

    # Interrupt partway through the payload.
    await bench.expect_until(
        lambda: bench.rx_level(0) >= len(payload) // 2,
        (len(payload) + RECORD_OVERHEAD_BYTES * 2) * bench.byte_cycles,
        "the payload to be half received")
    await bench.pulse_sm_rst(0)

    assert await bench.drain_miso(), "the rest of the record was not clocked in"
    assert bench.rx_level(0) == 0, (
        f"level {bench.rx_level(0)}, expected the FIFO to be cleared by sm_rst")
    assert bench.nack_count(0) == 0, "sm_rst produced a NACK"
    assert bench.hdr_err() == 0, (
        "sm_rst incremented st_hdr_err; the skipped remainder must be silent")

    # E[0] is back to 0, so the next record starts the stream afresh.
    fresh = [0x11, 0x12]
    await bench.send(make_record(sm=0, seq=0, payload=fresh))
    assert await bench.pop_rx(0, len(fresh)) == fresh, (
        "a record at SEQ 0 was rejected after sm_rst, so E[0] was not cleared")


@cocotb.test(timeout_time=timeout_ps(SWEEP_TIMEOUT_CYCLES), timeout_unit="ps")
async def test_rst03_sm_rst_at_each_record_position(dut):
    """RST-03: sm_rst at each record position leaves the SM reset and silent.

    The position is expressed as a count of wire bytes to let through before
    pulsing sm_rst, so the sweep covers every phase of the parser FSM.

    The header position is the documented exception. Spec section 7: if the
    reset arrives while the header is still being received, or in the cycle it
    completes, and sm_rst has fallen again before the SEQ byte, "that record is
    not guaranteed to be skipped: it is checked against the cleared E[s] = 0
    like any other record". So at that position either outcome is correct - the
    record is skipped, or it is accepted at the cleared position - and the test
    asserts only what the spec does guarantee everywhere: no NACK, no header
    error, and a usable SM afterwards.
    """
    payload_len = 4

    #: bytes to let through before the pulse -> whether the skip is guaranteed.
    positions = {
        "header": (0, False),
        "seq": (1, True),
        "first payload byte": (RECORD_OVERHEAD_BYTES, True),
        "mid payload": (RECORD_OVERHEAD_BYTES + payload_len // 2, True),
        "last payload byte": (RECORD_OVERHEAD_BYTES + payload_len - 1, True),
    }

    for name, (bytes_before, skip_guaranteed) in positions.items():
        bench = await setup(dut)
        payload = [(0xB0 + i) & 0xFF for i in range(payload_len)]
        bench.queue_bytes(make_record(sm=0, seq=0, payload=payload))

        target = bench.miso_bytes_sent + bytes_before
        await bench.expect_until(
            lambda t=target: bench.miso_bytes_sent >= t,
            (bytes_before + RECORD_OVERHEAD_BYTES * 2) * bench.byte_cycles,
            f"{bytes_before} bytes to be clocked in ({name})")
        await bench.pulse_sm_rst(0)
        assert await bench.drain_miso(), f"{name}: record did not clock out"

        level = bench.rx_level(0)
        if skip_guaranteed:
            assert level == 0, (
                f"{name}: level {level}, expected 0 - sm_rst mid-record must "
                "discard the remainder")
        else:
            assert level in (0, payload_len), (
                f"{name}: level {level}, expected either 0 (skipped) or "
                f"{payload_len} (accepted against the cleared E[s]=0)")

        assert bench.nack_count(0) == 0, f"{name}: sm_rst produced a NACK"
        assert bench.hdr_err() == 0, f"{name}: sm_rst incremented st_hdr_err"

        # Drain whatever was accepted, so the FIFO starts empty below.
        if level:
            await bench.pop_rx(0, level)

        # The SM is usable again from a fresh stream position.
        fresh = [0x21, 0x22]
        await bench.send(make_record(sm=0, seq=level, payload=fresh))
        assert await bench.pop_rx(0, len(fresh)) == fresh, (
            f"{name}: SM 0 did not recover after sm_rst")
        await bench.stop_link()


@cocotb.test(timeout_time=timeout_ps(DEFAULT_TIMEOUT_CYCLES), timeout_unit="ps")
async def test_rst05_realignment_after_byte_slip(dut):
    """RST-05: a link disable/enable cycle recovers a byte-slipped stream.

    A deliberately truncated record leaves the parser mid-record, so the bytes
    that follow are misparsed. Restarting the link must resynchronise it.
    """
    bench = await setup(dut)

    # Claim a long payload but send only part of it: the parser is left waiting.
    long_code = max(PAYLOAD_LEN_BY_CODE)
    truncated = make_record(sm=0, seq=0, payload=[0x01, 0x02], code=long_code)
    await bench.send(truncated)

    # While mis-aligned, a well-formed record is not received correctly.
    await bench.send(make_record(sm=0, seq=0, payload=[0xAA, 0xBB]))
    misaligned_level = bench.rx_level(0)

    # Re-align by cycling the link, which flushes the parser back to WAIT.
    await bench.stop_link()
    assert bench.all_rx_levels() == [0] * N, (
        f"disable did not flush the FIFOs: {bench.all_rx_levels()}")
    await bench.start_link()

    payload = [0xCC, 0xDD]
    await bench.send(make_record(sm=0, seq=0, payload=payload))
    assert await bench.pop_rx(0, len(payload)) == payload, (
        f"stream did not re-align after a restart (level before restart was "
        f"{misaligned_level})")


@cocotb.test(timeout_time=timeout_ps(DEFAULT_TIMEOUT_CYCLES), timeout_unit="ps",
             skip=N < 2)
async def test_rst08_sm_rst_does_not_disturb_another_sm(dut):
    """RST-08: sm_rst on SM 1 leaves SM 0's in-flight record alone."""
    bench = await setup(dut)

    payload = [(0xC0 + i) & 0xFF for i in range(4)]
    bench.queue_bytes(make_record(sm=0, seq=0, payload=payload))

    await bench.expect_until(
        lambda: bench.rx_level(0) >= 1,
        (len(payload) + RECORD_OVERHEAD_BYTES * 2) * bench.byte_cycles,
        "SM 0's record to start arriving")
    await bench.pulse_sm_rst(1)
    assert await bench.drain_miso(), "SM 0's record did not finish"

    assert bench.rx_level(0) == len(payload), (
        f"SM 0 level {bench.rx_level(0)}, expected {len(payload)}: a reset of "
        "SM 1 disturbed SM 0")
    assert await bench.pop_rx(0, len(payload)) == payload, (
        "SM 0's payload was corrupted by sm_rst on SM 1")


@cocotb.test(timeout_time=timeout_ps(DEFAULT_TIMEOUT_CYCLES), timeout_unit="ps")
async def test_rst10_link_disable_mid_record_returns_parser_to_wait(dut):
    """RST-10: cfg_link_en falling mid-record returns the parser to wait-for-header.

    After the restart the very next byte must be read as a header, which is only
    true if the parser did not stay mid-record.
    """
    bench = await setup(dut)

    # Start a long record and cut the link before it completes.
    long_code = max(PAYLOAD_LEN_BY_CODE)
    bench.queue_bytes(make_record(
        sm=0, seq=0, payload=[0x01] * payload_len_for(long_code), code=long_code))
    await bench.expect_until(
        lambda: bench.rx_level(0) >= 1,
        (payload_len_for(long_code) + RECORD_OVERHEAD_BYTES * 2) * bench.byte_cycles,
        "the long record to start arriving")

    await bench.stop_link()
    await bench.start_link()

    payload = [0x33, 0x44]
    await bench.send(make_record(sm=0, seq=0, payload=payload))
    assert bench.rx_level(0) == len(payload), (
        f"level {bench.rx_level(0)}, expected {len(payload)}: the parser did not "
        "return to wait-for-header after a mid-record disable")
    assert await bench.pop_rx(0, len(payload)) == payload


# ---------------------------------------------------------------------------
# STS: status outputs
# ---------------------------------------------------------------------------


@cocotb.test(timeout_time=timeout_ps(DEFAULT_TIMEOUT_CYCLES), timeout_unit="ps")
async def test_sts01_hdr_err_counts_saturates_and_clears(dut):
    """STS-01: st_hdr_err counts, saturates at 255, and clr_hdr_err clears it.

    Section 2.6: st_hdr_err is the "MISO format-error count. Saturates at 255;
    does not wrap." Section 2.5: clr_hdr_err is a "single-cycle pulse; clears
    st_hdr_err."

    A counter that wrapped would read 0 after 256 errors, telling the CSR the
    link is clean at the moment it is worst, so the bench drives it past the
    limit. Formerly gap register 1, closed by 7581ff5.
    """
    bench = await setup(dut)

    control = [0xE1, 0xE2]
    await bench.send(make_record(sm=0, seq=0, payload=control))
    assert await bench.pop_rx(0, len(control)) == control, (
        "positive control failed: a valid record was not received, so this "
        "test cannot say anything about st_hdr_err")
    assert bench.hdr_err() == 0, (
        f"st_hdr_err = {bench.hdr_err()} before any bad byte was sent")

    bad_bytes = 3
    await bench.send([0x01] * bad_bytes)
    assert bench.hdr_err() == bad_bytes, (
        f"st_hdr_err = {bench.hdr_err()}, expected {bad_bytes} after "
        f"{bad_bytes} non-header bytes (section 2.6)")

    # Up to the limit, then four past it: it must stay pinned, not wrap to 0.
    await bench.send([0x01] * (HDR_ERR_COUNT_MAX - bad_bytes))
    assert bench.hdr_err() == HDR_ERR_COUNT_MAX, (
        f"st_hdr_err = {bench.hdr_err()} after {HDR_ERR_COUNT_MAX} non-header "
        f"bytes, expected {HDR_ERR_COUNT_MAX}")
    await bench.send([0x01] * 4)
    assert bench.hdr_err() == HDR_ERR_COUNT_MAX, (
        f"st_hdr_err = {bench.hdr_err()} after 4 further errors at the limit, "
        f"expected it pinned at {HDR_ERR_COUNT_MAX}: section 2.6 saturates and "
        "does not wrap")

    # clr_hdr_err must work from the saturated state (section 2.5).
    await bench.pulse_clr_hdr_err()
    assert bench.hdr_err() == 0, (
        f"st_hdr_err = {bench.hdr_err()} after clr_hdr_err, expected 0")


@cocotb.test(timeout_time=timeout_ps(DEFAULT_TIMEOUT_CYCLES), timeout_unit="ps")
async def test_sts02_rx_level_tracks_occupancy(dut):
    """STS-02: st_rx_level[s] follows RX FIFO[s] occupancy from 0 to DEPTH."""
    bench = await setup(dut)

    assert bench.rx_level(0) == 0, "level is not 0 on an empty FIFO"

    payload = [(0x80 + i) & 0xFF for i in range(FIFO_DEPTH)]
    await bench.send(make_record(sm=0, seq=0, payload=payload))
    assert bench.rx_level(0) == FIFO_DEPTH, (
        f"level {bench.rx_level(0)}, expected a full {FIFO_DEPTH}")

    # Each pop must drop the level by exactly one.
    for remaining in range(FIFO_DEPTH - 1, -1, -1):
        await bench.pop_rx(0, 1)
        assert bench.rx_level(0) == remaining, (
            f"level {bench.rx_level(0)} after a pop, expected {remaining}")

    assert bench.rx_valid(0) == 0, "rx_valid still set on an empty FIFO"


@cocotb.test(timeout_time=timeout_ps(DEFAULT_TIMEOUT_CYCLES), timeout_unit="ps")
async def test_sts_nack_count_clears_on_clr_nack(dut):
    """st_nack_cnt[s] is cleared by clr_nack[s].

    Section 2.5: clr_nack is a "single-cycle pulse per SM; clears
    st_nack_cnt[s]".
    """
    bench = await setup(dut)

    await bench.send(make_record(sm=0, seq=42, payload=[0x01, 0x02]))
    assert bench.nack_count(0) == 1, (
        f"nack count {bench.nack_count(0)}, expected 1 after a gap")

    await bench.pulse_clr_nack(0)
    assert bench.nack_count(0) == 0, (
        f"nack count {bench.nack_count(0)} after clr_nack, expected 0")


# ---------------------------------------------------------------------------
# Mode 1 liveness: the pause must end
#
# Section 6 proves CLK1 pauses (BUF-03). These cases ask the harder question
# the existing suite never asks: does it ever resume? A design that pauses and
# never releases satisfies "no data is dropped" while being useless, so each
# case below pins a documented exit path and bounds the wait.
# ---------------------------------------------------------------------------


async def fill_and_pause(bench, sm=0, seq=0, base=0x40):
    """Drive a record that overfills RX FIFO[sm], leaving CLK1 paused.

    Returns the payload queued. Section 6: "A record that exactly fills the
    FIFO to 8 bytes pauses CLK1 before the next payload byte", so a record one
    byte longer than the FIFO is the shortest that must pause.
    """
    code, length = code_at_least(FIFO_DEPTH + 1)
    payload = [(base + i) & 0xFF for i in range(length)]
    bench.queue_bytes(make_record(sm=sm, seq=seq, payload=payload, code=code))

    await bench.expect_until(
        lambda: bench.rx_level(sm) == FIFO_DEPTH,
        (length + RECORD_OVERHEAD_BYTES * 2) * bench.byte_cycles,
        f"RX FIFO {sm} to fill to {FIFO_DEPTH}")

    # Confirm the pause is actually in force before testing how it ends.
    paused = not await bench.wait_until(
        lambda: bench.miso_bytes_pending == 0, bench.byte_cycles * 2,
        "the stream to keep running")
    assert paused, (
        "no pause to release: the whole record was clocked in despite the FIFO "
        "filling, so this test cannot observe a pause exit")
    return payload


@cocotb.test(timeout_time=timeout_ps(DEFAULT_TIMEOUT_CYCLES), timeout_unit="ps")
async def test_buf08_halted_sm_releases_pause_when_it_resumes(dut):
    """BUF-08: a paused CLK1 restarts once the SM pulls a byte.

    Section 6, Halted SM: "A halted SM stops pulling, its FIFO and link state
    are preserved, and if its RX FIFO fills, CLK1 stays paused indefinitely. To
    recover, either the SM resumes pulling (CLK1 restarts at the next byte
    boundary once the FIFO has space)".

    The bound is the spec's own: "at the next byte boundary", so one byte time
    plus a margin. Anything longer is a hang, not a slow resume.
    """
    bench = LinkBench(dut, mode=MODE_PULL)
    await bench.reset()
    await bench.start_link()

    payload = await fill_and_pause(bench)
    pending_at_pause = bench.miso_bytes_pending

    # The SM resumes: a single pop must be enough to release CLK1.
    first = await bench.pop_rx(0, 1)

    await bench.expect_until(
        lambda: bench.miso_bytes_pending < pending_at_pause,
        bench.byte_cycles * 2,
        "CLK1 to restart at the next byte boundary after the SM pulled a byte")

    # And the rest of the record must arrive intact: section 6 loses no data.
    rest = await bench.pop_rx(0, FIFO_DEPTH)
    assert await bench.drain_miso(), "the stream did not drain after resuming"
    tail = await bench.pop_rx(0, len(payload) - FIFO_DEPTH - 1)

    assert first + rest + tail == payload, (
        f"data lost across the pause: got {first + rest + tail}, "
        f"expected {payload}")
    assert bench.nack_count(0) == 0, (
        "mode 1 raised a NACK; section 6 pauses instead of dropping")


@cocotb.test(timeout_time=timeout_ps(DEFAULT_TIMEOUT_CYCLES), timeout_unit="ps")
async def test_rst06_sm_rst_releases_a_mode1_pause(dut):
    """RST-06: sm_rst during a CLK1 pause releases it and empties the FIFO.

    Section 6, Halted SM: "or the MCU writes sm_rst[s] over UART, which empties
    the FIFO and releases the pause (a half-received record is skipped, see
    Per-SM reset)". Section 7: "In mode 1, a CLK1 pause for that record is
    released, since RX FIFO[s] is now empty."

    So after the reset: the FIFO is empty, the remainder of the record is
    skipped rather than written, no NACK is raised (section 7), and the link is
    usable again.
    """
    bench = LinkBench(dut, mode=MODE_PULL)
    await bench.reset()
    await bench.start_link()

    await fill_and_pause(bench)
    pending_at_pause = bench.miso_bytes_pending

    await bench.pulse_sm_rst(0)

    await bench.expect_until(
        lambda: bench.miso_bytes_pending < pending_at_pause,
        bench.byte_cycles * 3,
        "CLK1 to restart after sm_rst emptied the FIFO")

    assert await bench.drain_miso(), (
        "the remainder of the record did not clock out after sm_rst; the pause "
        "was not released")

    # Section 7: the rest of the record is counted by its length code but
    # discarded, so nothing is written and no NACK is raised.
    assert bench.rx_level(0) == 0, (
        f"level {bench.rx_level(0)} after sm_rst, expected 0: the remainder of "
        "the record must be discarded, not written")
    assert bench.nack_count(0) == 0, (
        f"sm_rst raised a NACK ({bench.nack_count(0)}); section 7 forbids it")
    assert bench.hdr_err() == 0, "sm_rst incremented st_hdr_err"

    # The SM must be usable afterwards, restarting at position 0 (section 7).
    recovery = [0x71, 0x72]
    await bench.send(make_record(sm=0, seq=0, payload=recovery))
    assert await bench.pop_rx(0, len(recovery)) == recovery, (
        "SM 0 did not accept a fresh record at position 0 after sm_rst")


@cocotb.test(timeout_time=timeout_ps(DEFAULT_TIMEOUT_CYCLES), timeout_unit="ps")
async def test_rst07_link_disable_during_a_pause_completes(dut):
    """RST-07: clearing cfg_link_en while CLK1 is paused still stops the link.

    Section 4.2 step 4: "When link_en is cleared, the byte in flight completes,
    then the clocks stop. All FIFOs are flushed". Section 6 holds CLK1 low for
    a whole byte while CLK2 keeps running, so a stop requested during a pause
    has to resolve a byte that is deliberately not being clocked.

    The specification gives no exemption for this case, so the ordinary bound
    applies: one byte time plus the stop walk. A link that cannot stop while
    paused is a hang reachable from a legal CSR write.
    """
    bench = LinkBench(dut, mode=MODE_PULL)
    await bench.reset()
    await bench.start_link()

    await fill_and_pause(bench)

    dut.cfg_link_en.value = 0

    # Section 4.2 step 4 bounds the stop: the byte in flight completes, then the
    # clocks stop. Allow exactly that before judging.
    await bench.cycles(bench.byte_cycles + STOP_MARGIN_CYCLES)

    # "Stopped" cannot be tested as "both pins read low": CLK2's own low phase
    # reads low too, and a paused CLK1 is low the whole time, so that condition
    # holds for half of every period of a perfectly healthy running clock.
    # Absence of any rising edge over two full periods is the real test.
    span = SCLK_DIVIDERS[bench.sclk_sel] * 2
    clk1_edges, clk2_edges = await bench.count_sclk_rising_edges(span)
    assert clk1_edges == 0 and clk2_edges == 0, (
        f"an SCLK was still running {span} clk cycles after cfg_link_en fell "
        f"during a CLK1 pause: {clk1_edges} CLK1 and {clk2_edges} CLK2 rising "
        "edges, expected none. Section 4.2 step 4 requires the clocks to stop")
    assert int(dut.sclk_tx.value) == 0 and int(dut.sclk_rx.value) == 0, (
        "an SCLK is parked high after the link was disabled; section 4.2 step 1 "
        "and step 4 both require them low")

    # Section 4.2 step 4: all FIFOs are flushed by the stop.
    assert bench.all_rx_levels() == [0] * N, (
        f"levels {bench.all_rx_levels()} after the stop, expected all zero: "
        "section 4.2 step 4 flushes all FIFOs")

    # And the link must restart cleanly (section 4.2 step 4 re-entry).
    await bench.start_link()
    recovery = [0x81, 0x82]
    await bench.send(make_record(sm=0, seq=0, payload=recovery))
    assert await bench.pop_rx(0, len(recovery)) == recovery, (
        "the link did not work after being stopped during a pause")


@cocotb.test(timeout_time=timeout_ps(DEFAULT_TIMEOUT_CYCLES), timeout_unit="ps")
async def test_buf09_idle_bytes_never_pause_clk1(dut):
    """BUF-09: a full RX FIFO does not pause CLK1 for idle bytes.

    Section 6, pause rule: "Headers, SEQ bytes and idle bytes never cause a
    pause". Section 3.4 gives the reason: clk1_hold is set only when byte n+1
    "will be a payload byte written to RX FIFO[s]", and an idle byte is not.

    So with RX FIFO 0 full to 8 and only idle bytes on the wire, CLK1 must keep
    running. A conservative implementation that holds CLK1 whenever the FIFO is
    full - ignoring what the next byte actually is - would starve the link.
    """
    bench = LinkBench(dut, mode=MODE_PULL)
    await bench.reset()
    await bench.start_link()

    payload = [(0x90 + i) & 0xFF for i in range(FIFO_DEPTH)]
    await bench.send(make_record(sm=0, seq=0, payload=payload))
    assert bench.rx_level(0) == FIFO_DEPTH, (
        f"level {bench.rx_level(0)}, expected a full FIFO of {FIFO_DEPTH} "
        "before testing idle bytes")

    # Idle bytes only, with the FIFO still full: CLK1 must not lose an edge.
    idle_bytes = 4
    bench.queue_idle(idle_bytes)
    span = (idle_bytes + 1) * bench.byte_cycles
    clk1_edges, clk2_edges = await bench.count_sclk_rising_edges(span)

    assert clk1_edges == clk2_edges, (
        f"CLK1 paused while only idle bytes were on the wire and RX FIFO 0 was "
        f"full: {clk1_edges} CLK1 edges vs {clk2_edges} CLK2 edges, a deficit "
        f"of {clk2_edges - clk1_edges} bits. Section 6: idle bytes never cause "
        "a pause")
    assert bench.rx_level(0) == FIFO_DEPTH, (
        f"level changed to {bench.rx_level(0)}: idle bytes must not be written")


@cocotb.test(timeout_time=timeout_ps(DEFAULT_TIMEOUT_CYCLES), timeout_unit="ps")
async def test_buf10_no_pause_below_the_starvation_bound(dut):
    """BUF-10: CLK1 does not pause while the FIFO holds fewer than 7 bytes.

    Section 3.4, Conservative pauses: "a pause requires at least 7 bytes in the
    FIFO, so the SM is never starved." That is the bound the prediction rule is
    designed to guarantee, and it is what makes a conservative pause harmless.

    This drives records that keep the level at or below PAUSE_MIN_LEVEL - 1 and
    requires CLK1 to run throughout. A prediction that paused earlier would
    still lose no data, so only the clock counts can detect it.
    """
    bench = LinkBench(dut, mode=MODE_PULL)
    await bench.reset()
    await bench.start_link()

    ceiling = PAUSE_MIN_LEVEL - 1          # 6 bytes with an 8-deep FIFO
    chunk = 3
    assert chunk <= ceiling, "test would exceed the level it means to stay under"

    seq = 0
    for _ in range(4):
        payload = [(0xA0 + seq + i) & 0xFF for i in range(chunk)]
        record = make_record(sm=0, seq=seq, payload=payload)
        bench.queue_bytes(record)

        span = (len(record) + 1) * bench.byte_cycles
        clk1_edges, clk2_edges = await bench.count_sclk_rising_edges(span)
        assert clk1_edges == clk2_edges, (
            f"CLK1 paused with only {bench.rx_level(0)} bytes in RX FIFO 0: "
            f"{clk1_edges} CLK1 edges vs {clk2_edges} CLK2 edges. Section 3.4 "
            f"guarantees a pause requires at least {PAUSE_MIN_LEVEL} bytes")

        assert await bench.drain_miso(), "the record did not clock out"
        assert bench.rx_level(0) <= ceiling, (
            f"level {bench.rx_level(0)} exceeded the {ceiling} this test holds "
            "to; the test, not the DUT, is at fault")

        got = await bench.pop_rx(0, chunk)
        assert got == payload, f"payload corrupted: got {got}, expected {payload}"
        seq = (seq + chunk) % SEQ_MODULUS

    assert bench.nack_count(0) == 0, "a NACK appeared with the FIFO never full"


# ---------------------------------------------------------------------------
# Further specification clauses with no previous test
# ---------------------------------------------------------------------------


@cocotb.test(timeout_time=timeout_ps(DEFAULT_TIMEOUT_CYCLES), timeout_unit="ps")
async def test_cfg05_link_en_reasserted_before_the_stop_completes(dut):
    """CFG-05: re-enabling during a stop finishes the stop, then restarts.

    Section 4.2 step 4: "link_en is level-sensitive: if it is set again before
    the stop completes, the PEm first finishes the stop and flush, then
    restarts and latches the configuration at that point."

    Two requirements follow. The flush must still happen, so a FIFO holding
    data before the toggle must be empty afterwards. And the configuration
    latched is the one present at the restart, not at the original enable - so
    a divider written during the toggle must take effect.
    """
    bench = LinkBench(dut, sclk_sel=0)
    await bench.reset()
    await bench.start_link()

    # Leave data in RX FIFO 0 so the flush is observable.
    payload = [0xB1, 0xB2, 0xB3]
    await bench.send(make_record(sm=0, seq=0, payload=payload))
    assert bench.rx_level(0) == len(payload), (
        f"level {bench.rx_level(0)}, expected {len(payload)} before the toggle")

    # Drop and immediately re-raise, well inside one byte time, while asking
    # for a different divider.
    new_sel = len(SCLK_DIVIDERS) - 1
    dut.cfg_link_en.value = 0
    await bench.cycles(2)
    dut.cfg_sclk_sel.value = new_sel
    dut.cfg_link_en.value = 1

    # The flush is the observable half of "first finishes the stop and flush".
    # It cannot be checked against a clock-restart proxy: with link_en low for
    # only two cycles the clocks never visibly stop, so any "has it restarted?"
    # predicate is already true and awaits nothing. Wait on the flush itself,
    # bounded by the stop time section 4.2 step 4 allows.
    flushed = await bench.wait_until(
        lambda: bench.all_rx_levels() == [0] * N,
        bench.byte_cycles * 2 + STOP_MARGIN_CYCLES,
        "the stop to flush every FIFO before the link restarts")
    assert flushed, (
        f"levels {bench.all_rx_levels()} after re-asserting cfg_link_en during "
        "the stop, expected all zero: section 4.2 step 4 requires the PEm to "
        "finish the stop and flush before it restarts")

    # The configuration present at the restart is the one that takes effect.
    bench.sclk_sel = new_sel
    high, low = await bench.measure_sclk_phases()
    expected = SCLK_DIVIDERS[new_sel]
    assert high + low == expected, (
        f"period {high + low} clk cycles, expected {expected}: the restart did "
        "not latch the configuration present when it restarted")


@cocotb.test(timeout_time=timeout_ps(DEFAULT_TIMEOUT_CYCLES), timeout_unit="ps")
async def test_frm08_header_followed_by_idle_is_a_zero_record(dut):
    """FRM-08: a header followed by idle bytes parses as SEQ 0 + zero payload.

    Section 8: "The PEm cannot tell idle 0x00 bytes from a real SEQ and
    payload, so a header followed by idle bytes is read as a record with SEQ 0
    and an all-zero payload, which is accepted whenever E[s] = 0."

    This is stated as a consequence the firmware must avoid, which makes it a
    requirement on the parser: with E[0] = 0 the zero payload is accepted, not
    discarded, and not a format error. Verifying it pins the parser's behaviour
    on a stream the MCU can legitimately produce mid-write.
    """
    bench = await setup(dut)

    code = 0                                    # section 4.4: code 0 -> 1 byte
    length = PAYLOAD_LEN_BY_CODE[code]

    # Header, then only idle bytes where SEQ and payload would be.
    bench.queue_bytes([make_header(sm=0, code=code)])
    bench.queue_idle(1 + length)
    assert await bench.drain_miso(), "the stream did not clock out"

    assert bench.rx_level(0) == length, (
        f"level {bench.rx_level(0)}, expected {length}: with E[0] = 0 a header "
        "followed by idle bytes is an accepted record of zeros (section 8)")
    assert await bench.pop_rx(0, length) == [IDLE_BYTE] * length, (
        "the accepted payload was not all zero")
    assert bench.nack_count(0) == 0, (
        "a zero record accepted at E[0] = 0 produced a NACK")
    assert bench.hdr_err() == 0, (
        f"st_hdr_err = {bench.hdr_err()}: a valid header followed by idle bytes "
        "is a well-formed record, not a format error")


@cocotb.test(timeout_time=timeout_ps(DEFAULT_TIMEOUT_CYCLES), timeout_unit="ps")
async def test_sts03_rx_valid_tracks_the_level(dut):
    """STS-03: rx_valid[s] is high exactly when st_rx_level[s] is non-zero.

    Section 2.6: st_rx_level is "RX FIFO[s] occupancy, 0-8 bytes. Empty and
    full are derived from it." Section 2.4 makes rx_valid the head-byte-valid
    handshake, so the two must agree at every occupancy - otherwise an SM could
    pull from an empty FIFO, or stall with data waiting.

    Checked at every level from 0 up to DEPTH and back down.
    """
    bench = await setup(dut)

    def check(where):
        for sm in range(N):
            level = bench.rx_level(sm)
            valid = bool(bench.rx_valid(sm))
            assert valid == (level > 0), (
                f"{where}: SM {sm} has level {level} but rx_valid = "
                f"{int(valid)}; section 2.6 derives empty from the level")

    check("after reset")

    payload = [(0xC0 + i) & 0xFF for i in range(FIFO_DEPTH)]
    for i in range(FIFO_DEPTH):
        await bench.send(make_record(sm=0, seq=i, payload=[payload[i]]))
        assert bench.rx_level(0) == i + 1, (
            f"level {bench.rx_level(0)} after {i + 1} bytes")
        check(f"filling, level {i + 1}")

    for i in range(FIFO_DEPTH):
        await bench.pop_rx(0, 1)
        check(f"draining, level {FIFO_DEPTH - i - 1}")

    assert bench.rx_level(0) == 0, "FIFO 0 did not empty"
    assert not bench.rx_valid(0), "rx_valid still high with an empty FIFO"


# ---------------------------------------------------------------------------
# Deep interaction chains
#
# Everything above drives one behaviour at a time. These cases chain several
# documented behaviours so that state left by one must be correct for the next
# to work: partial overlaps against an advanced E[s], the exact position of a
# mid-record drop, the NACK latch surviving a flush, and the mode-1 prediction
# meeting a record it then discards. A single-behaviour test cannot see an
# error in how two of them compose.
# ---------------------------------------------------------------------------


@cocotb.test(timeout_time=timeout_ps(DEFAULT_TIMEOUT_CYCLES), timeout_unit="ps")
async def test_seq08_partial_overlap_is_dropped_whole(dut):
    """SEQ-08: a record that partly overlaps accepted bytes is dropped entirely.

    Section 4.5 rule 2: "diff = 128-255 - retransmission of bytes already
    accepted: drop the whole record silently." Section 4.7: "Records that
    overlap already accepted bytes are dropped silently, so the stream
    resynchronizes on the first record whose SEQ equals E[s]."

    The hard case is a *partial* overlap: with E[0] = 4, a record at SEQ 2
    carrying 4 bytes covers positions 2-5, of which 2 and 3 are already
    accepted and 4 and 5 are new. "Drop the whole record" and "resynchronizes
    on the first record whose SEQ equals E[s]" both require all four to be
    discarded. An implementation that salvaged the non-overlapping tail would
    write positions 4 and 5 and still look locally sensible, so this is the
    case that separates the specified behaviour from a plausible alternative.
    """
    bench = await setup(dut)

    first = [0x11, 0x12, 0x13, 0x14]
    await bench.send(make_record(sm=0, seq=0, payload=first))
    assert bench.rx_level(0) == len(first), (
        f"level {bench.rx_level(0)}, expected {len(first)} before the overlap")

    # E[0] is now 4. SEQ 2 gives diff = (2 - 4) mod 256 = 254, a retransmission.
    overlap = [0x21, 0x22, 0x23, 0x24]
    assert seq_diff(2, len(first)) > SEQ_DIFF_AHEAD_MAX, (
        "the test's own arithmetic is wrong: SEQ 2 against E[0]=4 must classify "
        "as a retransmission")
    await bench.send(make_record(sm=0, seq=2, payload=overlap))

    assert bench.rx_level(0) == len(first), (
        f"level {bench.rx_level(0)}, expected {len(first)}: a partly "
        "overlapping record must be dropped whole, not salvaged from the first "
        "byte past E[s]")
    assert bench.nack_count(0) == 0, (
        "a retransmission raised a NACK; section 4.5 rule 2 drops it silently")

    # The stream must resynchronize on the record whose SEQ equals E[s].
    resync = [0x31, 0x32]
    await bench.send(make_record(sm=0, seq=len(first), payload=resync))
    got = await bench.pop_rx(0, len(first) + len(resync))
    assert got == first + resync, (
        f"stream contents {got}, expected {first + resync}: the overlap leaked "
        "bytes into the FIFO")


@cocotb.test(timeout_time=timeout_ps(DEFAULT_TIMEOUT_CYCLES), timeout_unit="ps")
async def test_seq10_drop_position_is_exact_mid_record(dut):
    """SEQ-10: after a mode-0 overflow, E[s] is the first dropped position.

    Section 5: "if RX FIFO[s] is full when a payload byte of an accepted record
    arrives, that byte and the rest of the record are dropped ... E[s] stays at
    the first dropped byte, so the NACK tells the MCU exactly where to resume."

    Checked where the arithmetic can actually be wrong: the FIFO starts
    part-full, so the drop happens in the middle of a long record and the
    reported position is neither the record's start nor a round number. With 3
    bytes already held, a 12-byte record at SEQ 3 has 5 bytes accepted
    (filling 8) and the 6th dropped, so E[0] must be 3 + 5 = 8.

    An off-by-one here is silent but corrupting: the MCU resumes at the wrong
    offset and every later record is rejected as an overlap or a gap.
    """
    bench = LinkBench(dut, mode=MODE_PREDICTIVE)
    await bench.reset()
    await bench.start_link()

    prefill = [0x41, 0x42, 0x43]
    await bench.send(make_record(sm=0, seq=0, payload=prefill))
    assert bench.rx_level(0) == len(prefill), "prefill did not land"

    headroom = FIFO_DEPTH - len(prefill)              # 5 bytes
    code, length = code_at_least(FIFO_DEPTH + 1)      # 12-byte payload
    assert length > headroom, "the record must outlast the headroom"
    big = [(0x50 + i) & 0xFF for i in range(length)]
    await bench.send(make_record(sm=0, seq=len(prefill), payload=big, code=code))

    # Section 5: exactly the bytes that fit are accepted.
    assert bench.rx_level(0) == FIFO_DEPTH, (
        f"level {bench.rx_level(0)}, expected {FIFO_DEPTH}: the record should "
        f"fill the FIFO with {headroom} bytes before the drop")

    expected_position = len(prefill) + headroom       # 8
    reported = bench.find_nack(0)
    assert reported is not None, (
        "no NACK was sent after a mode-0 overflow; section 5 requires one")
    assert reported == expected_position, (
        f"the NACK reported E[0] = {reported}, expected {expected_position}: "
        f"{len(prefill)} bytes were already held and {headroom} more fit, so "
        "the first dropped byte is at that position")

    # The MCU resumes exactly there, and the data must be contiguous.
    popped = await bench.pop_rx(0, FIFO_DEPTH)
    assert popped == (prefill + big)[:FIFO_DEPTH], (
        f"FIFO contents {popped} are not the first {FIFO_DEPTH} stream bytes")

    resume = big[headroom:headroom + 2]
    await bench.send(make_record(sm=0, seq=expected_position, payload=resume))
    assert await bench.pop_rx(0, len(resume)) == resume, (
        f"a record resent at the reported position {expected_position} was not "
        "accepted, so the position was wrong")


@cocotb.test(timeout_time=timeout_ps(DEFAULT_TIMEOUT_CYCLES), timeout_unit="ps")
async def test_seq11_nack_rearms_after_an_overflow_drop(dut):
    """SEQ-11: nack_sent set by an overflow clears on the next accepted byte.

    Section 4.7: nack_sent "is set together with NACK pending and cleared each
    time a payload byte is accepted for that SM", and section 5 sets it on a
    FIFO-full drop as well as on a sequence gap.

    So the latch must behave identically whichever event set it. This chains
    the overflow path into the re-arm path: overflow -> NACK -> drain -> accept
    -> gap -> a second NACK. If the latch were only cleared on the gap path, the
    second NACK would never be sent and the link would wedge after one overflow.
    """
    bench = LinkBench(dut, mode=MODE_PREDICTIVE)
    await bench.reset()
    await bench.start_link()

    code, length = code_at_least(FIFO_DEPTH + 1)
    big = [(0x60 + i) & 0xFF for i in range(length)]
    await bench.send(make_record(sm=0, seq=0, payload=big, code=code))
    assert bench.nack_count(0) == 1, (
        f"nack count {bench.nack_count(0)}, expected 1 after an overflow drop")

    # Drain so there is room, then feed the position the NACK asked for.
    await bench.pop_rx(0, FIFO_DEPTH)
    resume = [0x71, 0x72]
    await bench.send(make_record(sm=0, seq=FIFO_DEPTH, payload=resume))
    assert await bench.pop_rx(0, len(resume)) == resume, (
        "the resumed record was not accepted, so nack_sent cannot be re-armed")

    # An accepted byte must have cleared the latch, so a fresh gap NACKs again.
    gap_seq = (FIFO_DEPTH + len(resume) + 40) % SEQ_MODULUS
    await bench.send(make_record(sm=0, seq=gap_seq, payload=[0x81, 0x82]))
    assert bench.nack_count(0) == 2, (
        f"nack count {bench.nack_count(0)}, expected 2: nack_sent did not clear "
        "on the accepted byte, so the gap after an overflow raised no NACK")


@cocotb.test(timeout_time=timeout_ps(DEFAULT_TIMEOUT_CYCLES), timeout_unit="ps")
async def test_rst11_link_stop_clears_the_nack_latch(dut):
    """RST-11: a link stop clears nack_sent, so the next gap NACKs again.

    Section 4.2 step 4: "All FIFOs are flushed, and every SM's link state (E,
    C, last-reported value, pending flags) is cleared." nack_sent is one of
    those pending flags (section 4.7 names it as the per-SM latch).

    The chain matters: raise a gap NACK, stop, restart, then raise another gap.
    If the stop left nack_sent set, the second gap raises no NACK and the MCU
    is never told to resend - a silent wedge that only shows up after a
    re-alignment, which section 4.2 step 5 makes a routine operation.

    st_nack_cnt itself is *not* cleared by a stop: section 2.5 clears it only
    with clr_nack, so the count accumulates across the restart.
    """
    bench = await setup(dut)

    await bench.send(make_record(sm=0, seq=30, payload=[0x91, 0x92]))
    assert bench.nack_count(0) == 1, (
        f"nack count {bench.nack_count(0)}, expected 1 after the first gap")

    await bench.stop_link()
    await bench.start_link()

    # E[0] is cleared, so position 0 is accepted again.
    fresh = [0xA1, 0xA2]
    await bench.send(make_record(sm=0, seq=0, payload=fresh))
    assert await bench.pop_rx(0, len(fresh)) == fresh, (
        "a record at position 0 was not accepted after the restart, so E[0] was "
        "not cleared by the stop")

    # And a new gap must raise a new NACK.
    await bench.send(make_record(sm=0, seq=70, payload=[0xB1, 0xB2]))
    assert bench.nack_count(0) == 2, (
        f"nack count {bench.nack_count(0)}, expected 2: the stop did not clear "
        "nack_sent, so the gap after the restart raised no NACK")


@cocotb.test(timeout_time=timeout_ps(DEFAULT_TIMEOUT_CYCLES), timeout_unit="ps")
async def test_buf11_dropped_record_pauses_at_most_once(dut):
    """BUF-11: in mode 1 a dropped record causes at most one CLK1 pause.

    Section 6, pause rule: "a record that is dropped can cause at most one
    pause, before its first payload byte." Section 3.4 explains why one is
    unavoidable: when the prediction is made during the SEQ byte "the SEQ vs
    E[s] result is not known yet, so the record is assumed accepted" - so a
    full FIFO forces a pause before the first payload byte of a record that
    turns out to be dropped. Once the record is known to be dropped, its bytes
    are not written to the FIFO, so nothing may pause again.

    This is the composition of two separately-correct behaviours: the mode-1
    prediction and the mode-0-style gap drop. With the FIFO full and an
    out-of-order record arriving, an implementation that kept CLK1 held because
    the FIFO is still full - rather than because the next byte will be written -
    would stall the link forever with no SM able to release it: the bytes being
    held back belong to a record that is being discarded. Nothing in the suite
    so far could reach that state.
    """
    bench = LinkBench(dut, mode=MODE_PULL)
    await bench.reset()
    await bench.start_link()

    # Fill RX FIFO 0 exactly, which section 6 says completes without a pause.
    full = [(0xC0 + i) & 0xFF for i in range(FIFO_DEPTH)]
    await bench.send(make_record(sm=0, seq=0, payload=full))
    assert bench.rx_level(0) == FIFO_DEPTH, (
        f"level {bench.rx_level(0)}, expected a full FIFO of {FIFO_DEPTH}")

    # Now an out-of-order record for the same SM: section 4.5 rule 2 drops it.
    code, length = code_at_least(FIFO_DEPTH)
    ahead = [(0xD0 + i) & 0xFF for i in range(length)]
    gap_seq = (FIFO_DEPTH + 50) % SEQ_MODULUS
    assert 0 < seq_diff(gap_seq, FIFO_DEPTH) <= SEQ_DIFF_AHEAD_MAX, (
        "the test's own arithmetic is wrong: this SEQ must classify as a gap")
    bench.queue_bytes(make_record(sm=0, seq=gap_seq, payload=ahead, code=code))

    # The whole record must clock through *without any SM popping a byte*. The
    # FIFO stays full throughout, so a drained stream proves the prediction
    # stopped holding CLK1 once the record was known to be dropped.
    drained = await bench.drain_miso()
    assert drained, (
        f"the link stalled with {bench.miso_bytes_pending} bytes of a *dropped* "
        f"record left and RX FIFO 0 full at {bench.rx_level(0)}. Section 6 "
        "allows at most one pause before a dropped record's first payload byte; "
        "holding CLK1 for the rest of it cannot be released by any SM, because "
        "those bytes are never written to a FIFO")

    assert bench.rx_level(0) == FIFO_DEPTH, (
        f"level {bench.rx_level(0)}, expected {FIFO_DEPTH}: a dropped record "
        "must not be written")
    assert bench.nack_count(0) == 1, (
        f"nack count {bench.nack_count(0)}, expected 1: section 6 keeps NACK on "
        "sequence gaps in mode 1")
    assert bench.find_nack(0) == FIFO_DEPTH, (
        f"the NACK reported E[0] = {bench.find_nack(0)}, expected {FIFO_DEPTH}")

    # The link must still work: drain the FIFO and resume at the reported spot.
    assert await bench.pop_rx(0, FIFO_DEPTH) == full, "the held data was corrupted"
    resume = [0xE1, 0xE2]
    await bench.send(make_record(sm=0, seq=FIFO_DEPTH, payload=resume))
    assert await bench.pop_rx(0, len(resume)) == resume, (
        "the link did not recover after a dropped record met a full FIFO")


@cocotb.test(timeout_time=timeout_ps(SWEEP_TIMEOUT_CYCLES), timeout_unit="ps")
async def test_seq12_diff_classes_across_the_modulus_wrap(dut):
    """SEQ-12: the diff classes hold when the subtraction wraps past 0.

    Section 4.5 rule 2 defines "diff = (SEQ - E[s]) mod 256" and classifies
    0 / 1-127 / 128-255. SEQ-02 checks those boundaries, but only ever from
    E[s] = 0, where (SEQ - 0) mod 256 is just SEQ and nothing wraps.

    This drives E[s] to a non-zero position first, so the same boundary diffs
    are produced by subtractions that genuinely cross the modulus: with
    E[0] = 200, diff 127 is SEQ 71 and diff 128 is SEQ 72, both numerically
    *below* E[s]. The 127/128 split is where an implementation that compared
    magnitudes, or tested the wrong bit of the difference, diverges from the
    specification while still looking right at E[s] = 0.

    Several starting positions are swept, including ones straddling the wrap.
    """
    payload = [0xE0, 0xE1]
    boundaries = (0, 1, SEQ_DIFF_AHEAD_MAX, SEQ_DIFF_AHEAD_MAX + 1,
                  SEQ_MODULUS - 1)

    for start in (3, 128, 200, 255):
        for diff in boundaries:
            bench = await setup(dut)

            # Advance E[0] to `start` using accepted records, so the compare
            # below is made against a non-zero expected position.
            advanced = 0
            while advanced < start:
                chunk = min(FIFO_DEPTH, start - advanced)
                data = [(advanced + i) & 0xFF for i in range(chunk)]
                await bench.send(make_record(sm=0, seq=advanced, payload=data))
                assert bench.rx_level(0) == chunk, (
                    f"start={start}: advancing E[0] stalled at {advanced}")
                assert await bench.pop_rx(0, chunk) == data, (
                    f"start={start}: data corrupted while advancing E[0]")
                advanced += chunk

            seq = (start + diff) % SEQ_MODULUS
            assert seq_diff(seq, start % SEQ_MODULUS) == diff, (
                "the test's own arithmetic is wrong")

            accepted = diff == 0
            expects_nack = 1 <= diff <= SEQ_DIFF_AHEAD_MAX
            where = f"E[0]={start % SEQ_MODULUS}, SEQ={seq}, diff={diff}"

            await bench.send(make_record(sm=0, seq=seq, payload=payload))

            assert bench.rx_level(0) == (len(payload) if accepted else 0), (
                f"{where}: level {bench.rx_level(0)}, expected "
                f"{len(payload) if accepted else 0}. Section 4.5 rule 2 "
                f"classifies diff {diff} as "
                f"{'accept' if accepted else 'drop'}")
            assert bench.nack_count(0) == (1 if expects_nack else 0), (
                f"{where}: nack count {bench.nack_count(0)}, expected "
                f"{1 if expects_nack else 0}. Section 4.5 rule 2 NACKs only "
                "diff 1-127, the MCU-is-ahead class")

            if expects_nack:
                reported = bench.find_nack(0)
                assert reported == start % SEQ_MODULUS, (
                    f"{where}: the NACK reported E[0] = {reported}, expected "
                    f"{start % SEQ_MODULUS}; a dropped record must not advance "
                    "E[s]")

            await bench.stop_link()


@cocotb.test(timeout_time=timeout_ps(DEFAULT_TIMEOUT_CYCLES), timeout_unit="ps",
             skip=N < 2)
async def test_buf12_full_fifo_does_not_pause_another_sms_record(dut):
    """BUF-12: a full RX FIFO[0] must not pause a record destined for SM 1.

    Section 3.4: clk1_hold is set when byte n+1 "will be a payload byte written
    to RX FIFO[s], and RX FIFO[s] level ... is >= 8" - where s is the SM the
    byte belongs to, not any SM. CLK1 is a single shared clock, so the
    prediction must select the destination FIFO's level.

    An implementation that paused whenever *any* FIFO were full would deadlock
    a multi-SM link exactly as section 5 describes it being used: one SM
    halted with a full FIFO would stop every other SM's traffic, and no SM
    could clear it. Nothing above drives two SMs with asymmetric occupancy.
    """
    if N < 2:
        raise cocotb.result.TestSkip("needs at least two SMs")

    bench = LinkBench(dut, mode=MODE_PULL)
    await bench.reset()
    await bench.start_link()

    # SM 0 full and left that way: no pop releases it during this test.
    full = [(0xF0 + i) & 0xFF for i in range(FIFO_DEPTH)]
    await bench.send(make_record(sm=0, seq=0, payload=full))
    assert bench.rx_level(0) == FIFO_DEPTH, (
        f"level {bench.rx_level(0)}, expected SM 0 full at {FIFO_DEPTH}")

    # A record for SM 1, whose FIFO is empty, must clock straight through with
    # no pause at all.
    other = [0x01, 0x02, 0x03]
    record = make_record(sm=1, seq=0, payload=other)
    bench.queue_bytes(record)

    span = (len(record) + 1) * bench.byte_cycles
    clk1_edges, clk2_edges = await bench.count_sclk_rising_edges(span)
    assert clk1_edges == clk2_edges, (
        f"CLK1 paused for a record destined for SM 1 while only SM 0's FIFO was "
        f"full: {clk1_edges} CLK1 edges vs {clk2_edges} CLK2 edges, a deficit "
        f"of {clk2_edges - clk1_edges} bits. Section 3.4 predicts against RX "
        "FIFO[s] for the destination s, not against any full FIFO")

    assert await bench.drain_miso(), "SM 1's record did not clock out"
    assert bench.rx_level(1) == len(other), (
        f"SM 1 level {bench.rx_level(1)}, expected {len(other)}")
    assert await bench.pop_rx(1, len(other)) == other, "SM 1's payload corrupted"
    assert bench.rx_level(0) == FIFO_DEPTH, (
        f"SM 0 level changed to {bench.rx_level(0)}: its data must be untouched")
    assert all(bench.nack_count(sm) == 0 for sm in range(N)), (
        "a NACK was raised while mode 1 should have lost nothing")


@cocotb.test(timeout_time=timeout_ps(DEFAULT_TIMEOUT_CYCLES), timeout_unit="ps")
async def test_buf13_repeated_pause_resume_across_a_long_record(dut):
    """BUF-13: a 32-byte record crosses an 8-byte FIFO over repeated pauses.

    Section 4.4 allows a 32-byte payload (code 11) and section 2.1 fixes the
    FIFO at 8, so one record can require the pause-and-resume cycle to work
    four times over. Section 6 requires no data loss and no NACK throughout.

    Every other mode-1 case here pauses once. This is the chain: pause, pop,
    resume, refill, pause again, with the parser holding a payload countdown
    across each stall. A prediction that is correct once but loses its place
    after a resume - an off-by-one in the remaining-length counter, or a stale
    hold - shows up here and nowhere else.
    """
    bench = LinkBench(dut, mode=MODE_PULL)
    await bench.reset()
    await bench.start_link()

    code = max(PAYLOAD_LEN_BY_CODE, key=PAYLOAD_LEN_BY_CODE.get)
    length = PAYLOAD_LEN_BY_CODE[code]
    assert length > FIFO_DEPTH * 2, (
        f"length code {code} gives {length} bytes, too short to force repeated "
        "pauses")

    payload = [(i * 7 + 1) & 0xFF for i in range(length)]
    bench.queue_bytes(make_record(sm=0, seq=0, payload=payload, code=code))

    received = []
    fills = 0
    # Bounded by construction: every iteration consumes at least one byte, so
    # the loop cannot run more times than the record has bytes.
    for _ in range(length):
        if len(received) >= length:
            break
        # Let the FIFO fill before popping. Draining on every available byte
        # would keep the level low and never provoke a stall, which is the
        # whole subject here.
        target = min(FIFO_DEPTH, length - len(received))
        # The first fill needs 11 byte times on the wire (the idle byte the
        # link starts with, header, SEQ, 8 payload) plus the cfg_miso_dly
        # sample delay and parser latency, so allow one byte more than that.
        await bench.expect_until(
            lambda t=target: bench.rx_level(0) >= t,
            bench.byte_cycles * (FIFO_DEPTH + 4),
            f"RX FIFO 0 to reach {target} bytes of the long record")
        if bench.rx_level(0) == FIFO_DEPTH:
            fills += 1
        received += await bench.pop_rx(0, target)

    assert received == payload, (
        f"data lost or reordered across repeated pauses: received "
        f"{len(received)} of {length} bytes; first mismatch at index "
        f"{next((i for i, (a, b) in enumerate(zip(received, payload)) if a != b), len(received))}")
    assert fills >= length // FIFO_DEPTH - 1, (
        f"the FIFO reached full only {fills} time(s) for a {length}-byte record "
        f"through a {FIFO_DEPTH}-byte FIFO; the pause-and-resume cycle was not "
        "exercised repeatedly, so this test proves less than it claims")
    assert bench.nack_count(0) == 0, (
        f"nack count {bench.nack_count(0)}: section 6 loses no data in mode 1")
    assert bench.hdr_err() == 0, "a long record incremented st_hdr_err"


@cocotb.test(timeout_time=timeout_ps(DEFAULT_TIMEOUT_CYCLES), timeout_unit="ps")
async def test_frm09_header_shaped_seq_byte_is_a_seq_byte(dut):
    """FRM-09: a SEQ byte in 0x80-0xBF is a position, not a header.

    Section 4.5 gives the record as header, SEQ, payload, and the SEQ byte as
    the "Position of the first payload byte ... modulo 256" - any of the 256
    values, with no exclusions. Positions 0x80-0xBF therefore appear as SEQ
    bytes in normal operation, and they are exactly the values rule 1 matches
    as a header when the parser is waiting for one.

    FRM-06 covers header-shaped *payload* bytes. This covers the SEQ byte,
    which is parsed in a different state. A parser that re-tested the header
    pattern after the header - rather than unconditionally consuming one byte
    as SEQ - would restart framing here and lose the record.

    E[0] is advanced to the header-shaped position first, so the record is
    the accepted case and the effect is visible as data rather than a drop.
    """
    bench = await setup(dut)

    # A header-shaped byte needs the 10 prefix *and* a non-reserved length code
    # (section 4.5 rule 1), so the low nibble must be < 12. Code 7 gives 0x87.
    target = make_header(sm=0, code=7)
    assert is_header_byte(target), "the chosen SEQ value is not header-shaped"

    # Advance E[0] to `target` so a record at that SEQ is accepted.
    advanced = 0
    while advanced < target:
        chunk = min(FIFO_DEPTH, target - advanced)
        data = [(advanced + i) & 0xFF for i in range(chunk)]
        await bench.send(make_record(sm=0, seq=advanced, payload=data))
        assert bench.rx_level(0) == chunk, (
            f"advancing E[0] stalled at {advanced}")
        assert await bench.pop_rx(0, chunk) == data, "data corrupted while advancing"
        advanced += chunk

    payload = [0x11, 0x22, 0x33]
    await bench.send(make_record(sm=0, seq=target, payload=payload))

    assert bench.rx_level(0) == len(payload), (
        f"level {bench.rx_level(0)}, expected {len(payload)}: a SEQ byte of "
        f"0x{target:02X} is a stream position, not a new header")
    assert await bench.pop_rx(0, len(payload)) == payload, "payload corrupted"
    assert bench.hdr_err() == 0, (
        f"st_hdr_err = {bench.hdr_err()}: a header-shaped SEQ byte is not a "
        "format error")


@cocotb.test(timeout_time=timeout_ps(DEFAULT_TIMEOUT_CYCLES), timeout_unit="ps")
async def test_frm10_dropped_record_is_skipped_by_length_not_content(dut):
    """FRM-10: a dropped record is skipped by its length code, not re-parsed.

    Section 4.5 rule 2 drops a whole record on a sequence mismatch, and
    section 7 states the mechanism for a discarded record: "the rest of that
    record is still counted by its length code but discarded ... The parser
    then waits for the next header."

    So while skipping, the parser must count bytes and ignore their values. If
    it instead watched for the header pattern, a header-shaped byte inside the
    discarded payload would resynchronise it mid-record: the remaining bytes
    would be read as a header, a SEQ and a payload, and garbage would be
    written to a FIFO at a position the MCU never sent.

    FRM-06 covers header-shaped bytes in an *accepted* record, where the parser
    is in its payload state. This covers the skip state, which no case above
    reaches with header-shaped content.
    """
    bench = await setup(dut)

    # A payload made entirely of bytes that are valid headers for SM 0, one of
    # which would claim a length long enough to run past the record's end.
    poison = [make_header(sm=0, code=c) for c in (7, 0, 3, 1, 7, 2)]
    assert all(is_header_byte(b) for b in poison), "poison payload is not header-shaped"

    code, length = code_for_payload_len(len(poison)), len(poison)
    gap_seq = 40
    assert 0 < seq_diff(gap_seq, 0) <= SEQ_DIFF_AHEAD_MAX, (
        "the test's own arithmetic is wrong: this SEQ must classify as a gap")
    await bench.send(make_record(sm=0, seq=gap_seq, payload=poison, code=code))

    # Section 4.5 rule 2: nothing written, one NACK, E[0] unmoved.
    assert bench.all_rx_levels() == [0] * N, (
        f"levels {bench.all_rx_levels()}, expected all zero: a dropped record's "
        "header-shaped payload bytes were parsed as records")
    assert bench.nack_count(0) == 1, (
        f"nack count {bench.nack_count(0)}, expected 1 for the gap")
    assert bench.find_nack(0) == 0, (
        f"the NACK reported E[0] = {bench.find_nack(0)}, expected 0")

    # The parser must be waiting for a header at exactly the right byte, so the
    # very next record parses normally. If it had resynchronised mid-skip it
    # would now be mid-record and misframe this one.
    good = [0x5A, 0x5B]
    await bench.send(make_record(sm=0, seq=0, payload=good))
    assert bench.rx_level(0) == len(good), (
        f"level {bench.rx_level(0)}, expected {len(good)}: the parser did not "
        "resume at the byte after the skipped record")
    assert await bench.pop_rx(0, len(good)) == good, "the next record was misframed"
    assert bench.hdr_err() == 0, (
        f"st_hdr_err = {bench.hdr_err()}: skipping a record is not a format error")


@cocotb.test(timeout_time=timeout_ps(SWEEP_TIMEOUT_CYCLES * 4), timeout_unit="ps")
async def test_sts04_nack_count_saturates_at_255(dut):
    """STS-04: st_nack_cnt[s] saturates at 255 and does not wrap.

    Section 2.6: st_nack_cnt is "NACKs sent per SM. Saturating." - and for the
    neighbouring counter it spells out the consequence: "Saturates at 255; does
    not wrap."

    A counter that wrapped would read 0 after 256 NACKs, telling the CSR the
    link is healthy at the exact moment it is worst. Reaching the limit needs
    NACK_COUNT_MAX gaps, each separated by an accepted byte to clear nack_sent
    (section 4.7), so this is the longest case in the file; it is the only way
    to observe the saturation the specification promises.
    """
    bench = await setup(dut)

    position = 0
    for i in range(NACK_COUNT_MAX + 4):
        # A gap raises at most one NACK (section 4.7 nack_sent).
        gap_seq = (position + 64) % SEQ_MODULUS
        if seq_diff(gap_seq, position) == 0:
            gap_seq = (position + 65) % SEQ_MODULUS
        await bench.send(make_record(sm=0, seq=gap_seq, payload=[0x01]))

        # An accepted byte clears nack_sent so the next gap can NACK again.
        await bench.send(make_record(sm=0, seq=position, payload=[i & 0xFF]))
        await bench.pop_rx(0, 1)
        position = (position + 1) % SEQ_MODULUS

        count = bench.nack_count(0)
        assert count <= NACK_COUNT_MAX, (
            f"after {i + 1} gaps st_nack_cnt[0] = {count}, which exceeds the "
            f"{NACK_COUNT_MAX} maximum of an 8-bit saturating counter")
        if count == NACK_COUNT_MAX:
            break

    assert bench.nack_count(0) == NACK_COUNT_MAX, (
        f"st_nack_cnt[0] reached only {bench.nack_count(0)} after "
        f"{NACK_COUNT_MAX + 4} gaps, expected {NACK_COUNT_MAX}; the counter is "
        "not counting every NACK")

    # Four more gaps at the limit: it must stay pinned, not wrap to 0.
    for extra in range(4):
        gap_seq = (position + 64) % SEQ_MODULUS
        await bench.send(make_record(sm=0, seq=gap_seq, payload=[0x01]))
        await bench.send(make_record(sm=0, seq=position, payload=[0xFF]))
        await bench.pop_rx(0, 1)
        position = (position + 1) % SEQ_MODULUS
        assert bench.nack_count(0) == NACK_COUNT_MAX, (
            f"st_nack_cnt[0] = {bench.nack_count(0)} after {extra + 1} further "
            f"NACKs at the limit, expected it pinned at {NACK_COUNT_MAX}: "
            "section 2.6 saturates and does not wrap")

    # clr_nack must still work from the saturated state (section 2.5).
    await bench.pulse_clr_nack(0)
    assert bench.nack_count(0) == 0, (
        f"st_nack_cnt[0] = {bench.nack_count(0)} after clr_nack from the "
        "saturated value, expected 0")


# ---------------------------------------------------------------------------
# Coverage closure (N = 4): cases the Questa code-coverage run showed unreached
# ---------------------------------------------------------------------------


#: Clk cycles swept after a MISO byte's last bit is driven. The PEm samples it
#: cfg_miso_dly (at most 3) clk later and the parser acts on the byte a cycle or
#: two after that; sm_clr follows sm_rst by one cycle. Ten cycles therefore
#: contain the cycle where sm_clr rises together with the parser's byte strobe,
#: for every divider and sample delay.
_RST_EDGE_SWEEP_CYCLES = 10


@cocotb.test(timeout_time=timeout_ps(SWEEP_TIMEOUT_CYCLES), timeout_unit="ps",
             skip=N < 2)
async def test_rst12_sm_rst_on_every_cycle_near_a_byte_end_keeps_framing(dut):
    """RST-12: sm_rst starting on any cycle around a byte end keeps MISO framing.

    Section 7: if the parser is in the middle of a record for SM s, "the rest
    of that record is still counted by its length code but discarded ... The
    parser then waits for the next header." So whichever cycle the reset
    begins on, the parser must leave the record exactly at its last byte.

    RST-03 starts the reset on byte boundaries only and puts idle bytes before
    the next record, so a parser that consumed one byte too many would eat an
    idle byte and still pass. Here the start is swept cycle by cycle across the
    end of every byte of the record, and a record for SM 1 follows with no gap:
    SM 1 receives it only if SM 0's record was left on exactly its last byte.
    The cycles that matter are the ones where the reset begins in the very
    cycle the SEQ byte or the last payload byte completes.

    At the header position section 7 allows the record to be accepted against
    the cleared E[s] = 0, as in RST-03; from the SEQ byte on it must be skipped.
    """
    payload = [0xA1, 0xA2]
    record = make_record(sm=0, seq=0, payload=payload)
    other = [0x5A, 0x5B]
    follow = make_record(sm=1, seq=0, payload=other)

    for bytes_done in range(1, len(record) + 1):
        for delay in range(_RST_EDGE_SWEEP_CYCLES):
            where = f"reset {delay} clk after byte {bytes_done} of {len(record)}"
            bench = await setup(dut)
            bench.queue_bytes(record + follow)
            target = bench.miso_bytes_sent + bytes_done
            await bench.expect_until(
                lambda t=target: bench.miso_bytes_sent >= t,
                (bytes_done + 2) * bench.byte_cycles,
                f"{bytes_done} record bytes to be driven ({where})")
            await bench.cycles(delay)
            await bench.pulse_sm_rst(0)
            assert await bench.drain_miso(), f"{where}: MISO did not drain"

            assert bench.rx_level(1) == len(other), (
                f"{where}: SM 1 level {bench.rx_level(1)}, expected "
                f"{len(other)}; the parser lost framing on SM 0's record")
            assert await bench.pop_rx(1, len(other)) == other, (
                f"{where}: SM 1 payload corrupted")

            level = bench.rx_level(0)
            if bytes_done == 1:
                assert level in (0, len(payload)), (
                    f"{where}: SM 0 level {level}, expected 0 (skipped) or "
                    f"{len(payload)} (accepted against the cleared E[s] = 0)")
            else:
                assert level == 0, (
                    f"{where}: SM 0 level {level}, expected 0; a reset from the "
                    "SEQ byte on must discard the record (section 7)")
            assert all(bench.nack_count(sm) == 0 for sm in range(N)), (
                f"{where}: the reset produced a NACK")
            assert bench.hdr_err() == 0, (
                f"{where}: the reset incremented st_hdr_err")

            if level:
                await bench.pop_rx(0, level)
            fresh = [0x21, 0x22]
            await bench.send(make_record(sm=0, seq=level, payload=fresh))
            assert await bench.pop_rx(0, len(fresh)) == fresh, (
                f"{where}: SM 0 did not recover after the reset")
            await bench.stop_link()


@cocotb.test(timeout_time=timeout_ps(DEFAULT_TIMEOUT_CYCLES), timeout_unit="ps")
async def test_rst13_link_disable_during_a_header_byte(dut):
    """RST-13: clearing link_en while a header byte is in flight abandons the record.

    Section 4.2 step 4: "the byte in flight completes, then the clocks stop ...
    The MISO parser returns to waiting for a header: a record cut off by the
    stop is abandoned, and the stream after the restart is parsed from its
    first byte."

    RST-10 cuts the link in the payload. Here the cut lands in the header, so
    the stop completes with the parser holding a header and waiting for the
    SEQ byte. After the restart the first byte must be read as a header: if
    the parser were still waiting for a SEQ byte it would take the new header
    as SEQ and drop the record.
    """
    bench = await setup(dut)
    bench.queue_bytes(make_record(sm=0, seq=0, payload=[0x01, 0x02, 0x03]))
    await bench.expect_until(
        lambda: bench._byte_in_flight, 2 * bench.byte_cycles,
        "the header byte to start on MISO")
    await bench.stop_link()
    assert bench.rx_level(0) == 0, (
        f"level {bench.rx_level(0)} after the stop, expected 0 (section 4.2 "
        "step 4 flushes every FIFO)")

    await bench.start_link()
    payload = [0x33, 0x44]
    await bench.send(make_record(sm=0, seq=0, payload=payload))
    assert bench.rx_level(0) == len(payload), (
        f"level {bench.rx_level(0)}, expected {len(payload)}: the parser did not "
        "return to wait-for-header after a stop during the header byte")
    assert await bench.pop_rx(0, len(payload)) == payload
    assert bench.hdr_err() == 0, "the restart produced a format error"
    assert bench.nack_count(0) == 0, "the restart produced a NACK"


@cocotb.test(timeout_time=timeout_ps(DEFAULT_TIMEOUT_CYCLES), timeout_unit="ps")
async def test_seq13_resend_into_a_still_full_fifo_raises_no_second_nack(dut):
    """SEQ-13: a resend that again finds the FIFO full is dropped without a NACK.

    Section 5 (mode 0): a payload byte of an accepted record that finds RX
    FIFO[s] full is dropped with the rest of the record, and NACK pending and
    nack_sent are set. Section 4.7: nack_sent "is cleared each time a payload
    byte is accepted for that SM. While nack_sent = 1, further out-of-order
    records are dropped without raising a new NACK."

    So if the MCU resends from E[s] before the SM has pulled anything, the
    record matches E[s] but its first byte again finds the FIFO full: it is
    dropped, nothing is written, and no second NACK is raised, because no byte
    was accepted in between. Section 8 forbids the MCU from doing this (resend
    within credit after a NACK); this pins down what the PEm does if it does.
    Once the SM drains the FIFO, the same resend is accepted.
    """
    bench = LinkBench(dut, mode=MODE_PREDICTIVE)
    await bench.reset()
    await bench.start_link()

    fill = [(0x40 + i) & 0xFF for i in range(FIFO_DEPTH)]
    await bench.send(make_record(sm=0, seq=0, payload=fill))
    assert bench.rx_level(0) == FIFO_DEPTH and bench.nack_count(0) == 0, (
        f"level {bench.rx_level(0)}, nacks {bench.nack_count(0)}: a record that "
        "exactly fills the FIFO must be accepted without a NACK (section 5)")

    more = [0x91, 0x92]
    await bench.send(make_record(sm=0, seq=FIFO_DEPTH, payload=more))
    assert bench.nack_count(0) == 1, (
        f"nack count {bench.nack_count(0)}, expected 1 after the first overflow")
    # The record is short, so the NACK may still be on MOSI when send() returns.
    await bench.expect_until(
        lambda: bench.find_nack(0) is not None, 4 * bench.byte_cycles,
        "the NACK to appear on MOSI")
    assert bench.find_nack(0) == FIFO_DEPTH, (
        f"NACK carried {bench.find_nack(0)}, expected E[0] = {FIFO_DEPTH}")

    # The MCU resends at E[0] while the FIFO is still full.
    await bench.send(make_record(sm=0, seq=FIFO_DEPTH, payload=more))
    assert bench.nack_count(0) == 1, (
        f"nack count {bench.nack_count(0)}, expected still 1: nothing was "
        "accepted since the first NACK, so nack_sent must suppress a second one")
    assert bench.rx_level(0) == FIFO_DEPTH, (
        f"level {bench.rx_level(0)}, expected {FIFO_DEPTH}: the resend must not "
        "be written into a full FIFO")
    assert await bench.pop_rx(0, FIFO_DEPTH) == fill, (
        "the original FIFO contents were disturbed by the dropped resend")

    await bench.send(make_record(sm=0, seq=FIFO_DEPTH, payload=more))
    assert await bench.pop_rx(0, len(more)) == more, (
        "the resend was not accepted once the FIFO had room")
    assert bench.nack_count(0) == 1, "an accepted resend raised a NACK"
