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
``docs/pem-link_documentation.md`` disagree, the RTL is what this bench asserts
against, because the RTL is what ships; the disagreement is noted at the
constant. Nothing in ``src/`` is modified by this bench.

Known RTL gaps (tests for these are marked ``expect_fail``)
-----------------------------------------------------------
1. ``st_hdr_err`` is tied to zero: ``pem_link_rx.sv:85-86`` reads
   ``// TODO: placeholder driver, not implemented yet`` / ``assign st_hdr_err =
   8'd0;``. ``clr_hdr_err`` is wired in from the top level but never read inside
   ``pem_link_rx``. No counter exists anywhere in ``src/``.
   Affects FRM-03, FRM-04, FRM-05 and STS-01.
2. The ``ss >= N`` record-skip rule (doc section 4.5 rule 1) is not implemented:
   ``pem_link_rx.sv:185`` checks only the header prefix and the length code, and
   never compares ``ss`` against ``N``.
   Affects FRM-05.

Because there is no observable header-error counter, a format error has no
positive proxy on the top-level ports at all. Each affected test is therefore
split in two: a *passing* test asserting the observable consequence (the byte is
not accepted - level unchanged, no NACK) and a separate ``expect_fail`` test
asserting the counter itself. The second flips to passing, and must then have
``expect_fail`` removed, once the counter lands.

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

# ---------------------------------------------------------------------------
# Bench configuration (see the Makefile for how these are supplied)
# ---------------------------------------------------------------------------

#: Number of SMs the DUT serves. This is the one real RTL parameter.
N = int(os.environ.get("N", "4"))

#: Clock frequency in Hz. The SPI spec's default is 50 MHz; the ISA treats
#: 30 MHz as the base requirement with 50 MHz as a PLL stretch goal. The RTL
#: does not care - every timing relationship in pem_link_clk.sv is expressed in
#: clk cycles - so this only scales simulated time.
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

BITS_PER_BYTE = 8

#: SCLK divider per cfg_sclk_sel value. pem_link_clk.sv:18 computes
#: ``div_m1 = (5'd4 << sclk_sel_q) - 5'd1``, so the period is 4 << sel.
SCLK_DIVIDERS = (4, 8, 16, 32)

#: Reset value of the latched divider select. pem_link_ctrl.sv:63.
SCLK_SEL_RESET = 0

#: Reset value of the latched MISO sample delay ("matches the CSR default").
#: pem_link_ctrl.sv:64.
MISO_DLY_RESET = 2

#: pem_link_clk.sv:20 maps a programmed delay of 0 onto 1.
MISO_DLY_MIN = 1
MISO_DLY_MAX = 3

#: FIFO depth in bytes. pem_link_fifo.sv:17 ``parameter DEPTH = 8``, instantiated
#: as ``.DEPTH(8)`` by both pem_link_rx.sv:234 and pem_link_tx.sv:46. The spec
#: agrees (section 2.1, "FIFO depth | 8 (fixed)"). A claim of 4 entries appears
#: in an ISA document but matches no RTL on this branch.
FIFO_DEPTH = 8

#: Width of one SM's slice of st_rx_level / st_tx_level. pem_link.sv declares
#: them as ``[4*N-1:0]``; the value range is 0..FIFO_DEPTH.
LEVEL_SLICE_BITS = 4

#: Width of one SM's slice of the 8*N-bit byte buses.
BYTE_SLICE_BITS = 8

#: Record header is ``10ss_llll``. pem_link_rx.sv:185 accepts a byte as a header
#: only when ``shift_databus[7:6] == 2'b10`` and the length code is < 12.
HEADER_PREFIX = 0b10
HEADER_PREFIX_SHIFT = 6
HEADER_SM_SHIFT = 4
HEADER_SM_MASK = 0b11
HEADER_CODE_MASK = 0b1111

#: Length codes 12..15 are reserved and are not a header. pem_link_rx.sv:185.
LENGTH_CODE_RESERVED_MIN = 12
LENGTH_CODE_MAX = 15

#: Payload length in bytes per length code. pem_link_rx.sv:222-228 stores
#: ``payload_len = L - 1`` (the count remaining *after* the first byte), so the
#: table below is that value plus one.
PAYLOAD_LEN_BY_CODE = {
    0: 1, 1: 2, 2: 3, 3: 4, 4: 5, 5: 6, 6: 7, 7: 8,
    8: 12, 9: 16, 10: 24, 11: 32,
}

#: Bytes on the wire per record: header + SEQ + payload.
RECORD_OVERHEAD_BYTES = 2

#: MOSI item prefixes. pem_link_tx.sv:154-156.
NACK_BYTE_BASE = 0xE0   # {6'b111000, sm}
ACK_BYTE_BASE = 0xD0    # {6'b110100, sm}
TX_HEADER_PREFIX = 0b10

#: Idle byte in both directions (spec section 4.4; also MOSI's padding value,
#: pem_link_tx.sv:148).
IDLE_BYTE = 0x00

#: SEQ arithmetic is mod 256. pem_link_rx.sv:181 ``seq_diff = shift_databus -
#: expected_seq[...]`` on 8-bit values.
SEQ_MODULUS = 256

#: A diff with bit 7 clear (1..127) means the MCU is ahead -> NACK once per gap.
#: A diff with bit 7 set (128..255) is a retransmission -> silent drop.
#: pem_link_rx.sv:197.
SEQ_DIFF_AHEAD_MAX = 127

#: st_nack_cnt saturates. pem_link_tx.sv:102.
NACK_COUNT_MAX = 0xFF

MODE_PREDICTIVE = 0
MODE_PULL = 1

#: cfg_ack_every = 0 disables ACKs for that SM, which keeps MOSI free of ACK
#: items so the NACK monitor sees only NACKs and TX records.
#: pem_link_tx.sv:67 gates ``ack_pend_v`` on ``every != 0``.
ACK_EVERY_DISABLED = 0

#: After rst_n releases, pem_link_clk.sv:41 resets ``running`` to 1 while
#: ``run_req`` is still 0, so both SCLKs free-run for one byte and then stop.
#: mode_q also resets to 0, so miso_smp fires during that window and reset-time
#: garbage can reach the parser. The bench must let the transient finish before
#: raising cfg_link_en. The transient runs at the *reset* divider, not the
#: configured one, because cfg_sclk_sel has not been latched yet.
RESET_TRANSIENT_CYCLES = BITS_PER_BYTE * SCLK_DIVIDERS[SCLK_SEL_RESET]

#: Extra margin on top of the transient, in clk cycles, to cover the ctrl FSM's
#: STOP -> FLUSH -> IDLE walk (pem_link_ctrl.sv:82-83).
RESET_SETTLE_MARGIN_CYCLES = 8

# ---------------------------------------------------------------------------
# Timing helpers
# ---------------------------------------------------------------------------

#: Clock period in picoseconds. Integer picoseconds keep 30 MHz (33333 ps)
#: representable without floating-point drift across a long test.
CLOCK_PERIOD_PS = round(1e12 / CLK_HZ)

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
    """True when ``value`` would be accepted as a header by pem_link_rx.sv:185."""
    return ((value >> HEADER_PREFIX_SHIFT) == HEADER_PREFIX
            and (value & HEADER_CODE_MASK) < LENGTH_CODE_RESERVED_MIN)


def seq_diff(seq, expected):
    """(SEQ - E[s]) mod 256, as pem_link_rx.sv:181 computes it."""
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
    other SM's slice holds X. That is the normal state of this DUT: a FIFO's
    storage array is never reset (``pem_link_fifo.sv``), so the ``rx_data`` head
    byte of every empty FIFO reads as X, and the spec only defines ``rx_data``
    while ``rx_valid`` is high. Slicing the bit string first keeps one empty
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
        """Apply reset, then wait out the post-reset SCLK transient.

        pem_link_clk.sv:41 resets ``running`` to 1, so after rst_n releases the
        divider free-runs for one byte and then stops (``run_req`` is 0, so
        ``stop_now`` is 1 and ``running`` clears at the first byte end). During
        that window ``miso_smp`` fires, so MISO is held at the idle level to keep
        garbage out of the parser.
        """
        self._drive_config_defaults()
        self.dut.rst_n.value = 0
        await self.cycles(2)
        self.dut.rst_n.value = 1
        await self.cycles(RESET_TRANSIENT_CYCLES + RESET_SETTLE_MARGIN_CYCLES)

    async def start_link(self):
        """Latch the configuration and start the link.

        The first MISO bit needs care. pem_link_clk.sv:36 sets ``ph_nx =
        half_m1 + 1`` on start, so the sample phase ``smp_ph = (half_m1 + k) &
        div_m1`` is reached k clk cycles later - before the first ``sclk_rx``
        rising edge, and with no preceding falling edge to trigger on. Bit 7 of
        the first byte must therefore already be on the wire when cfg_link_en
        rises. Every later bit is driven from a real falling edge.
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
        """Drop cfg_link_en and let the ctrl FSM walk STOP -> FLUSH -> IDLE.

        The byte in flight completes first (pem_link_ctrl.sv:82 waits for
        clk_idle), so the wait is bounded by one byte time plus the FSM walk.
        """
        self.dut.cfg_link_en.value = 0
        await self.cycles(self.byte_cycles + RESET_SETTLE_MARGIN_CYCLES)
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
        rather than CLK1 because CLK2 never pauses (pem_link_clk.sv:49-50 gates
        only sclk_rx), so this is a clean divider measurement in either mode.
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
        latched into ``shift_databus`` at ``miso_last`` and only becomes visible
        to the parser one cycle later via ``shift_valid``
        (pem_link_rx.sv:257-261).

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

        pem_link_tx.sv:219 drives ``mosi = clk_idle ? 0 : shreg[7]`` and
        pem_link_clk.sv:30 loads the first byte at ``start``, so bit 7 of byte 0
        is already present before the first rising edge. CLK2 keeps running
        through a mode-1 CLK1 pause, so this monitor stays aligned regardless.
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

        pem_link_tx.sv:154 emits ``0xE0 | s`` then, one byte time later,
        ``exp_pos[8*s +: 8]`` (line 160). Returns None if no NACK was seen.
        """
        want = NACK_BYTE_BASE | sm
        for index, value in enumerate(self.mosi_bytes[:-1]):
            if value == want:
                return self.mosi_bytes[index + 1]
        return None

    # -- SM model ----------------------------------------------------------

    async def pop_rx(self, sm, count=1):
        """Pull ``count`` bytes out of RX FIFO[sm], returning them in order.

        ``fifo_rden = rx_ready & rx_valid`` (pem_link_rx.sv:79), so rx_ready is
        a one-cycle pulse that only takes effect while the FIFO is non-empty.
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

        ``sm_rst`` is level-sensitive and registered once in ctrl
        (pem_link_ctrl.sv:68) before becoming ``sm_clr``. The spec asks for it to
        be held for at least one MISO byte time, which is the default here.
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
    """TIM-01: each cfg_sclk_sel gives a 50% duty SCLK at clk / divider."""
    for sel, divider in enumerate(SCLK_DIVIDERS):
        bench = LinkBench(dut, sclk_sel=sel)
        await bench.reset()
        await bench.start_link()

        high, low = await bench.measure_sclk_phases()

        assert high + low == divider, (
            f"sel={sel}: period {high + low} clk cycles, expected {divider}")
        assert high == low, (
            f"sel={sel}: duty {high}/{high + low}, expected 50%")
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
    """TIM-03: cfg_miso_dly = 0 samples where k = 1 does (pem_link_clk.sv:20)."""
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
    """TIM-04: both SCLKs are stopped low when the link is disabled, and the
    divider restarts cleanly on the next cfg_link_en rise."""
    bench = LinkBench(dut)
    await bench.reset()

    # After the post-reset transient both clocks must be parked low.
    assert int(dut.sclk_tx.value) == 0, "sclk_tx not low before enable"
    assert int(dut.sclk_rx.value) == 0, "sclk_rx not low before enable"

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

    This asserts the observable consequence only. The spec also requires
    st_hdr_err to increment, which the RTL does not implement - see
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


@cocotb.test(timeout_time=timeout_ps(DEFAULT_TIMEOUT_CYCLES), timeout_unit="ps",
             expect_fail=True)
async def test_frm03_reserved_length_code_increments_hdr_err(dut):
    """FRM-03 (expected fail): st_hdr_err counts a reserved length code.

    Unimplemented: pem_link_rx.sv:85-86 ties st_hdr_err to 0. Remove
    ``expect_fail`` once the counter lands.
    """
    bench = await setup(dut)
    await bench.send([make_header(sm=0, code=LENGTH_CODE_RESERVED_MIN)])
    assert bench.hdr_err() == 1, (
        f"st_hdr_err = {bench.hdr_err()}, expected 1 after one reserved code")


@cocotb.test(timeout_time=timeout_ps(DEFAULT_TIMEOUT_CYCLES), timeout_unit="ps")
async def test_frm04_non_header_bytes_are_not_accepted(dut):
    """FRM-04: a non-zero, non-header byte is ignored while waiting for a header.

    Observable consequence only; the counter half is the expect_fail companion.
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


@cocotb.test(timeout_time=timeout_ps(DEFAULT_TIMEOUT_CYCLES), timeout_unit="ps",
             expect_fail=True)
async def test_frm04_non_header_byte_increments_hdr_err(dut):
    """FRM-04 (expected fail): st_hdr_err counts a non-header byte.

    Unimplemented: pem_link_rx.sv:85-86 ties st_hdr_err to 0.
    """
    bench = await setup(dut)
    await bench.send([0x01])
    assert bench.hdr_err() == 1, (
        f"st_hdr_err = {bench.hdr_err()}, expected 1 after one bad byte")


@cocotb.test(timeout_time=timeout_ps(DEFAULT_TIMEOUT_CYCLES), timeout_unit="ps",
             skip=N >= 4, expect_fail=True)
async def test_frm05_header_for_absent_sm_is_skipped(dut):
    """FRM-05 (expected fail): a header with ss >= N is skipped by length code.

    Unimplemented: pem_link_rx.sv:185 never compares ss against N, so the record
    is parsed as though the SM existed. Skipped entirely at N = 4, where ss >= N
    is unreachable (ss is 2 bits).

    N = 3 additionally indexes ``payload_len_q`` and ``fifo_full`` out of range
    and N = 1 degenerates ``dest_fifo_q`` to a null range; both are reported as
    RTL bugs rather than exercised here.
    """
    bench = await setup(dut)
    before = bench.all_rx_levels()

    payload = [0x11, 0x22]
    await bench.send(make_record(sm=N, seq=0, payload=payload))

    assert bench.all_rx_levels() == before, (
        f"a record for absent SM {N} reached a FIFO: {bench.all_rx_levels()}")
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

    The NACK's second byte is E[s] (pem_link_tx.sv:160), which is the only way to
    read E[s] from the top-level ports.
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

    The pause is not directly observable: clk1_hold is internal. The visible
    proxy is sclk_rx held low while sclk_tx keeps toggling
    (pem_link_clk.sv:50 gates sclk_rx only).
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

    pem_link_rx.sv:102-104 predicts one byte ahead, holding when the level is at
    DEPTH (SEQ byte) or at DEPTH-1 for a non-last payload byte. A record that
    exactly fills the FIFO must therefore clock straight through without a pause.
    """
    bench = LinkBench(dut, mode=MODE_PULL)
    await bench.reset()
    await bench.start_link()

    payload = [(0x20 + i) & 0xFF for i in range(FIFO_DEPTH)]
    await bench.send(make_record(sm=0, seq=0, payload=payload))

    assert bench.rx_level(0) == FIFO_DEPTH, (
        f"level {bench.rx_level(0)}, expected an exact fill of {FIFO_DEPTH}")
    assert await bench.pop_rx(0, FIFO_DEPTH) == payload, (
        "an exactly-filling record was corrupted by a spurious pause")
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

    pem_link_ctrl.sv:69 latches mode/sclk_sel/miso_dly only in IDLE with
    cfg_link_en high, so a mid-run write must not change the divider.
    """
    bench = LinkBench(dut, sclk_sel=0)
    await bench.reset()
    await bench.start_link()

    running_divider = SCLK_DIVIDERS[bench.sclk_sel]

    # Ask for the slowest divider while running; it must be ignored.
    dut.cfg_sclk_sel.value = len(SCLK_DIVIDERS) - 1
    dut.cfg_miso_dly.value = MISO_DLY_MAX
    dut.cfg_mode.value = MODE_PULL
    await bench.cycles(running_divider)

    high, low = await bench.measure_sclk_phases()
    assert high + low == running_divider, (
        f"period {high + low} clk cycles, expected {running_divider}: the "
        "divider changed while the link was running")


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


@cocotb.test(timeout_time=timeout_ps(DEFAULT_TIMEOUT_CYCLES), timeout_unit="ps",
             expect_fail=True)
async def test_sts01_hdr_err_counts_saturates_and_clears(dut):
    """STS-01 (expected fail): st_hdr_err counts, saturates at 255 and clears.

    Unimplemented: pem_link_rx.sv:85-86 ties st_hdr_err to 0 and clr_hdr_err is
    never read inside pem_link_rx. Remove ``expect_fail`` once the counter lands.
    """
    bench = await setup(dut)

    bad_bytes = 3
    await bench.send([0x01] * bad_bytes)
    assert bench.hdr_err() == bad_bytes, (
        f"st_hdr_err = {bench.hdr_err()}, expected {bad_bytes}")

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
    """st_nack_cnt[s] is cleared by clr_nack[s] (pem_link_tx.sv:101)."""
    bench = await setup(dut)

    await bench.send(make_record(sm=0, seq=42, payload=[0x01, 0x02]))
    assert bench.nack_count(0) == 1, (
        f"nack count {bench.nack_count(0)}, expected 1 after a gap")

    await bench.pulse_clr_nack(0)
    assert bench.nack_count(0) == 0, (
        f"nack count {bench.nack_count(0)} after clr_nack, expected 0")
