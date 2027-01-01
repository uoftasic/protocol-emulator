"""Black-box GPIO Mapping Table checks; expectations follow its public contract.

All Python tests, fixtures, lint and matrix helpers for this block live here.
Simulation uses the actual table and optional core/array/divider RTL.
"""

from itertools import combinations
from pathlib import Path
import argparse
import os
import random
import re
import shlex
import subprocess
import sys
import xml.etree.ElementTree as ET


TEST_DIR = Path(__file__).resolve().parent
ENGINE_DIR = TEST_DIR.parents[2] / "src/L1-PEm-system/L2-PEm-engine"
TABLE_SOURCE = ENGINE_DIR / "L3-GPIO-mapping-table/gpio_mapping_table.sv"
NUM_CORES = int(os.environ.get("GPIO_NUM_CORES", "4"))
NUM_PHY = int(os.environ.get("GPIO_NUM_PHY", "18"))
LAYOUT = os.environ.get("GPIO_PHY_LAYOUT", "mixed")
INTEGRATION = os.environ.get("GPIO_TEST_MODE") == "integration"
CORE_ID_WIDTH = max(1, (NUM_CORES - 1).bit_length())
ENABLE = 1 << (CORE_ID_WIDTH + 3)
STATUS, MAP_BASE, TYPES_BASE = 7, 8, 28
BUSY, DUPLICATE, SELECTION, RUNNING_WRITE, BUSY_WRITE = 1, 2, 4, 8, 16
ERRORS = 30
PERIOD_PS, SETTLE_PS = 10000, 1


def pin_types(count, layout):
    values = {"absent": (0,), "input": (1,), "output": (2,),
              "bidirectional": (3,), "mixed": (1, 2, 3, 0)}[layout]
    return [values[pin % len(values)] for pin in range(count)]


TYPES = pin_types(NUM_PHY, LAYOUT)
PRESENT = [pin for pin, kind in enumerate(TYPES) if kind]
INPUTS = [pin for pin, kind in enumerate(TYPES) if kind in (1, 3)]
OUTPUTS = [pin for pin, kind in enumerate(TYPES) if kind in (2, 3)]


def pack(values, width):
    return sum(value << (index * width) for index, value in enumerate(values))


def entry(core, vio, enabled=True):
    return (ENABLE if enabled else 0) | (core << 3) | vio


def checked_run(command, **kwargs):
    result = subprocess.run(command, cwd=TEST_DIR, check=False, **kwargs)
    if result.returncode:
        raise RuntimeError(f"Command failed ({result.returncode}): {shlex.join(command)}")
    return result


def check_results(path):
    cases = ET.parse(path).getroot().findall(".//testcase")
    failures = [case.attrib.get("name") for case in cases
                if case.find("failure") is not None or case.find("error") is not None]
    if not cases or failures:
        raise RuntimeError(f"Invalid/failing results {path}: {failures}")
    skipped = sum(case.find("skipped") is not None for case in cases)
    return {"passed": len(cases) - skipped, "skipped": skipped}


def regression(destination):
    destination = Path(destination).resolve()
    make = shlex.split(os.environ.get("MAKE", "make"))
    cases = {}
    failed = False
    result_paths = [
        TEST_DIR / f"sim_build/{mode}_{NUM_CORES}_{NUM_PHY}_{LAYOUT}/results.xml"
        for mode in ("standalone", "integration")
    ]
    if destination in result_paths:
        raise RuntimeError("Combined results must have a separate path from fixture results.")
    destination.unlink(missing_ok=True)

    def priority(case):
        if case.find("failure") is not None or case.find("error") is not None:
            return 2
        return 0 if case.find("skipped") is not None else 1

    for mode, result_path in zip(("standalone", "integration"), result_paths):
        result_path.parent.mkdir(parents=True, exist_ok=True)
        result_path.unlink(missing_ok=True)
        command = make + [
            "sim",
            f"TEST_MODE={mode}",
            f"NUM_CORES={NUM_CORES}",
            f"NUM_PHY={NUM_PHY}",
            f"PHY_LAYOUT={LAYOUT}",
            f"COCOTB_RESULTS_FILE={result_path}",
        ]
        # Preserve recursive Make's jobserver descriptors for parallel shared runs.
        result = subprocess.run(command, cwd=TEST_DIR, check=False, close_fds=False)
        failed |= result.returncode != 0
        try:
            fixture_cases = ET.parse(result_path).getroot().findall(".//testcase")
            if not fixture_cases:
                raise ValueError("The simulator reported no test cases.")
        except (OSError, ET.ParseError, ValueError) as error:
            fixture_cases = []
            diagnostic = str(error)
        else:
            diagnostic = f"Recursive Make exited with status {result.returncode}."

        if not fixture_cases or (result.returncode and not any(
            priority(case) == 2 for case in fixture_cases
        )):
            failed = True
            case = ET.Element("testcase", name=f"{mode}_runner", classname="gpio_mapping_table.runner", time="0")
            ET.SubElement(case, "error", message=diagnostic).text = diagnostic
            fixture_cases.append(case)

        for case in fixture_cases:
            key = (case.get("classname", ""), case.get("name", ""))
            previous = cases.get(key)
            if previous is None or priority(case) > priority(previous):
                cases[key] = case

    # Each mode skips the other fixture's tests; retain its executed result once.
    failures = sum(case.find("failure") is not None for case in cases.values())
    errors = sum(case.find("error") is not None for case in cases.values())
    skipped = sum(case.find("skipped") is not None for case in cases.values())
    attributes = {
        "tests": str(len(cases)),
        "failures": str(failures),
        "errors": str(errors),
        "skipped": str(skipped),
        "time": str(sum(float(case.get("time", "0")) for case in cases.values())),
    }
    root = ET.Element("testsuites", name="gpio_mapping_table", **attributes)
    suite = ET.SubElement(root, "testsuite", name="gpio_mapping_table", **attributes)
    suite.extend(cases.values())
    ET.indent(root, space="  ")
    destination.parent.mkdir(parents=True, exist_ok=True)
    destination.write_text(ET.tostring(root, encoding="unicode") + "\n\n")
    print(
        f"GPIO Mapping Table regression: {len(cases) - failures - errors - skipped} passed, "
        f"{failures + errors} failed, {skipped} skipped; results: {destination}",
        flush=True,
    )
    return int(failed or failures or errors)


def matrix():
    configurations = [(4, 18, "mixed"), (1, 1, "bidirectional"), (3, 5, "mixed"),
                      (5, 18, "mixed"), (8, 20, "mixed"), (256, 20, "mixed")]
    configurations += [(4, 18, layout) for layout in ("absent", "input", "output", "bidirectional")]
    make = shlex.split(os.environ.get("MAKE", "make"))
    for cores, pins, layout in configurations:
        result = TEST_DIR / f"sim_build/standalone_{cores}_{pins}_{layout}/matrix-results.xml"
        command = make + ["sim", f"NUM_CORES={cores}", f"NUM_PHY={pins}", f"PHY_LAYOUT={layout}",
                          "TEST_MODE=standalone", f"COCOTB_RESULTS_FILE={result}", "COCOTB_TEST_FILTER="]
        if cores == 256:
            command[-1] = "COCOTB_TEST_FILTER='test_reset_and_csr_reads|test_all_core_ids_and_vios|test_distinct_full_core_ids|test_duplicate_pairs'"
        checked_run(command)
        print(f"MATRIX {cores} cores / {pins} pins / {layout}: {check_results(result)}", flush=True)


def parameter_checks():
    build = TEST_DIR / "sim_build/parameter_checks"
    build.mkdir(parents=True, exist_ok=True)
    for cores, pins, diagnostic in [(0, 18, "NUM_CORES"), (257, 18, "NUM_CORES"),
                                     (4, 0, "NUM_PHY"), (4, 21, "NUM_PHY")]:
        image = build / f"invalid_{cores}_{pins}.vvp"
        checked_run(["iverilog", "-g2012", "-s", "gpio_mapping_table",
                     f"-Pgpio_mapping_table.NUM_CORES={cores}",
                     f"-Pgpio_mapping_table.NUM_PHY={pins}", "-o", str(image), str(TABLE_SOURCE)],
                    capture_output=True, text=True)
        result = subprocess.run(["vvp", str(image)], capture_output=True, text=True, check=False)
        output = result.stdout + result.stderr
        (build / f"invalid_{cores}_{pins}.log").write_text(output)
        assert result.returncode and f"{diagnostic} must be in the range" in output, output
        print(f"PARAMETERS {cores}/{pins}: expected {diagnostic} rejection", flush=True)


def lint():
    build = TEST_DIR / "sim_build/lint"
    build.mkdir(parents=True, exist_ok=True)
    executable = shlex.split(os.environ.get("VERILATOR", "verilator"))
    configurations = [(4, 18, "mixed"), (1, 1, "bidirectional"), (3, 5, "mixed"),
                      (5, 18, "mixed"), (8, 20, "mixed"), (256, 20, "mixed")]
    configurations += [(4, 18, kind) for kind in ("absent", "input", "output", "bidirectional")]
    for cores, pins, layout in configurations:
        command = executable + ["--lint-only", "--Wall", "-Wno-fatal", "--top-module", "gpio_mapping_table",
                                "--Mdir", str(build / f"obj_{cores}_{pins}_{layout}"),
                                f"-GNUM_CORES={cores}", f"-GNUM_PHY={pins}",
                                f"-GPHY_TYPES={2*pins}'h{pack(pin_types(pins, layout), 2):x}", str(TABLE_SOURCE)]
        result = subprocess.run(command, capture_output=True, text=True, check=False)
        output = result.stdout + result.stderr
        (build / f"{cores}_{pins}_{layout}.log").write_text(output)
        warnings = re.findall(r"%Warning-([^:]+):[^\n]*\n?(?:[^%]*)(?=%|\Z)", output)
        blocks = re.findall(r"%Warning-[\s\S]*?(?=%Warning-|%Error|\Z)", output)
        # Fixed absent/output/input pad capabilities intentionally leave port bits unused.
        expected = {"i_phy_in", "i_virt_out", "i_virt_outen", "synchronized_input"}
        unexpected = [block for block in blocks if "Warning-UNUSEDSIGNAL:" not in block or
                      not any(f"'{name}'" in block for name in expected)]
        if result.returncode or unexpected:
            raise RuntimeError(output)
        print(f"LINT {cores}/{pins}/{layout}: {len(warnings)} fixed-type unused-signal advisories", flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    action = parser.add_mutually_exclusive_group(required=True)
    action.add_argument("--phy-types", nargs=2, metavar=("COUNT", "LAYOUT"))
    action.add_argument("--matrix", action="store_true")
    action.add_argument("--parameter-checks", action="store_true")
    action.add_argument("--lint", action="store_true")
    action.add_argument("--regression", metavar="RESULTS_XML")
    args = parser.parse_args()
    if args.phy_types:
        count, layout = args.phy_types
        print(f"{2*int(count)}'h{pack(pin_types(int(count), layout), 2):x}")
    elif args.matrix:
        matrix()
    elif args.parameter_checks:
        parameter_checks()
    elif args.regression:
        return regression(args.regression)
    else:
        lint()
    return 0


if __name__ == "__main__":
    sys.exit(main())


import cocotb
from cocotb.clock import Clock
from cocotb.triggers import FallingEdge, RisingEdge, Timer


class MappingTableBench:
    def __init__(self, dut):
        self.dut = dut
        self.cycles = 0
        self.maps = [(False, 0, 0) for _ in range(NUM_PHY)]
        self.samples = [0, 0]
        self.trace = []
        self.program = [0xA042] * 32
        names = ["clk", "rst", "i_csr_addr", "i_csr_din", "i_csr_wren",
                 "i_map_write_allowed", "i_phy_in"]
        if INTEGRATION:
            names += ["i_global_freeze", "i_core_soft_reset", "i_core_csr_addr", "i_core_csr_din",
                      "i_core_csr_wren", "i_imem_din", "i_tx_fifo_data", "i_tx_fifo_valid", "i_rx_fifo_ready"]
        else:
            names += ["i_virt_out", "i_virt_outen"]
        for name in names:
            getattr(dut, name).value = 0
        self.clock = Clock(dut.clk, 10, unit="ns")
        self.clock.start(start_high=False)
        self.monitor = cocotb.start_soon(self.monitor_edges())

    async def monitor_edges(self):
        while True:
            await RisingEdge(self.dut.clk)
            resetting = int(self.dut.rst.value)
            raw = int(self.dut.i_phy_in.value)
            self.samples = [0, 0] if resetting else [self.samples[-1], raw]
            await Timer(SETTLE_PS, unit="ps")
            self.cycles += 1
            if INTEGRATION:
                addresses = int(self.dut.o_imem_addr.value)
                self.dut.i_imem_din.value = pack(
                    [self.program[(addresses >> (core * 5)) & 31] for core in range(NUM_CORES)], 16)
            self.trace.append((self.cycles, int(self.dut.o_mapping_hold.value),
                               int(self.dut.o_csr_error.value), int(self.dut.o_virt_in.value),
                               int(self.dut.o_phy_out.value), int(self.dut.o_phy_outen.value)))

    async def tick(self, count=1):
        for _ in range(count):
            await RisingEdge(self.dut.clk)
            await Timer(3 * SETTLE_PS, unit="ps")

    async def reset(self):
        await FallingEdge(self.dut.clk)
        self.dut.rst.value = 1
        self.dut.i_csr_wren.value = 0
        self.dut.i_map_write_allowed.value = 0
        if INTEGRATION:
            self.dut.i_core_csr_wren.value = 0
            self.dut.i_global_freeze.value = 1
        await self.tick(2)
        await FallingEdge(self.dut.clk)
        self.dut.rst.value = 0
        self.dut.i_map_write_allowed.value = 1
        self.maps = [(False, 0, 0) for _ in range(NUM_PHY)]
        await Timer(SETTLE_PS, unit="ps")

    async def read(self, address):
        self.dut.i_csr_addr.value = address
        await Timer(SETTLE_PS, unit="ps")
        return int(self.dut.o_csr_dout.value)

    async def write(self, address, data, error=False, hold=None, keep=False):
        await FallingEdge(self.dut.clk)
        self.dut.i_csr_addr.value = address
        self.dut.i_csr_din.value = data
        self.dut.i_csr_wren.value = 1
        await Timer(SETTLE_PS, unit="ps")
        if hold is not None:
            assert int(self.dut.o_mapping_hold.value) == hold
        await self.tick()
        assert int(self.dut.o_csr_error.value) == error, (address, data, await self.read(STATUS))
        accepted_cycle = self.cycles
        if not keep:
            self.dut.i_csr_wren.value = 0
            await Timer(SETTLE_PS, unit="ps")
        return accepted_cycle

    async def map(self, pin, core=0, vio=0, duplicate=False, reserved=0):
        old = await self.read(MAP_BASE + pin)
        start = await self.write(MAP_BASE + pin, entry(core, vio) | reserved, hold=1)
        assert (await self.read(STATUS)) & BUSY
        assert await self.read(MAP_BASE + pin) == old
        for index in range(1, NUM_PHY + 1):
            await self.tick()
            assert self.cycles == start + index
            status = await self.read(STATUS)
            if index < NUM_PHY:
                assert status & BUSY
                assert int(self.dut.o_mapping_hold.value) == 1
                assert await self.read(MAP_BASE + pin) == old
                self.check_routing()
            else:
                assert not status & BUSY
                assert int(self.dut.o_mapping_hold.value) == 0
                assert int(self.dut.o_csr_error.value) == duplicate
                if duplicate:
                    assert status & DUPLICATE
                    assert await self.read(MAP_BASE + pin) == old
                else:
                    self.maps[pin] = (True, core, vio)
                    assert await self.read(MAP_BASE + pin) == entry(core, vio)
                self.check_routing()

    async def disable(self, pin, fields=0):
        enabled, core, vio = self.maps[pin]
        await self.write(MAP_BASE + pin, fields & ~ENABLE, hold=1)
        self.maps[pin] = (False, core, vio)
        assert await self.read(MAP_BASE + pin) == entry(core, vio, False)
        assert not (await self.read(STATUS)) & BUSY
        assert not int(self.dut.o_mapping_hold.value)
        self.check_routing()

    def check_routing(self):
        output = int(getattr(self.dut, "o_array_virt_out" if INTEGRATION else "i_virt_out").value)
        direction = int(getattr(self.dut, "o_array_virt_outen" if INTEGRATION else "i_virt_outen").value)
        expected_input = expected_output = expected_enable = 0
        for pin, (enabled, core, vio) in enumerate(self.maps):
            kind = TYPES[pin]
            key = 8 * core + vio
            if kind == 2:
                expected_enable |= 1 << pin
            if not enabled:
                continue
            if kind in (1, 3):
                expected_input |= ((self.samples[0] >> pin) & 1) << key
            drive = kind == 2 or (kind == 3 and ((direction >> key) & 1))
            if drive:
                expected_enable |= 1 << pin
                expected_output |= ((output >> key) & 1) << pin
        assert int(self.dut.o_virt_in.value) == expected_input
        assert int(self.dut.o_phy_out.value) == expected_output
        assert int(self.dut.o_phy_outen.value) == expected_enable

    async def core_read(self, core, address):
        self.dut.i_core_csr_addr.value = address
        await Timer(SETTLE_PS, unit="ps")
        return (int(self.dut.o_core_csr_dout.value) >> (16 * core)) & 0xFFFF

    async def core_write(self, core, address, data):
        await FallingEdge(self.dut.clk)
        self.dut.i_core_csr_addr.value = address
        self.dut.i_core_csr_din.value = data
        self.dut.i_core_csr_wren.value = 1 << core
        await self.tick()
        assert not int(self.dut.o_core_csr_error.value)
        self.dut.i_core_csr_wren.value = 0

    async def establish_permission(self):
        self.dut.i_global_freeze.value = 1
        for core in range(NUM_CORES):
            assert not (await self.core_read(core, 1)) & 1
            assert not (await self.core_read(core, 0)) & 1
        self.dut.i_map_write_allowed.value = 1


async def setup(dut):
    bench = MappingTableBench(dut)
    await bench.reset()
    return bench


@cocotb.test(skip=INTEGRATION)
async def test_reset_and_csr_reads(dut):
    b = await setup(dut)
    for address in range(32):
        expected = pack((TYPES + [0] * 20)[(address - TYPES_BASE) * 8:(address - TYPES_BASE + 1) * 8], 2) \
            if TYPES_BASE <= address <= 30 else 0
        assert await b.read(address) == expected, (address, expected)
    b.check_routing()
    await b.write(0, 0xFFFF, error=True, hold=0)
    assert await b.read(STATUS) == SELECTION
    await b.reset()
    assert await b.read(STATUS) == 0
    assert not int(dut.o_csr_error.value)
    assert not int(dut.o_mapping_hold.value)
    b.check_routing()


@cocotb.test(skip=INTEGRATION or not PRESENT)
async def test_all_core_ids_and_vios(dut):
    b = await setup(dut)
    upper = 0xFFFF & ~((ENABLE << 1) - 1)
    representatives = [next(pin for pin in PRESENT if TYPES[pin] == kind)
                       for kind in sorted({TYPES[pin] for pin in PRESENT})]
    for pin in representatives:
        for core in range(NUM_CORES):
            for vio in range(8):
                key = core * 8 + vio
                dut.i_virt_out.value = 1 << key
                dut.i_virt_outen.value = 1 << key
                dut.i_phy_in.value = 1 << pin
                await b.map(pin, core, vio, reserved=upper)
                await b.tick(2)
                b.check_routing()
                dut.i_virt_out.value = 0
                await Timer(SETTLE_PS, unit="ps")
                b.check_routing()
                await b.disable(pin, fields=0xFFFF)
                assert not (await b.read(STATUS)) & ERRORS


@cocotb.test(skip=INTEGRATION or not PRESENT)
async def test_type_dependent_output_and_raw_input_routing(dut):
    b = await setup(dut)
    for pin in PRESENT:
        await b.map(pin)
        dut.i_virt_out.value = 1
        dut.i_virt_outen.value = 0
        dut.i_phy_in.value = 1 << pin
        await b.tick(2)
        b.check_routing()
        dut.i_virt_outen.value = 1
        await Timer(SETTLE_PS, unit="ps")
        b.check_routing()
        dut.i_phy_in.value = 0
        await b.tick(2)
        b.check_routing()
        dut.i_virt_out.value = 0
        await Timer(SETTLE_PS, unit="ps")
        b.check_routing()
        await b.disable(pin)


@cocotb.test(skip=INTEGRATION or not INPUTS)
async def test_two_flop_rising_and_falling_latency(dut):
    b = await setup(dut)
    for pin in INPUTS:
        await b.map(pin)
        for value in (1, 0, 1, 0):
            await FallingEdge(dut.clk)
            dut.i_phy_in.value = value << pin
            await Timer(1000, unit="ps")
            assert int(dut.o_virt_in.value) == 1 - value
            await b.tick()
            assert int(dut.o_virt_in.value) == 1 - value
            await b.tick()
            assert int(dut.o_virt_in.value) == value
            b.check_routing()
        await b.disable(pin)


@cocotb.test(skip=INTEGRATION or not INPUTS)
async def test_short_unsampled_pulse_and_independent_pad_changes(dut):
    b = await setup(dut)
    pin = INPUTS[0]
    await b.map(pin)
    await FallingEdge(dut.clk)
    await Timer(1000, unit="ps")
    dut.i_phy_in.value = 1 << pin
    await Timer(1000, unit="ps")
    dut.i_phy_in.value = 0
    await b.tick(3)
    assert not int(dut.o_virt_in.value)
    if len(INPUTS) > 1:
        other = INPUTS[1]
        await b.map(other, vio=7)
        await FallingEdge(dut.clk)
        dut.i_phy_in.value = 1 << other
        await b.tick(2)
        assert int(dut.o_virt_in.value) == 0x80
        await FallingEdge(dut.clk)
        dut.i_phy_in.value = 1 << pin
        await b.tick()
        assert int(dut.o_virt_in.value) == 0x80
        await b.tick()
        assert int(dut.o_virt_in.value) == 1


@cocotb.test(skip=INTEGRATION or not INPUTS)
async def test_sampling_continues_unmapped_and_during_validation(dut):
    b = await setup(dut)
    pin = INPUTS[0]
    dut.i_map_write_allowed.value = 0
    dut.i_phy_in.value = 1 << pin
    await b.tick(4)
    assert not int(dut.o_virt_in.value)
    dut.i_map_write_allowed.value = 1
    await b.map(pin)
    assert int(dut.o_virt_in.value) == 1
    await b.disable(pin)
    dut.i_phy_in.value = 0
    await b.tick(2)
    start = await b.write(MAP_BASE + pin, entry(0, 7), hold=1)
    dut.i_phy_in.value = 1 << pin
    for _ in range(NUM_PHY):
        await b.tick()
    assert b.cycles == start + NUM_PHY
    b.maps[pin] = (True, 0, 7)
    b.check_routing()
    await b.tick(2)
    assert int(dut.o_virt_in.value) == 0x80


@cocotb.test(skip=INTEGRATION or len(PRESENT) < 2)
async def test_duplicate_pairs_preserve_old_mapping(dut):
    b = await setup(dut)
    for first, second in combinations(PRESENT, 2):
        await b.map(first, vio=0)
        await b.map(second, vio=1)
        dut.i_virt_out.value = 1
        dut.i_virt_outen.value = 0xFF
        await b.map(second, vio=0, duplicate=True)
        await b.write(STATUS, DUPLICATE, hold=0)
        await b.map(first, vio=1, duplicate=True)
        await b.write(STATUS, ERRORS, hold=0)
        await b.disable(first)
        await b.disable(second)


@cocotb.test(skip=INTEGRATION or len(PRESENT) < 2 or NUM_CORES < 2)
async def test_distinct_full_core_ids_share_vio_without_conflict(dut):
    b = await setup(dut)
    first, second = PRESENT[:2]
    for core in sorted({1, NUM_CORES - 1, min(4, NUM_CORES - 1)}):
        await b.map(first, 0, 3)
        await b.map(second, core, 3)
        dut.i_virt_out.value = 1 << (core * 8 + 3)
        dut.i_virt_outen.value = (1 << 3) | (1 << (core * 8 + 3))
        dut.i_phy_in.value = 1 << second
        await b.tick(2)
        b.check_routing()
        await b.disable(first)
        await b.disable(second)


@cocotb.test(skip=INTEGRATION or not PRESENT)
async def test_self_rewrite_disabled_keys_and_endpoint_move(dut):
    b = await setup(dut)
    pin = PRESENT[0]
    await b.map(pin, NUM_CORES - 1, 7)
    await b.map(pin, NUM_CORES - 1, 7)
    await b.disable(pin, 0xFFFF)
    if len(PRESENT) > 1:
        other = PRESENT[1]
        await b.map(other, NUM_CORES - 1, 7)
        await b.map(pin, NUM_CORES - 1, 7, duplicate=True)
        await b.disable(other)
        await b.write(STATUS, ERRORS)
        await b.map(pin, NUM_CORES - 1, 7)


@cocotb.test(skip=INTEGRATION)
async def test_unsupported_and_absent_writes_reject_atomically(dut):
    b = await setup(dut)
    addresses = list(range(7)) + [28, 29, 30, 31]
    addresses += [MAP_BASE + pin for pin in range(20) if pin >= NUM_PHY or not TYPES[pin]]
    for address in addresses:
        await b.write(address, 0xFFFF, error=True, hold=0)
        assert await b.read(STATUS) == SELECTION
        if MAP_BASE <= address < TYPES_BASE:
            assert await b.read(address) == 0
        await b.write(STATUS, SELECTION)
        b.check_routing()


@cocotb.test(skip=INTEGRATION or not PRESENT or NUM_CORES == (1 << CORE_ID_WIDTH))
async def test_invalid_core_selector_and_disabled_selector_ignore(dut):
    b = await setup(dut)
    pin = PRESENT[0]
    await b.map(pin, NUM_CORES - 1, 7)
    for core in range(NUM_CORES, 1 << CORE_ID_WIDTH):
        await b.write(MAP_BASE + pin, entry(core, 0), error=True, hold=0)
        assert await b.read(STATUS) == SELECTION
        assert await b.read(MAP_BASE + pin) == entry(NUM_CORES - 1, 7)
        await b.write(STATUS, SELECTION)
    await b.disable(pin, fields=0xFFFF)


@cocotb.test(skip=INTEGRATION)
async def test_halt_permission_precedes_invalid_map_selection(dut):
    b = await setup(dut)
    dut.i_map_write_allowed.value = 0
    for pin in range(20):
        await b.write(MAP_BASE + pin, 0xFFFF, error=True, hold=0)
        assert await b.read(STATUS) == RUNNING_WRITE
        await b.write(STATUS, ERRORS, hold=0)
    await b.write(TYPES_BASE, 0, error=True, hold=0)
    assert await b.read(STATUS) == SELECTION


@cocotb.test(skip=INTEGRATION or not PRESENT)
async def test_busy_rejection_preserves_scan_and_final_edge_commit(dut):
    b = await setup(dut)
    pin = PRESENT[0]
    start = await b.write(MAP_BASE + pin, entry(0, 3), hold=1)
    dut.i_map_write_allowed.value = 0
    for index in range(1, NUM_PHY + 1):
        await b.write(MAP_BASE + 19, 0xFFFF, error=True, hold=1)
        assert b.cycles == start + index
        status = await b.read(STATUS)
        assert status & BUSY_WRITE
        assert bool(status & BUSY) == (index < NUM_PHY)
    b.maps[pin] = (True, 0, 3)
    assert await b.read(MAP_BASE + pin) == entry(0, 3)
    b.check_routing()
    dut.i_map_write_allowed.value = 1
    await b.disable(pin)


@cocotb.test(skip=INTEGRATION or not PRESENT)
async def test_status_and_readonly_writes_do_not_pause_scan(dut):
    b = await setup(dut)
    pin = PRESENT[0]
    start = await b.write(MAP_BASE + pin, entry(0, 0))
    for index in range(1, NUM_PHY + 1):
        if index % 2:
            await b.write(TYPES_BASE, 0, error=True, hold=1)
        else:
            await b.write(STATUS, 0xFFFF, hold=1)
        assert b.cycles == start + index
        assert bool((await b.read(STATUS)) & BUSY) == (index < NUM_PHY)
    b.maps[pin] = (True, 0, 0)
    assert await b.read(MAP_BASE + pin) == entry(0, 0)
    b.check_routing()


@cocotb.test(skip=INTEGRATION or len(PRESENT) < 2)
async def test_duplicate_event_wins_final_edge_w1c(dut):
    b = await setup(dut)
    first, second = PRESENT[:2]
    await b.map(first)
    await b.write(MAP_BASE + second, entry(0, 0))
    await b.tick(NUM_PHY - 1)
    await b.write(STATUS, 0xFFFF, error=True, hold=1)
    assert await b.read(STATUS) == DUPLICATE
    assert await b.read(MAP_BASE + second) == 0
    await b.tick()
    assert not int(dut.o_csr_error.value)
    await b.write(STATUS, 1 | (0xFFFF & ~ERRORS))
    assert await b.read(STATUS) == DUPLICATE
    await b.write(STATUS, DUPLICATE)
    assert await b.read(STATUS) == 0


@cocotb.test(skip=INTEGRATION or len(PRESENT) < 2)
async def test_duplicate_and_busy_rejection_on_same_final_edge(dut):
    b = await setup(dut)
    first, second = PRESENT[:2]
    await b.map(first)
    await b.write(MAP_BASE + second, entry(0, 0))
    await b.tick(NUM_PHY - 1)
    await b.write(MAP_BASE + first, 0, error=True, hold=1)
    assert await b.read(STATUS) == DUPLICATE | BUSY_WRITE
    assert await b.read(MAP_BASE + first) == entry(0, 0)
    assert await b.read(MAP_BASE + second) == 0
    await b.write(STATUS, BUSY_WRITE)
    assert await b.read(STATUS) == DUPLICATE


@cocotb.test(skip=INTEGRATION or not PRESENT)
async def test_held_write_strobe_submits_each_edge(dut):
    b = await setup(dut)
    pin = PRESENT[0]
    await b.write(MAP_BASE + pin, entry(0, 0), keep=True)
    for index in range(NUM_PHY):
        await b.tick()
        assert int(dut.o_csr_error.value)
        assert (await b.read(STATUS)) & BUSY_WRITE
        dut.i_csr_addr.value = MAP_BASE + pin
    # Keep wren high after completion: the next edge starts another scan.
    await b.tick()
    assert (await b.read(STATUS)) & BUSY
    dut.i_csr_wren.value = 0
    await b.tick(NUM_PHY)
    b.maps[pin] = (True, 0, 0)
    assert await b.read(MAP_BASE + pin) == entry(0, 0)


@cocotb.test(skip=INTEGRATION or not PRESENT)
async def test_full_reset_aborts_every_validation_position(dut):
    b = await setup(dut)
    pin = PRESENT[0]
    for position in range(NUM_PHY + 1):
        await b.reset()
        if position:
            await b.write(MAP_BASE + pin, entry(0, 0))
            await b.tick(position - 1)
        await FallingEdge(dut.clk)
        dut.rst.value = 1
        dut.i_csr_addr.value = MAP_BASE + pin
        dut.i_csr_din.value = entry(0, 7)
        dut.i_csr_wren.value = 1
        await Timer(SETTLE_PS, unit="ps")
        assert not int(dut.o_mapping_hold.value)
        await b.tick()
        assert not int(dut.o_csr_error.value)
        assert await b.read(STATUS) == 0
        assert await b.read(MAP_BASE + pin) == 0
        b.maps = [(False, 0, 0) for _ in range(NUM_PHY)]
        b.check_routing()
        dut.i_csr_wren.value = 0


@cocotb.test(skip=INTEGRATION or len(PRESENT) < 2)
async def test_reset_wins_duplicate_completion_and_error_clear(dut):
    b = await setup(dut)
    first, second = PRESENT[:2]
    await b.map(first)
    await b.write(MAP_BASE + second, entry(0, 0))
    await b.tick(NUM_PHY - 1)
    await FallingEdge(dut.clk)
    dut.rst.value = 1
    dut.i_csr_addr.value = STATUS
    dut.i_csr_din.value = 0xFFFF
    dut.i_csr_wren.value = 1
    await b.tick()
    dut.i_csr_wren.value = 0
    assert await b.read(STATUS) == 0
    assert not int(dut.o_csr_error.value)
    assert not int(dut.o_mapping_hold.value)
    for pin in PRESENT:
        assert await b.read(MAP_BASE + pin) == 0


@cocotb.test(skip=INTEGRATION or len(PRESENT) < 2)
async def test_individual_status_w1c_preserves_other_errors(dut):
    b = await setup(dut)
    first, second = PRESENT[:2]
    await b.write(TYPES_BASE, 0, error=True)
    dut.i_map_write_allowed.value = 0
    await b.write(MAP_BASE + first, 0, error=True)
    dut.i_map_write_allowed.value = 1
    await b.map(first)
    await b.write(MAP_BASE + second, entry(0, 0))
    await b.tick(NUM_PHY - 1)
    await b.write(MAP_BASE + second, 0, error=True, hold=1)
    assert await b.read(STATUS) == ERRORS
    remaining = ERRORS
    for bit in (SELECTION, RUNNING_WRITE, BUSY_WRITE, DUPLICATE):
        await b.write(STATUS, bit | 0xFFE1)
        remaining &= ~bit
        assert await b.read(STATUS) == remaining
    assert await b.read(MAP_BASE + first) == entry(0, 0)


@cocotb.test(skip=INTEGRATION or not PRESENT)
async def test_seeded_transactions_match_endpoint_ownership(dut):
    b = await setup(dut)
    rng = random.Random(0x610)
    for _ in range(120):
        pin = rng.choice(PRESENT)
        if rng.randrange(4) == 0:
            await b.disable(pin, rng.randrange(65536))
        else:
            core, vio = rng.randrange(NUM_CORES), rng.randrange(8)
            duplicate = any(enabled and (old_core, old_vio) == (core, vio)
                            for other, (enabled, old_core, old_vio) in enumerate(b.maps) if other != pin)
            dut.i_virt_out.value = rng.getrandbits(NUM_CORES * 8)
            dut.i_virt_outen.value = rng.getrandbits(NUM_CORES * 8)
            dut.i_phy_in.value = rng.getrandbits(NUM_PHY)
            await b.map(pin, core, vio, duplicate=duplicate)
        await b.write(STATUS, ERRORS)
        b.check_routing()


@cocotb.test(skip=not INTEGRATION or not PRESENT)
async def test_array_queued_step_waits_for_mapping_hold(dut):
    b = await setup(dut)
    pin = PRESENT[0]
    b.program[0] = 0xE001  # SET PINS,1
    for divisor in (0x10, 0x20, 0x38):
        await b.reset()
        await b.core_write(0, 6, divisor)
        await b.core_write(0, 15, 1)
        await b.establish_permission()
        start = await b.write(MAP_BASE + pin, entry(0, 0), hold=1)
        await b.core_write(0, 0, 1)
        dut.i_map_write_allowed.value = 0  # New queued STEP does not cancel validation.
        dut.i_global_freeze.value = 0
        while b.cycles < start + NUM_PHY:
            assert await b.core_read(0, 2) == 0
            assert await b.core_read(0, 14) == 0
            assert await b.core_read(0, 0) == 1
            await b.tick()
        b.maps[pin] = (True, 0, 0)
        assert not (await b.read(STATUS)) & BUSY
        for index in range(1, (2 * divisor + 15) // 16 + 1):
            await b.tick()
            if index < (2 * divisor + 15) // 16:
                assert await b.core_read(0, 14) == 0
        assert await b.core_read(0, 2) == 1
        assert await b.core_read(0, 14) == 1
        assert not (await b.core_read(0, 1)) & 1
        b.check_routing()


@cocotb.test(skip=not INTEGRATION or not PRESENT)
async def test_array_global_freeze_and_core_soft_reset_do_not_reset_table(dut):
    b = await setup(dut)
    pin = PRESENT[0]
    b.program[0] = 0xE001
    await b.establish_permission()
    start = await b.write(MAP_BASE + pin, entry(0, 0))
    await FallingEdge(dut.clk)
    dut.i_core_soft_reset.value = (1 << NUM_CORES) - 1
    await b.tick()
    dut.i_core_soft_reset.value = 0
    await b.tick(max(0, start + NUM_PHY - b.cycles))
    b.maps[pin] = (True, 0, 0)
    assert await b.read(MAP_BASE + pin) == entry(0, 0)
    await b.core_write(0, 0, 2)
    await b.tick(5)
    assert await b.core_read(0, 14) == 0
    assert not int(dut.o_mapping_hold.value)
    dut.i_global_freeze.value = 0
    await b.tick(2)
    assert await b.core_read(0, 14) == 1


@cocotb.test(skip=not INTEGRATION or not INPUTS)
async def test_array_wait_and_in_use_second_stage_input(dut):
    b = await setup(dut)
    pin = INPUTS[0]
    b.program[:2] = [0x20A0, 0x4001]  # WAIT 1,PIN0; IN PINS,1.
    for divisor in (0x10, 0x20, 0x38):
        await b.reset()
        dut.i_phy_in.value = 0
        await b.core_write(0, 6, divisor)
        await b.establish_permission()
        await b.map(pin)
        await b.core_write(0, 0, 2)
        dut.i_global_freeze.value = 0
        await b.tick((2 * divisor + 15) // 16 + 2)
        assert await b.core_read(0, 2) == 0
        assert (await b.core_read(0, 1)) & 2
        await FallingEdge(dut.clk)
        dut.i_phy_in.value = 1 << pin
        await b.tick()
        assert not int(dut.o_virt_in.value)
        assert await b.core_read(0, 2) == 0
        await b.tick()
        assert int(dut.o_virt_in.value) == 1
        assert not int(dut.o_array_virt_in.value)  # engine register: cores see it one clock later
        assert await b.core_read(0, 2) == 0
        await b.tick()
        assert int(dut.o_array_virt_in.value) == 1
        for _ in range(30):
            if await b.core_read(0, 2) >= 2:
                break
            await b.tick()
        assert await b.core_read(0, 9) == 1
        await b.core_write(0, 0, 0)


@cocotb.test(skip=not INTEGRATION or not OUTPUTS)
async def test_array_acceptance_edge_hold_blocks_continuous_issue(dut):
    b = await setup(dut)
    pin = OUTPUTS[0]
    b.program[0] = 0xE001
    await b.core_write(0, 15, 1)
    await b.core_write(0, 0, 2)
    await b.establish_permission()
    await FallingEdge(dut.clk)
    dut.i_csr_addr.value = MAP_BASE + pin
    dut.i_csr_din.value = entry(0, 0)
    dut.i_csr_wren.value = 1
    dut.i_global_freeze.value = 0
    await Timer(SETTLE_PS, unit="ps")
    assert int(dut.o_mapping_hold.value)
    await b.tick()
    dut.i_csr_wren.value = 0
    assert await b.core_read(0, 14) == 0
    await b.tick(NUM_PHY)
    b.maps[pin] = (True, 0, 0)
    assert await b.core_read(0, 14) == 0
    await b.tick(2)
    assert await b.core_read(0, 14) == 1
    b.check_routing()


@cocotb.test(skip=not INTEGRATION or not PRESENT)
async def test_array_hold_blocks_every_core_until_release(dut):
    b = await setup(dut)
    b.program[0] = 0xE001
    await b.establish_permission()
    start = await b.write(MAP_BASE + PRESENT[0], entry(NUM_CORES - 1, 0))
    await FallingEdge(dut.clk)
    dut.i_core_csr_addr.value = 0
    dut.i_core_csr_din.value = 1
    dut.i_core_csr_wren.value = (1 << NUM_CORES) - 1
    dut.i_global_freeze.value = 0
    await b.tick()
    dut.i_core_csr_wren.value = 0
    dut.i_map_write_allowed.value = 0
    while b.cycles < start + NUM_PHY:
        for core in range(NUM_CORES):
            assert await b.core_read(core, 2) == 0
            assert await b.core_read(core, 14) == 0
            assert await b.core_read(core, 0) == 1
        await b.tick()
    await b.tick(2)
    for core in range(NUM_CORES):
        assert await b.core_read(core, 2) == 1
        assert await b.core_read(core, 14) == 1
        assert not (await b.core_read(core, 1)) & 1


@cocotb.test(skip=not INTEGRATION or not INPUTS)
async def test_array_frozen_wait_resumes_once_after_validation(dut):
    b = await setup(dut)
    b.program[:2] = [0x20A0, 0xE001]
    await b.core_write(0, 6, 0x38)
    await b.core_write(0, 0, 1)
    dut.i_global_freeze.value = 0
    await b.tick(7)
    assert (await b.core_read(0, 1)) & 2
    await FallingEdge(dut.clk)
    dut.i_global_freeze.value = 1
    await b.tick()
    assert not (await b.core_read(0, 1)) & 1
    await b.establish_permission()
    pin = INPUTS[0]
    start = await b.write(MAP_BASE + pin, entry(0, 0))
    dut.i_phy_in.value = 1 << pin
    await b.core_write(0, 0, 1)
    dut.i_global_freeze.value = 0
    dut.i_map_write_allowed.value = 0
    while b.cycles < start + NUM_PHY:
        assert await b.core_read(0, 2) == 0
        assert await b.core_read(0, 14) == 0
        await b.tick()
    await b.tick(10)
    assert await b.core_read(0, 2) == 1
    assert await b.core_read(0, 14) == 0
    assert await b.core_read(0, 0) == 0
    assert not (await b.core_read(0, 1)) & 1

