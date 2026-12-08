"""Black-box PEm engine tests: global CSR bank, sync and GMT gating, IMEM, core banks,
Link CSR forwarding, core FIFO endpoints and the soft-reset strobe.

Expectations come from the engine spec src/L1-PEm-system/L2-PEm-engine/L2_PEM_ENGINE.md
(Link CSR port, FIFO endpoints and soft reset) and the PEm core/system spec. Behaviour that the
spec leaves open is tagged in a comment as "assumption: ...".

The engine has no o_csr_error port, so rejected writes are observed through
CORE_STATUS[2] (sticky) and GMT_STATUS. Core and sync errors reach the sticky
bit one edge after the offending write, so every sticky check waits one cycle.

All inputs are driven at the falling edge; combinational CSR reads are sampled
after a 1 ps settle in the same phase. Nothing here uses hierarchical access.
"""

import os

import cocotb
from cocotb.clock import Clock
from cocotb.triggers import FallingEdge, RisingEdge, Timer


NUM_CORES = int(os.environ.get("PEM_ENGINE_NUM_CORES", "4"))
NUM_PHY = int(os.environ.get("PEM_ENGINE_NUM_PHY", "18"))
ALL_CORES = (1 << NUM_CORES) - 1
CLOCK_PERIOD_NS = 10
SETTLE_PS = 1
WAIT_CYCLES = 256
STABLE_CYCLES = 32

# Global bank.
CAPABILITIES = 0x00
CORE_CTRL = 0x01
CORE_STATUS = 0x02
SYNC_STATE = 0x03
SYNC_SET = 0x04
SYNC_CLEAR = 0x05
SYNC_STATUS = 0x06
GMT_STATUS = 0x07
PHY_MAP = 0x08  # PHY_MAP[p] lives at PHY_MAP + p
PHY_TYPES = (0x1C, 0x1D, 0x1E)
RESERVED = 0x1F
CORE_FIRST = 0x20  # core bank k: 0x20 + 16 * k
CORE_LAST = 0x5F
# Link CSR port (pem_engine.sv): 0x60-0x6F is forwarded on o_link_csr_*; reads return i_link_csr_dout.
# The Link CSR owner defines the registers behind that range. 0x70-0xFF is unassigned.
LINK_FIRST = 0x60
LINK_LAST = 0x6F
LINK_READBACK = 0xA5C3  # value the bench drives on i_link_csr_dout when it checks the readback
UNASSIGNED_FIRST = 0x70

CORE_CTRL_SOFT_RESET = 0x1
CORE_CTRL_FREEZE = 0x2
STATUS_ALL_HALTED = 0x1
STATUS_ANY_STALLED = 0x2
STATUS_STICKY = 0x4

GMT_INVALID_SELECTION = 0x4
GMT_WRITE_WHILE_RUNNING = 0x8

# Per-core bank local indices.
SM_CTRL, SM_STATUS, PC = 0x0, 0x1, 0x2
CLKDIV = 0x6
X, Y, ISR, OSR, SHIFT_COUNT = 0x7, 0x8, 0x9, 0xA, 0xB

SM_CTRL_STEP, SM_CTRL_CONT_RUN = 0x1, 0x2
SM_RUNNING, SM_STALLED = 0x1, 0x2
SM_SAFE_IDLE, SM_FROZEN_IDLE = 0x10, 0x100
SM_FROZEN_RETAINED = 0x200  # SM_STATUS[9]: 1 only in STATE_FROZEN, i.e. a blocked instruction is held

# Reset values of the per-core bank. Every other register is 0.
CORE_RESET_VALUES = {
    SM_STATUS: SM_SAFE_IDLE | SM_FROZEN_IDLE,
    CLKDIV: 0x0010,
    SHIFT_COUNT: 0x0080,  # OSR_COUNT=8 in [7:4], ISR_COUNT=0
}

# Instruction words. NOP is MOV Y,Y.
NOP = 0xA042
SET_DEST_X, SET_DEST_Y = 1, 2
# PUSH/PULL: opcode 0b100 in [15:13], bit 7 selects PULL (1) or PUSH (0), bit 6 is IfFull/IfEmpty,
# bit 5 is Block (1) or NoBlock (0). Lower bits must be zero (instruction_invalid otherwise).
PUSH_NOBLOCK = 0x8000
PULL_NOBLOCK = 0x8080
PULL_BLOCK = 0x80A0


def set_instruction(destination, immediate):
    return 0xE000 | (destination << 5) | (immediate & 0x1F)


def wait_pin(pin, polarity=1):
    """WAIT polarity PIN pin: stalls until the selected virtual input equals polarity."""
    return 0x2020 | (polarity << 7) | pin


def wait_irq(flag, polarity=1):
    """WAIT polarity IRQ flag: stalls until shared sync flag `flag` equals polarity ."""
    return 0x2040 | (polarity << 7) | flag


def pack_bytes(values):
    """Packs one byte per core into a NUM_CORES*8-bit bus, core 0 in the low byte."""
    return sum((value & 0xFF) << (8 * core) for core, value in enumerate(values))


def _resolved(handle):
    """Integer value of a signal, or None while any bit is X or Z."""
    try:
        return int(handle.value)
    except ValueError:
        return None


def cycle_bit(record, key, core):
    """True if bit `core` of the per-cycle signal `key` was high. Unresolved values read as low."""
    value = record[key]
    return value is not None and bool((value >> core) & 1)


def pulses(window, key, core):
    """Number of cycles in the window on which bit `core` of `key` was high."""
    return sum(1 for record in window if cycle_bit(record, key, core))


def pulse_cores(window, key):
    """Set of cores whose bit of `key` was high on at least one cycle of the window."""
    return {core for core in range(NUM_CORES) if pulses(window, key, core)}


def core_address(core, index):
    return CORE_FIRST + 16 * core + index


def capabilities_value():
    return (NUM_CORES - 1) | ((NUM_PHY - 1) << 4) | (7 << 9)


def phy_entry(core, vio, enabled=True):
    """PHY_MAP selector {ENABLE, CORE_ID, VIO} for this build's CORE_ID width."""
    core_id_w = max(1, (NUM_CORES - 1).bit_length())
    return (int(enabled) << (core_id_w + 3)) | (core << 3) | vio


def reset_read_value(address):
    if address == CAPABILITIES:
        return capabilities_value()
    if address == CORE_STATUS:
        return STATUS_ALL_HALTED
    if CORE_FIRST <= address <= CORE_LAST:
        bank, index = divmod(address - CORE_FIRST, 16)
        if bank >= NUM_CORES:
            return 0
        return CORE_RESET_VALUES.get(index, 0)
    # Includes 0x60-0x6F: o_csr_dout follows i_link_csr_dout, which the bench holds at 0.
    return 0


class EngineBench:
    """Drives the engine ports at the falling edge and samples CSR reads there."""

    def __init__(self, dut):
        self.dut = dut
        for name in (
            "rst", "i_csr_addr", "i_csr_din", "i_csr_wren", "i_imem_addr", "i_imem_din",
            "i_imem_wren", "i_phy_in", "i_tx_fifo_data", "i_tx_fifo_valid", "i_rx_fifo_ready",
            "i_link_csr_dout", "i_link_csr_error",
        ):
            getattr(dut, name).value = 0
        self.tx_data = [0] * NUM_CORES
        self.tx_valid = 0
        self.trace = []
        self.clock = Clock(dut.clk, CLOCK_PERIOD_NS, unit="ns")
        self.clock.start(start_high=False)
        cocotb.start_soon(self._monitor())

    async def _monitor(self):
        """Appends one record per clock cycle, read at the rising edge that closes the cycle. Those
        values are the ones this edge samples (flops and combinational outputs are not yet updated),
        so inputs driven at any point since the previous edge are included."""
        while True:
            await RisingEdge(self.dut.clk)
            self.trace.append(self._sample())

    def _sample(self):
        dut = self.dut
        return {
            "rst": _resolved(dut.rst),
            "soft_reset": _resolved(dut.o_soft_reset),
            "link_wren": _resolved(dut.o_link_csr_wren),
            "link_addr": _resolved(dut.o_link_csr_addr),
            "link_din": _resolved(dut.o_link_csr_din),
            "tx_ready": _resolved(dut.o_tx_fifo_ready),
            "fallback": _resolved(dut.o_tx_fallback_event),
            "rx_valid": _resolved(dut.o_rx_fifo_valid),
            "rx_data": _resolved(dut.o_rx_fifo_data),
            "drop": _resolved(dut.o_rx_drop_event),
        }

    def mark(self):
        return len(self.trace)

    def since(self, mark):
        return self.trace[mark:]

    def set_tx(self, core, value):
        """Presents `value` as the head byte of core's TX FIFO (valid high), or empties it when None.
        Call at a falling edge."""
        if value is None:
            self.tx_valid &= ~(1 << core)
        else:
            self.tx_data[core] = value
            self.tx_valid |= 1 << core
        self.dut.i_tx_fifo_data.value = pack_bytes(self.tx_data)
        self.dut.i_tx_fifo_valid.value = self.tx_valid

    def set_rx_ready(self, mask):
        self.dut.i_rx_fifo_ready.value = mask

    async def tick(self, count=1):
        for _ in range(count):
            await RisingEdge(self.dut.clk)
            await FallingEdge(self.dut.clk)

    async def reset(self):
        await FallingEdge(self.dut.clk)
        self.dut.rst.value = 1
        await self.tick(2)
        self.dut.rst.value = 0

    async def write(self, address, value):
        """One CSR write, sampled on the next rising edge. Returns at the following falling edge."""
        self.dut.i_csr_addr.value = address
        self.dut.i_csr_din.value = value
        self.dut.i_csr_wren.value = 1
        await self.tick()
        self.dut.i_csr_wren.value = 0

    async def read(self, address):
        self.dut.i_csr_addr.value = address
        await Timer(SETTLE_PS, unit="ps")
        return int(self.dut.o_csr_dout.value)

    async def imem_write(self, address, word, csr_address=0x00):
        """Programmer IMEM write. csr_address is the CSR bus address on the same cycle."""
        self.dut.i_csr_addr.value = csr_address
        self.dut.i_imem_addr.value = address
        self.dut.i_imem_din.value = word
        self.dut.i_imem_wren.value = 1
        await self.tick()
        self.dut.i_imem_wren.value = 0

    async def load_image(self, words):
        for address, word in enumerate(words):
            await self.imem_write(address, word)

    async def expect_read(self, address, expected, what="read"):
        actual = await self.read(address)
        assert actual == expected, f"{what}: CSR {address:#04x} expected {expected:#06x}, got {actual:#06x}"

    async def expect_sticky(self, expected, what):
        """Checks CORE_STATUS[2] after one settling cycle (registered core and sync errors)."""
        await self.tick()
        actual = (await self.read(CORE_STATUS) >> 2) & 1
        assert actual == expected, f"{what}: CORE_STATUS[2] expected {expected}, got {actual}"

    async def clear_sticky(self):
        await self.write(CORE_STATUS, STATUS_STICKY)

    async def set_freeze(self, on):
        await self.write(CORE_CTRL, CORE_CTRL_FREEZE if on else 0)

    async def soft_reset(self):
        await self.write(CORE_CTRL, CORE_CTRL_SOFT_RESET)

    async def core_read(self, core, index):
        return await self.read(core_address(core, index))

    async def core_write(self, core, index, value):
        await self.write(core_address(core, index), value)

    async def expect_core(self, core, index, expected, what="read"):
        await self.expect_read(core_address(core, index), expected, f"{what} core {core}")

    async def wait_for(self, what, check, limit=WAIT_CYCLES):
        """Polls an async predicate once per cycle; fails if it does not hold within limit cycles."""
        for _ in range(limit + 1):
            if await check():
                return
            await self.tick()
        raise AssertionError(f"timed out after {limit} cycles waiting for {what}")

    async def wait_read(self, address, mask, value, what, limit=WAIT_CYCLES):
        async def check():
            return (await self.read(address)) & mask == value

        await self.wait_for(what, check, limit)

    async def wait_halted(self, core, what="halted"):
        await self.wait_read(core_address(core, SM_STATUS), SM_RUNNING, 0, f"core {core} {what}")

    async def wait_running(self, core, what="running"):
        await self.wait_read(core_address(core, SM_STATUS), SM_RUNNING, SM_RUNNING, f"core {core} {what}")

    async def run_core(self, core):
        await self.core_write(core, SM_CTRL, SM_CTRL_CONT_RUN)

    async def halt_core(self, core):
        """Local safe halt request (SM_CTRL=0) and wait for the instruction to drain."""
        await self.core_write(core, SM_CTRL, 0)
        await self.wait_halted(core, "after local halt")

    async def step_core(self, core):
        """Issue one STEP and wait for the core to halt again; STEP must read back as consumed."""
        await self.core_write(core, SM_CTRL, SM_CTRL_STEP)
        await self.wait_halted(core, "after STEP")
        await self.expect_core(core, SM_CTRL, 0, "STEP consumed")


async def setup(dut):
    bench = EngineBench(dut)
    await bench.reset()
    # IMEM is not reset (pem_imem), so start from a known NOP image.
    await bench.load_image([NOP] * 32)
    return bench


# -------------------- Global CSR bank --------------------

# Every address 0x00-0xFF reads its reset value.
@cocotb.test()
async def test_global_reads_return_reset_values_for_every_address(dut):
    bench = await setup(dut)
    for address in range(0x100):
        await bench.expect_read(address, reset_read_value(address), "reset")
    assert int(dut.o_all_cores_halted.value) == 1, "all cores halted after reset"


# Write effect per address class. Reserved 0x1F ignores
# writes with no error; unassigned 0x70-0xFF rejects and sets CORE_STATUS[2]. 0x60-0x6F is forwarded
# to the Link CSR port and is not rejected by the engine (see the test_link_csr_* tests).
@cocotb.test()
async def test_global_write_effects_by_address_class(dut):
    bench = await setup(dut)

    # CAPABILITIES is RO: write rejected, value kept.
    # assumption: CAPABILITIES write rejects and sets CORE_STATUS[2].
    await bench.write(CAPABILITIES, 0xFFFF)
    await bench.expect_sticky(1, "CAPABILITIES write")
    await bench.expect_read(CAPABILITIES, capabilities_value(), "after CAPABILITIES write")
    await bench.clear_sticky()

    # CORE_CTRL: freeze is readable; the soft-reset strobe reads zero.
    await bench.write(CORE_CTRL, CORE_CTRL_FREEZE)
    await bench.expect_read(CORE_CTRL, CORE_CTRL_FREEZE, "freeze written")
    await bench.write(CORE_CTRL, CORE_CTRL_SOFT_RESET)
    await bench.expect_read(CORE_CTRL, 0, "strobe clears freeze and reads zero")
    await bench.expect_sticky(0, "CORE_CTRL writes")

    # CORE_STATUS: bits 0-1 are live and ignore writes; bit 2 is clear, so W1C does nothing.
    await bench.write(CORE_STATUS, STATUS_ANY_STALLED | STATUS_ALL_HALTED)
    await bench.expect_read(CORE_STATUS, STATUS_ALL_HALTED, "live bits ignore writes")
    await bench.expect_sticky(0, "CORE_STATUS RO write")

    # SYNC_STATE is RO: the sync bank rejects the write and the flags do not change.
    # assumption: a write to a read-only sync register is rejected and sets the sticky bit.
    await bench.write(SYNC_STATE, 0xFF)
    await bench.expect_read(SYNC_STATE, 0, "SYNC_STATE after write")
    await bench.expect_sticky(1, "SYNC_STATE write")
    await bench.clear_sticky()

    # SYNC_SET / SYNC_CLEAR accepted while all cores halted.
    await bench.write(SYNC_SET, 0x01)
    await bench.expect_read(SYNC_STATE, 0x01, "SYNC_SET")
    await bench.write(SYNC_CLEAR, 0x01)
    await bench.expect_read(SYNC_STATE, 0x00, "SYNC_CLEAR")
    await bench.expect_sticky(0, "accepted SYNC mask writes")
    await bench.expect_read(SYNC_SET, 0, "SYNC_SET is WO")
    await bench.expect_read(SYNC_CLEAR, 0, "SYNC_CLEAR is WO")

    # SYNC_STATUS and GMT_STATUS: W1C with nothing latched leaves zero.
    await bench.write(SYNC_STATUS, 0x01)
    await bench.expect_read(SYNC_STATUS, 0, "SYNC_STATUS W1C with no collision")
    await bench.write(GMT_STATUS, 0x1F)
    await bench.expect_read(GMT_STATUS, 0, "GMT_STATUS W1C with no error")
    await bench.expect_sticky(0, "W1C writes with nothing latched")

    # PHY_MAP: the default build has PHY_TYPES all absent, so every map write hits the
    # slot check and sets INVALID_SELECTION. The map stays zero.
    # assumption: GMT errors stay in GMT_STATUS and do not set CORE_STATUS[2].
    for address in range(PHY_MAP, PHY_MAP + 20):
        await bench.write(address, phy_entry(0, 1))
        await bench.expect_read(GMT_STATUS, GMT_INVALID_SELECTION, f"PHY_MAP write {address:#04x}")
        await bench.expect_read(address, 0, "PHY_MAP unchanged")
        await bench.expect_sticky(0, f"GMT error at {address:#04x}")
        await bench.write(GMT_STATUS, GMT_INVALID_SELECTION)
        await bench.expect_read(GMT_STATUS, 0, "GMT_STATUS W1C")

    # PHY_TYPES: read-only, writes rejected with INVALID_SELECTION, value stays at the default 0.
    for address in PHY_TYPES:
        await bench.write(address, 0xFFFF)
        await bench.expect_read(GMT_STATUS, GMT_INVALID_SELECTION, f"PHY_TYPES write {address:#04x}")
        await bench.expect_read(address, 0, "PHY_TYPES unchanged")
        await bench.expect_sticky(0, f"GMT error at {address:#04x}")
        await bench.write(GMT_STATUS, GMT_INVALID_SELECTION)

    # Reserved 0x1F: no error, no effect.
    await bench.write(RESERVED, 0xFFFF)
    await bench.expect_read(RESERVED, 0, "reserved readback")
    await bench.expect_read(GMT_STATUS, 0, "reserved write reaches no GMT register")
    await bench.expect_sticky(0, "reserved write")

    # Link CSR 0x60-0x6F: forwarded, not rejected here, so no sticky bit with i_link_csr_error low.
    for address in range(LINK_FIRST, LINK_LAST + 1):
        await bench.write(address, 0xFFFF)
        await bench.expect_sticky(0, f"Link CSR write {address:#04x} is not rejected by the engine")

    # Unassigned 0x70-0xFF: read zero, write rejected and sets CORE_STATUS[2].
    for address in range(UNASSIGNED_FIRST, 0x100):
        await bench.write(address, 0xFFFF)
        await bench.expect_sticky(1, f"unassigned write {address:#04x}")
        await bench.expect_read(address, 0, "unassigned readback")
        await bench.clear_sticky()
        await bench.expect_sticky(0, f"W1C after unassigned {address:#04x}")


# CAPABILITIES fields. Assumption: write rejects and sets sticky.
@cocotb.test()
async def test_capabilities_fields_match_build_parameters(dut):
    bench = await setup(dut)
    value = await bench.read(CAPABILITIES)
    assert (value & 0xF) == NUM_CORES - 1, f"[3:0] NUM_CORES-1: got {value & 0xF}"
    assert ((value >> 4) & 0x1F) == NUM_PHY - 1, f"[8:4] NUM_PHY-1: got {(value >> 4) & 0x1F}"
    assert ((value >> 9) & 0x7) == 7, f"[11:9] eight VIOs: got {(value >> 9) & 0x7}"
    assert (value >> 12) == 0, f"[15:12] reserved: got {value >> 12:#x}"
    assert value == capabilities_value()

    await bench.write(CAPABILITIES, 0xFFFF)
    await bench.expect_read(CAPABILITIES, value, "after rejected write")
    await bench.expect_sticky(1, "CAPABILITIES write")


# CORE_CTRL[0] soft-reset strobe and the soft-reset contract.
@cocotb.test()
async def test_core_ctrl_soft_reset_strobe_reads_zero_and_resets_core(dut):
    bench = await setup(dut)
    await bench.core_write(0, X, 0x5A)  # configuration write needs a halted core
    await bench.run_core(0)
    await bench.wait_running(0)
    await bench.wait_for(
        "core 0 PC to leave 0",
        lambda: _nonzero_pc(bench, 0),
    )

    await bench.soft_reset()
    await bench.expect_read(CORE_CTRL, 0, "soft-reset strobe reads zero")
    await bench.wait_halted(0, "after soft reset")
    await bench.expect_core(0, SM_CTRL, 0, "soft reset clears CONT_RUN")
    await bench.expect_core(0, PC, 0, "soft reset loads INIT_PC")
    await bench.expect_core(0, X, 0, "soft reset clears X")


async def _nonzero_pc(bench, core):
    return (await bench.core_read(core, PC)) != 0


# CORE_CTRL[1] freeze and the halt/freeze rules.
@cocotb.test()
async def test_core_ctrl_freeze_halts_and_clearing_resumes(dut):
    bench = await setup(dut)
    await bench.run_core(0)
    await bench.wait_running(0)

    await bench.set_freeze(True)
    await bench.expect_read(CORE_CTRL, CORE_CTRL_FREEZE, "freeze readable")
    await bench.wait_halted(0, "under freeze")
    frozen_pc = await bench.core_read(0, PC)
    # Stability check: the frozen core must not advance over the observation window.
    for _ in range(STABLE_CYCLES):
        await bench.tick()
        assert (await bench.core_read(0, SM_STATUS)) & SM_RUNNING == 0, "frozen core reports running"
        assert await bench.core_read(0, PC) == frozen_pc, "frozen core advanced PC"

    await bench.set_freeze(False)
    await bench.expect_read(CORE_CTRL, 0, "freeze cleared")
    await bench.wait_running(0, "after freeze clears")
    await bench.wait_for(
        "core 0 PC to advance after resume",
        lambda: _pc_differs(bench, 0, frozen_pc),
    )


async def _pc_differs(bench, core, pc):
    return (await bench.core_read(core, PC)) != pc


# CORE_STATUS[0,1] live aggregates and SM_STATUS[0,1].
@cocotb.test()
async def test_core_status_live_halted_and_stalled_bits(dut):
    bench = await setup(dut)
    await bench.expect_read(CORE_STATUS, STATUS_ALL_HALTED, "all halted after reset")
    assert int(dut.o_all_cores_halted.value) == 1

    await bench.run_core(0)
    await bench.wait_running(0)
    await bench.expect_read(CORE_STATUS, 0, "running core: not all halted, not stalled")
    assert int(dut.o_all_cores_halted.value) == 0

    await bench.halt_core(0)
    await bench.expect_read(CORE_STATUS, STATUS_ALL_HALTED, "halted again")

    # WAIT on virtual pin 0 with no mapping (input reads zero) stalls the core.
    await bench.imem_write(0, wait_pin(0))
    await bench.run_core(0)
    await bench.wait_read(core_address(0, SM_STATUS), SM_STALLED, SM_STALLED, "core 0 stalls")
    await bench.expect_read(CORE_STATUS, STATUS_ANY_STALLED, "running and stalled")

    # Freeze drains the blocked instruction into FROZEN: halted, and still stalled.
    await bench.set_freeze(True)
    await bench.wait_halted(0, "frozen while blocked")
    await bench.expect_read(
        CORE_STATUS, STATUS_ALL_HALTED | STATUS_ANY_STALLED, "frozen blocked core is halted and stalled"
    )

    await bench.set_freeze(False)
    await bench.wait_running(0, "after freeze clears")
    await bench.expect_read(CORE_STATUS, STATUS_ANY_STALLED, "resumed, still waiting")

    await bench.soft_reset()
    await bench.expect_read(CORE_STATUS, STATUS_ALL_HALTED, "soft reset clears the stall")


# CORE_STATUS[2] sticky W1C and the "new error wins" rule.
@cocotb.test()
async def test_core_status_sticky_w1c_and_new_error_wins(dut):
    bench = await setup(dut)
    await bench.expect_read(CORE_STATUS, STATUS_ALL_HALTED, "sticky clear after reset")

    # PC is read-only, so this write is rejected by the core. The registered error sets the
    # sticky bit one edge after the write.
    await bench.core_write(0, PC, 0x05)
    await bench.expect_sticky(1, "rejected core write")
    await bench.expect_read(CORE_STATUS, STATUS_ALL_HALTED | STATUS_STICKY, "sticky set")

    await bench.clear_sticky()
    await bench.expect_sticky(0, "W1C clears sticky with no new error")

    # New error and W1C clear on consecutive edges: the registered error from the first write
    # arrives on the edge where CORE_STATUS is written, so the new error wins.
    await bench.core_write(0, PC, 0x05)
    await bench.clear_sticky()
    await bench.expect_sticky(1, "new error beats simultaneous W1C")
    await bench.tick(3)
    await bench.expect_sticky(1, "sticky held after the race")


# SYNC_SET/SYNC_CLEAR: accepted only with all cores halted or frozen.
# assumption: a mask write rejected while running sets CORE_STATUS[2].
@cocotb.test()
async def test_sync_mask_writes_gated_by_safe_halt(dut):
    bench = await setup(dut)
    await bench.write(SYNC_SET, 0xF0)
    await bench.expect_read(SYNC_STATE, 0xF0, "SYNC_SET while halted")
    await bench.expect_sticky(0, "accepted SYNC_SET")

    # Core 0 running, other cores halted: any running core blocks the mask writes.
    await bench.run_core(0)
    await bench.wait_running(0)
    await bench.write(SYNC_SET, 0x01)
    await bench.expect_read(SYNC_STATE, 0xF0, "SYNC_SET rejected while running")
    await bench.expect_sticky(1, "rejected SYNC_SET while running")
    await bench.clear_sticky()

    await bench.write(SYNC_CLEAR, 0xF0)
    await bench.expect_read(SYNC_STATE, 0xF0, "SYNC_CLEAR rejected while running")
    await bench.expect_sticky(1, "rejected SYNC_CLEAR while running")
    await bench.clear_sticky()

    # Halted again: the clear is accepted.
    await bench.halt_core(0)
    await bench.write(SYNC_CLEAR, 0x10)
    await bench.expect_read(SYNC_STATE, 0xE0, "SYNC_CLEAR accepted while halted")
    await bench.expect_sticky(0, "accepted SYNC_CLEAR")

    # Frozen with CONT_RUN still set: the set is accepted.
    await bench.run_core(0)
    await bench.set_freeze(True)
    await bench.wait_halted(0, "under freeze")
    await bench.write(SYNC_SET, 0x01)
    await bench.expect_read(SYNC_STATE, 0xE1, "SYNC_SET accepted while frozen")
    await bench.expect_sticky(0, "accepted SYNC_SET under freeze")


# GMT mapping writes need all cores safely halted.
# The first half is the case with CONT_RUN set, no freeze and no local halt.
# assumption: GMT errors stay in GMT_STATUS, CORE_STATUS[2] stays clear.
@cocotb.test()
async def test_gmt_mapping_write_gated_by_safe_halt_and_freeze(dut):
    bench = await setup(dut)
    entry = phy_entry(0, 1)

    # Continuous-run core with no freeze: rejected with WRITE_WHILE_RUNNING.
    await bench.run_core(0)
    await bench.wait_running(0)
    await bench.write(PHY_MAP, entry)
    await bench.expect_read(GMT_STATUS, GMT_WRITE_WHILE_RUNNING, "B1: CONT_RUN blocks mapping write")
    await bench.expect_read(PHY_MAP, 0, "rejected mapping not stored")
    await bench.expect_sticky(0, "GMT rejection")
    await bench.write(GMT_STATUS, GMT_WRITE_WHILE_RUNNING)
    await bench.expect_read(GMT_STATUS, 0, "W1C clears WRITE_WHILE_RUNNING")

    # After the local halt drains, the halt gate passes. The write then reaches the slot
    # check, which sets INVALID_SELECTION because the default PHY_TYPES are all absent.
    # The absence of WRITE_WHILE_RUNNING is the acceptance observation.
    await bench.halt_core(0)
    await bench.expect_core(0, SM_STATUS, SM_SAFE_IDLE | SM_FROZEN_IDLE, "drained halt")
    await bench.write(PHY_MAP, entry)
    await bench.expect_read(GMT_STATUS, GMT_INVALID_SELECTION, "accepted past halt gate")
    await bench.expect_sticky(0, "GMT error after local halt")
    await bench.write(GMT_STATUS, GMT_INVALID_SELECTION)
    await bench.expect_read(GMT_STATUS, 0, "W1C clears INVALID_SELECTION")

    # Under global freeze with CONT_RUN still set: passes the gate (frozen-idle), same observation.
    await bench.run_core(0)
    await bench.set_freeze(True)
    await bench.wait_halted(0, "under freeze")
    await bench.write(PHY_MAP, entry)
    await bench.expect_read(GMT_STATUS, GMT_INVALID_SELECTION, "accepted under freeze")
    await bench.expect_sticky(0, "GMT error under freeze")


# Blocking word for the frozen-retained helper: WAIT 1 IRQ flag 0. Flag 0 starts clear, so the core
# stalls. A pin WAIT cannot be released in the default build (no virtual input is mapped), so the
# flag wait is used: a programmer SYNC_SET on flag 0 releases it once the core resumes.
WAIT_FLAG0 = wait_irq(0)


async def expect_frozen_retained(bench, what):
    """Reads SM_STATUS of core 0 and checks the frozen-retained state from bits 9, 8 and 0."""
    status = await bench.core_read(0, SM_STATUS)
    assert status & SM_FROZEN_RETAINED, (
        f"{what}: core 0 is not frozen-retained, SM_STATUS={status:#06x} (expected bit 9, 0x200, set)"
    )
    assert status & SM_FROZEN_IDLE, (
        f"{what}: core 0 SM_STATUS={status:#06x} has frozen-idle bit 8 (0x100) clear"
    )
    assert not status & SM_RUNNING, f"{what}: core 0 reports running, SM_STATUS={status:#06x}"


async def freeze_retained_core0(bench):
    """Puts core 0 into STATE_FROZEN holding its blocked WAIT IRQ 0, and asserts SM_STATUS[9] is set."""
    await bench.imem_write(0, WAIT_FLAG0)
    await bench.run_core(0)
    await bench.wait_read(core_address(0, SM_STATUS), SM_STALLED, SM_STALLED, "core 0 stalls on WAIT IRQ 0")
    await bench.set_freeze(True)
    await bench.wait_halted(0, "frozen while blocked")
    await expect_frozen_retained(bench, "after freezing the blocked core")


async def _core_reads(bench, index, value):
    return (await bench.core_read(0, index)) == value


# A core frozen while retaining an instruction (SM_STATUS[9]) keeps IMEM and sync SET/CLEAR open,
# but GMT mapping writes are blocked until soft reset clears the instruction.
# assumption: frozen-retained core accepts IMEM and sync writes and rejects GMT writes.
@cocotb.test()
async def test_frozen_retained_core_blocks_gmt_but_allows_imem_and_sync(dut):
    bench = await setup(dut)
    await freeze_retained_core0(bench)

    # GMT: i_map_write_allowed is 0, so gpio_mapping_table.sv (request_errors) returns ERROR_RUNNING
    # before the slot check. GMT_STATUS reads ERROR_RUNNING as WRITE_WHILE_RUNNING (0x08). The
    # rejection does not set CORE_STATUS[2]. PHY_MAP reads zero in the default
    # build whether or not the write is stored, because no PHY is present; the error code is the
    # observation here.
    await bench.write(PHY_MAP, phy_entry(0, 1))
    await bench.expect_read(GMT_STATUS, GMT_WRITE_WHILE_RUNNING, "frozen-retained core blocks GMT write")
    await bench.expect_read(PHY_MAP, 0, "rejected mapping not stored")
    await bench.expect_sticky(0, "GMT rejection while frozen-retained")
    await bench.write(GMT_STATUS, GMT_WRITE_WHILE_RUNNING)
    await bench.expect_read(GMT_STATUS, 0, "W1C clears WRITE_WHILE_RUNNING")
    await expect_frozen_retained(bench, "after GMT rejection")

    # IMEM: the write goes to address 1 with no core bank addressed. The retained WAIT at address 0
    # is not re-read, so the word is observed only after resume, when the core fetches address 1.
    await bench.imem_write(1, set_instruction(SET_DEST_X, 17))
    await expect_frozen_retained(bench, "after IMEM write")

    # Sync: SET flags 0 and 1, then CLEAR flag 1. Flag 0 is the flag the retained WAIT is waiting on.
    await bench.write(SYNC_SET, 0x03)
    await bench.expect_read(SYNC_STATE, 0x03, "SYNC_SET accepted while frozen-retained")
    await bench.expect_sticky(0, "accepted SYNC_SET while frozen-retained")
    await bench.write(SYNC_CLEAR, 0x02)
    await bench.expect_read(SYNC_STATE, 0x01, "SYNC_CLEAR accepted while frozen-retained")
    await bench.expect_sticky(0, "accepted SYNC_CLEAR while frozen-retained")
    await expect_frozen_retained(bench, "after sync writes")

    # Release: clearing freeze resumes the core. WAIT 1 IRQ 0 sees flag 0 set, completes and
    # auto-clears it, then fetches the IMEM word written during the freeze.
    await bench.set_freeze(False)
    await bench.wait_for(
        "core 0 X = 17 after resume (IMEM word at address 1 fetched and executed)",
        lambda: _core_reads(bench, X, 17),
    )
    await bench.expect_read(SYNC_STATE, 0x00, "WAIT 1 consumed flag 0 on completion")
    await bench.expect_sticky(0, "WAIT clear with no collision")


# assumption: GMT mapping writes reopen once soft reset clears the retained instruction.
@cocotb.test()
async def test_gmt_write_accepted_after_frozen_retained_is_cleared(dut):
    bench = await setup(dut)
    await freeze_retained_core0(bench)

    # Soft reset (CORE_CTRL[0]) clears the retained instruction and the freeze, so SM_STATUS[9]
    # reads 0 and the core is safe-idle and frozen-idle again.
    await bench.soft_reset()
    await bench.expect_read(CORE_CTRL, 0, "soft-reset strobe reads zero")
    await bench.expect_core(0, SM_STATUS, SM_SAFE_IDLE | SM_FROZEN_IDLE, "SM_STATUS[9] clear after soft reset")

    # The GMT write passes the gate and reaches the slot check. With the default PHY_TYPES all
    # absent, that check sets INVALID_SELECTION (0x04), the same observation the GMT test uses as
    # its acceptance marker.
    await bench.write(PHY_MAP, phy_entry(0, 1))
    await bench.expect_read(GMT_STATUS, GMT_INVALID_SELECTION, "GMT write accepted after retained instruction cleared")
    await bench.expect_read(PHY_MAP, 0, "PHY_MAP unchanged in default build")
    await bench.expect_sticky(0, "GMT error after soft reset")


# Shared IMEM writes are dropped while any core runs.
@cocotb.test()
async def test_imem_write_dropped_while_core_running(dut):
    bench = await setup(dut)
    await bench.imem_write(0, set_instruction(SET_DEST_X, 17))
    await bench.run_core(0)
    await bench.wait_running(0)

    # Dropped: a different word for address 0 while the core runs.
    await bench.imem_write(0, set_instruction(SET_DEST_X, 14))

    await bench.halt_core(0)
    await bench.soft_reset()
    await bench.step_core(0)
    await bench.expect_core(0, X, 17, "original IMEM word executed")
    await bench.expect_core(0, PC, 1, "PC after one step")


# IMEM writes are dropped on a cycle where the CSR address selects a core bank.
@cocotb.test()
async def test_imem_write_dropped_when_core_bank_addressed(dut):
    bench = await setup(dut)
    await bench.imem_write(0, set_instruction(SET_DEST_X, 17))

    # All cores halted, but the CSR bus addresses core 0 (read of its X) on the write cycle.
    await bench.imem_write(0, set_instruction(SET_DEST_X, 14), csr_address=core_address(0, X))

    await bench.step_core(0)
    await bench.expect_core(0, X, 17, "IMEM write dropped on core-bank cycle")


# IMEM writes are accepted when all cores are halted and no core bank is addressed.
# The image is checked by stepping the core through it.
@cocotb.test()
async def test_imem_write_accepted_and_fetched_when_halted(dut):
    bench = await setup(dut)
    await bench.imem_write(0, set_instruction(SET_DEST_X, 17))
    await bench.imem_write(1, set_instruction(SET_DEST_Y, 14))

    await bench.step_core(0)
    await bench.expect_core(0, X, 17, "first word fetched")
    await bench.expect_core(0, Y, 0, "second word not yet executed")
    await bench.expect_core(0, PC, 1, "PC after first step")

    await bench.step_core(0)
    await bench.expect_core(0, Y, 14, "second word fetched")
    await bench.expect_core(0, PC, 2, "PC after second step")


# Core address 0x20 + 16*core + index reaches that core only.
@cocotb.test()
async def test_core_bank_routing_reaches_each_core(dut):
    bench = await setup(dut)
    cores = range(min(NUM_CORES, 4))
    for core in cores:
        await bench.core_write(core, X, 0x40 + core)
    for core in cores:
        await bench.expect_core(core, X, 0x40 + core, "routed write")
        await bench.expect_core(core, Y, 0, "neighbouring register untouched")
        await bench.expect_core(core, SM_STATUS, SM_SAFE_IDLE | SM_FROZEN_IDLE, "status of addressed core")
    await bench.expect_sticky(0, "routed writes are accepted")


# Banks at or above NUM_CORES do not exist; writes reject and set CORE_STATUS[2].
# Core 4 is not programmer-addressable, so only banks below 4 are checked.
@cocotb.test(skip=NUM_CORES >= 4)
async def test_missing_core_banks_reject_writes_and_read_zero(dut):
    bench = await setup(dut)
    for bank in range(NUM_CORES, 4):
        address = core_address(bank, X)
        await bench.write(address, 0x55)
        await bench.expect_sticky(1, f"write to missing bank {bank}")
        await bench.expect_read(address, 0, f"missing bank {bank} reads zero")
        await bench.clear_sticky()
        await bench.expect_sticky(0, f"W1C after missing bank {bank}")
    await bench.expect_core(0, X, 0, "existing core untouched")


# Full reset. Assumption: it clears freeze and sticky.
@cocotb.test()
async def test_full_reset_clears_freeze_and_sticky(dut):
    bench = await setup(dut)
    await bench.set_freeze(True)
    await bench.write(CAPABILITIES, 0xFFFF)
    await bench.expect_sticky(1, "sticky set before reset")
    await bench.expect_read(CORE_CTRL, CORE_CTRL_FREEZE, "freeze set before reset")
    await bench.expect_read(CORE_STATUS, STATUS_ALL_HALTED | STATUS_STICKY, "status before reset")

    await bench.reset()
    await bench.expect_read(CORE_CTRL, 0, "full reset clears freeze")
    await bench.expect_read(CORE_STATUS, STATUS_ALL_HALTED, "full reset clears sticky")


# -------------------- Link CSR port, core FIFO endpoints, soft-reset strobe --------------------

def rx_byte(core):
    return (0x5E + 0x31 * core) & 0xFF


def tx_byte(core):
    return (0x71 + 0x3B * core) & 0xFF


async def expect_link_write(bench, address, value, what):
    """A write to a Link address strobes o_link_csr_wren for exactly its own cycle, with
    o_link_csr_addr = address[3:0] and o_link_csr_din = value. The engine does not reject it."""
    mark = bench.mark()
    await bench.write(address, value)
    await bench.tick(2)
    strobes = [record for record in bench.since(mark) if record["link_wren"]]
    assert len(strobes) == 1, f"{what}: o_link_csr_wren high on {len(strobes)} cycles for CSR {address:#04x}, expected 1"
    assert strobes[0]["link_addr"] == address & 0xF, (
        f"{what}: o_link_csr_addr {strobes[0]['link_addr']} for CSR {address:#04x}, expected {address & 0xF}"
    )
    assert strobes[0]["link_din"] == value, (
        f"{what}: o_link_csr_din {strobes[0]['link_din']:#06x} for CSR {address:#04x}, expected {value:#06x}"
    )
    await bench.expect_sticky(0, f"{what}: Link write {address:#04x} is not rejected by the engine")


# 0x60-0x6F writes are forwarded for exactly one cycle with the right address and
# data. No address outside the range strobes the Link port, and nothing strobes it while rst is high.
@cocotb.test()
async def test_link_csr_forwarding_wren_addr_din_and_negative_cases(dut):
    bench = await setup(dut)
    for address in range(LINK_FIRST, LINK_LAST + 1):
        await expect_link_write(bench, address, (0x3C5A ^ (address * 0x0101)) & 0xFFFF, "forwarded write")

    for address in range(0x100):
        if LINK_FIRST <= address <= LINK_LAST:
            continue
        mark = bench.mark()
        await bench.write(address, 0)
        assert not any(record["link_wren"] for record in bench.since(mark)), (
            f"o_link_csr_wren strobed for CSR {address:#04x}, outside 0x60-0x6F"
        )
    await bench.clear_sticky()
    await bench.expect_sticky(0, "sweep outside 0x60-0x6F cleared")

    # A Link address and a write strobe during reset must not reach the Link port.
    mark = bench.mark()
    dut.rst.value = 1
    dut.i_csr_addr.value = LINK_FIRST
    dut.i_csr_din.value = 0x1234
    dut.i_csr_wren.value = 1
    await bench.tick(2)
    dut.rst.value = 0
    dut.i_csr_wren.value = 0
    window = bench.since(mark)
    assert any(record["rst"] for record in window), "reset window was not observed"
    assert not any(record["link_wren"] for record in window), "o_link_csr_wren strobed during rst"


# i_link_csr_dout appears on o_csr_dout for 0x60-0x6F only. Every other address
# keeps its own readback.
@cocotb.test()
async def test_link_csr_readback_only_in_0x60_to_0x6f(dut):
    bench = await setup(dut)
    dut.i_link_csr_dout.value = LINK_READBACK
    for address in range(0x100):
        expected = LINK_READBACK if LINK_FIRST <= address <= LINK_LAST else reset_read_value(address)
        await bench.expect_read(address, expected, "readback with i_link_csr_dout driven")
    await bench.expect_sticky(0, "Link readback does not set CORE_STATUS[2]")
    dut.i_link_csr_dout.value = 0
    await bench.expect_read(LINK_FIRST, 0, "Link readback returns to 0 with i_link_csr_dout low")


# i_link_csr_error sets CORE_STATUS[2] with no CSR write, and W1C clears it.
# The error is ORed like the core and sync errors, so an error on the W1C edge wins.
@cocotb.test()
async def test_link_csr_error_sets_sticky_and_w1c_clears(dut):
    bench = await setup(dut)
    await bench.expect_sticky(0, "sticky clear after reset")

    dut.i_link_csr_error.value = 1
    await bench.tick()
    dut.i_link_csr_error.value = 0
    await bench.expect_read(CORE_STATUS, STATUS_ALL_HALTED | STATUS_STICKY, "i_link_csr_error sets sticky")

    await bench.clear_sticky()
    await bench.expect_sticky(0, "W1C clears the Link error")

    dut.i_link_csr_error.value = 1
    await bench.clear_sticky()
    dut.i_link_csr_error.value = 0
    await bench.expect_sticky(1, "Link error on the W1C edge sets sticky")


# Link CSR writes are not gated by core state, so they are accepted while cores run
# and while the array is frozen.
@cocotb.test()
async def test_link_csr_writes_not_gated_by_core_state(dut):
    bench = await setup(dut)
    for core in range(NUM_CORES):
        await bench.run_core(core)
        await bench.wait_running(core)
    for address in (LINK_FIRST, LINK_FIRST + 1, LINK_LAST):
        await expect_link_write(bench, address, 0x2A + address, "written while every core runs")

    await bench.set_freeze(True)
    for core in range(NUM_CORES):
        await bench.wait_halted(core, "under freeze")
    assert int(dut.o_all_cores_halted.value) == 1, "all cores halted under freeze"
    for address in (LINK_FIRST, LINK_FIRST + 1, LINK_LAST):
        await expect_link_write(bench, address, 0x14 + address, "written while frozen")


# with RX space, a NOBLOCK PUSH offers the ISR byte on o_rx_fifo_data for the pushing
# core only, and clears the ISR. With no RX space it discards the ISR and pulses o_rx_drop_event for that core.
@cocotb.test()
async def test_rx_path_nonblocking_push_offers_byte_or_pulses_drop(dut):
    bench = await setup(dut)
    await bench.imem_write(0, PUSH_NOBLOCK)

    bench.set_rx_ready(ALL_CORES)
    for core in range(NUM_CORES):
        await bench.core_write(core, ISR, rx_byte(core))
        mark = bench.mark()
        await bench.step_core(core)
        window = bench.since(mark)
        assert pulse_cores(window, "rx_valid") == {core}, (
            f"core {core}: RX offer went to cores {sorted(pulse_cores(window, 'rx_valid'))}"
        )
        assert pulses(window, "rx_valid", core) == 1, f"core {core}: o_rx_fifo_valid not a single-cycle offer"
        assert pulse_cores(window, "drop") == set(), f"core {core}: o_rx_drop_event pulsed with RX space"
        offers = [record for record in window if cycle_bit(record, "rx_valid", core)]
        assert (offers[0]["rx_data"] >> (8 * core)) & 0xFF == rx_byte(core), (
            f"core {core}: o_rx_fifo_data carried {(offers[0]['rx_data'] >> (8 * core)) & 0xFF:#04x}"
        )
        await bench.expect_core(core, ISR, 0, "PUSH clears ISR")

    # Fresh PCs (a soft reset rewinds every core to address 0), then no RX space.
    await bench.soft_reset()
    bench.set_rx_ready(0)
    for core in range(NUM_CORES):
        await bench.core_write(core, ISR, rx_byte(core) ^ 0xFF)
        mark = bench.mark()
        await bench.step_core(core)
        window = bench.since(mark)
        assert pulse_cores(window, "drop") == {core}, (
            f"core {core}: o_rx_drop_event pulsed for cores {sorted(pulse_cores(window, 'drop'))}"
        )
        assert pulses(window, "drop", core) == 1, f"core {core}: o_rx_drop_event not a single-cycle pulse"
        assert not any(record["rx_valid"] for record in window), f"core {core}: dropped PUSH still offered a byte"
        await bench.expect_core(core, ISR, 0, "dropped PUSH discards ISR")
    bench.set_rx_ready(ALL_CORES)
    await bench.expect_sticky(0, "RX offers and drops do not set CORE_STATUS[2]")


# a byte on i_tx_fifo_data with i_tx_fifo_valid is consumed by a blocking PULL (one
# o_tx_fifo_ready pulse for that core) and lands in that core's OSR. A NOBLOCK PULL with no byte copies X into
# OSR and pulses o_tx_fallback_event without consuming anything.
@cocotb.test()
async def test_tx_path_pull_consumes_byte_and_nonblocking_pull_falls_back(dut):
    bench = await setup(dut)
    await bench.imem_write(0, PULL_BLOCK)
    for core in range(NUM_CORES):
        bench.set_tx(core, tx_byte(core))
        mark = bench.mark()
        await bench.step_core(core)
        window = bench.since(mark)
        bench.set_tx(core, None)
        assert pulse_cores(window, "tx_ready") == {core}, (
            f"core {core}: o_tx_fifo_ready went to cores {sorted(pulse_cores(window, 'tx_ready'))}"
        )
        assert pulses(window, "tx_ready", core) == 1, f"core {core}: o_tx_fifo_ready not a single-cycle consume"
        assert pulse_cores(window, "fallback") == set(), f"core {core}: fallback pulsed with a byte present"
        await bench.expect_core(core, OSR, tx_byte(core), "PULL moved the TX byte into OSR")
        await bench.expect_core(core, SHIFT_COUNT, 0x00, "PULL clears OSR_COUNT")

    await bench.soft_reset()
    await bench.imem_write(0, PULL_NOBLOCK)
    for core in range(NUM_CORES):
        await bench.core_write(core, X, 0x40 + core)
        mark = bench.mark()
        await bench.step_core(core)
        window = bench.since(mark)
        assert pulse_cores(window, "fallback") == {core}, (
            f"core {core}: o_tx_fallback_event went to cores {sorted(pulse_cores(window, 'fallback'))}"
        )
        assert pulses(window, "fallback", core) == 1, f"core {core}: o_tx_fallback_event not a single-cycle pulse"
        assert pulse_cores(window, "tx_ready") == set(), "NOBLOCK PULL with no byte consumed a TX byte"
        await bench.expect_core(core, OSR, 0x40 + core, "fallback copies X into OSR")
        await bench.expect_core(core, SHIFT_COUNT, 0x00, "fallback clears OSR_COUNT")
    await bench.expect_sticky(0, "TX consumes and fallbacks do not set CORE_STATUS[2]")


# each CORE_CTRL[0]=1 write strobes o_soft_reset for exactly one cycle. Writes that do
# not set bit 0, and a full reset, do not strobe it.
@cocotb.test()
async def test_soft_reset_strobe_one_cycle_per_core_ctrl_reset_write(dut):
    bench = await setup(dut)

    async def strobes(action):
        mark = bench.mark()
        await action()
        await bench.tick(3)
        return sum(1 for record in bench.since(mark) if record["soft_reset"])

    async def two_soft_resets():
        await bench.soft_reset()
        await bench.soft_reset()

    assert await strobes(bench.soft_reset) == 1, "one CORE_CTRL[0] write strobes once"
    assert await strobes(two_soft_resets) == 2, "back-to-back CORE_CTRL[0] writes strobe twice"
    assert await strobes(lambda: bench.write(CORE_CTRL, CORE_CTRL_FREEZE)) == 0, "freeze-only write does not strobe"
    assert await strobes(lambda: bench.write(CORE_CTRL, 0)) == 0, "clearing write does not strobe"
    assert await strobes(lambda: bench.write(CORE_CTRL, CORE_CTRL_SOFT_RESET | CORE_CTRL_FREEZE)) == 1, (
        "CORE_CTRL[0] with freeze set strobes once"
    )
    await bench.set_freeze(False)

    mark = bench.mark()
    await bench.reset()
    await bench.tick(2)
    window = bench.since(mark)
    assert any(record["rst"] for record in window), "reset window was not observed"
    assert not any(record["soft_reset"] for record in window), "o_soft_reset strobed on full reset"

    # A CORE_CTRL[0] write presented during reset is ignored.
    mark = bench.mark()
    dut.rst.value = 1
    dut.i_csr_addr.value = CORE_CTRL
    dut.i_csr_din.value = CORE_CTRL_SOFT_RESET
    dut.i_csr_wren.value = 1
    await bench.tick(2)
    dut.rst.value = 0
    dut.i_csr_wren.value = 0
    assert not any(record["soft_reset"] for record in bench.since(mark)), "o_soft_reset strobed during rst"
