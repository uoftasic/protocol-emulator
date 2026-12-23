# Simulation tests

This is a sample testbench for a Tiny Tapeout project. It uses [cocotb](https://docs.cocotb.org/en/stable/) to drive the DUT and check the outputs.
See below to get started or for more information, check the [website](https://tinytapeout.com/hdl/testing/).

## Top-level testbench setup

1. Edit [Makefile](Makefile) and modify `PROJECT_SOURCES` to point to your Verilog files.
2. Edit [tb.v](tb.v) and replace `tt_um_example` with your module name.

## How to run

From the repository root, with Icarus and the cocotb environment on `PATH`:

```sh
make -C test
```

The default target runs the top-level test and each directory with a Makefile
under `test/block-level-tests/`. A failing block fails the shared runner. Each
block writes its own `results.xml`; the top-level result remains in `test/`.
`make -C test clean` also cleans each block's selected build.

Core and array builds compile `clock_divider.sv` together with the core RTL.
Core ID defaults to zero; `CORE_ID=N` selects a separately compiled core instance
with an identity in the supported range 0-255.

The core controls the divider's `i_enable`: it runs for active instructions,
stalls, delays, and allowed STEP/run starts, and pauses while idle or frozen.
The divider holds phase and suppresses `clk_en` while disabled; reset clears
phase regardless of enable. Resume preserves phase.

For block tests only:

```sh
make -C test block-tests
```

To run gatelevel simulation, first harden your project and copy
`runs/wokwi/results/final/verilog/gl/{your_module_name}.v` to
`test/gate_level_netlist.v`.

Then run:

```sh
make -C test -B GATES=yes
```

Gate-level simulation runs the top-level test only. For top-level RTL simulation
only, use `make -C test sim`.

If you wish to save the waveform in VCD format instead of FST format, edit tb.v to use `$dumpfile("tb.vcd");` and then run:

```sh
make -C test -B FST=
```

This will generate `tb.vcd` instead of `tb.fst`.

## PEm core array tests

The array regression is in
`test/block-level-tests/L3-PEm-core-array/test_pem_core_array.py`. All 35 tests and
bench helpers stay in that one Python file. Assertions use public flat ports
and architectural CSR readback only.
The bench supplies one shared 32-word instruction image and independent Link
endpoints, with a free-running 10 ns clock and continuous transfer monitoring.

Checks cover core identity and endpoint packing, CSR write selection/errors,
FIFO backpressure and diagnostics, every competing core pair and flag in all
SET/CLEAR combinations, simultaneous updates to distinct flags, coalesced WAIT
clears, pre-update flag reads, relative addressing, collision W1C/event priority,
IRQ set-and-wait issue/halt/resume, reset isolation, and independent integer and
fractional divider timing. A continuous token-ring program transfers three bytes
per active core through sync flags, Link, and virtual pins at divisors 1, 2,
3.5, and 5. Programmer SET/CLEAR tests obey the outer router's all-cores-halted
contract; array tests do not verify that external router's implementation.

From the repository root:

```sh
# Default four-core array only.
make -C test/block-level-tests/L3-PEm-core-array sim

# Compile and test another core count; eight sync flags are required.
make -C test/block-level-tests/L3-PEm-core-array sim NUM_CORES=8

# One longer integration test.
make -C test/block-level-tests/L3-PEm-core-array sim \
    COCOTB_TEST_FILTER=test_continuous_token_ring_program_exercises_sync_link_and_pins
```

Tests requiring competing cores or IDs 0 and 4 skip when the configured
array does not contain those cores. A filter can select the full-byte CORE_ID
copy/invert/reverse check for the maximum core count:

```sh
make -C test/block-level-tests/L3-PEm-core-array sim NUM_CORES=256 \
    COCOTB_TEST_FILTER=test_shared_imem_independent_pcs_and_full_core_id_bytes
```

The shared Makefile automatically discovers the array block, and the existing
push workflow includes its result XML. From `test/`, run
`make` for all tests or
`make coverage` to also collect existing **core** functional
coverage. The array has no separate coverage percentage collector.
Builds live under `test/block-level-tests/L3-PEm-core-array/sim_build/` and the
default result is `test/block-level-tests/L3-PEm-core-array/results.xml`;
generated artifacts are ignored by Git.

## GPIO Mapping Table tests

The RTL module is `gpio_mapping_table`. All block tests and Python helpers
are in `test/block-level-tests/L3-GPIO-mapping-table/test_gpio_mapping_table.py`.
Assertions use public physical/virtual buses, CSR readback/error, and mapping
hold. The integration fixture connects the actual table, core array, cores,
and clock dividers through their public interfaces.

From the repository root:

```sh
make -C test/block-level-tests/L3-GPIO-mapping-table
make -C test/block-level-tests/L3-GPIO-mapping-table sim
make -C test/block-level-tests/L3-GPIO-mapping-table matrix
make -C test/block-level-tests/L3-GPIO-mapping-table parameter-checks
make -C test/block-level-tests/L3-GPIO-mapping-table integration
make -C test/block-level-tests/L3-GPIO-mapping-table lint
```

The default target runs standalone and core-array integration fixtures using
four cores, 18 physical slots, and an explicit mixed pad-type fixture. `sim`
runs only standalone tests; `integration` runs only the array fixture.
`NUM_CORES`, `NUM_PHY`, and `PHY_LAYOUT` select another
elaborated configuration. Layouts are `mixed`, `absent`, `input`, `output`, and
`bidirectional`; production pad types come from the wrapper.

The matrix checks minimum/non-power-of-two configurations, 4/5/8 cores, the
20-slot boundary, homogeneous types, and focused 256-core endpoint checks.
Invalid parameter checks require the intended range diagnostic. Integration
checks cover array-wide hold, queued/frozen execution, independent freeze,
core soft reset, and two-flop pad sampling at integer/fractional core rates.
Configuration/mode-dependent tests report skips when their required endpoints
or fixture are absent. All simulation clocks run continuously.

The shared `make -C test` and `make -C test coverage` discover the block
automatically and run both fixtures. The block combines their results in one
`results.xml`, keeping each test's executed result once and retaining genuine
configuration skips. Either fixture's test or runner failure fails the block.
The existing GitHub workflow includes this combined XML in its summary and
artifacts. Matrix, parameter checks, and lint remain explicit targets.
There is no separate GPIO coverage percentage collector. Lint accepts only
named unused-input advisories caused by fixed absent/input/output pad types;
other warnings/errors fail.

Builds are in the ignored block `sim_build/` directory. Combined results are at
`test/block-level-tests/L3-GPIO-mapping-table/results.xml`; each fixture's raw
XML stays in its selected build directory. Explicit standalone `sim` uses
the block-root result path unless `COCOTB_RESULTS_FILE` overrides it.
For a standalone waveform:

```sh
make -B -C test/block-level-tests/L3-GPIO-mapping-table sim WAVES=1 \
    COCOTB_TEST_FILTER=test_seeded_transactions_match_endpoint_ownership
```

The waveform path from the repository root is:
`test/block-level-tests/L3-GPIO-mapping-table/sim_build/standalone_4_18_mixed/gpio_mapping_table.fst`.
See [GPIO Mapping Table](../docs/gpio_mapping_table.md) for the register,
routing, input-pipeline, and programming contracts.

## PEm core clock and waveforms

For decoded instructions, execution phases, and individual virtual-pin traces
in Surfer, see [PEm core waveform decoding](../docs/pem_core_waveforms.md).

The PEm bench uses a free-running 10 ns clock with a 50% duty cycle. Memory,
FIFO, and sync models run independently of the host test and monitor every
rising edge. CSR writes start on falling edges, and asynchronous CSR reads
settle for 1 ps. `tick()` waits for completed clock edges; it does not generate
or pause the clock. Reset and halt leave the system clock running.

The clock regression checks uniform half-periods during CSR polling, host
waits, and halt. A continuous sanity test runs all eight opcode families in
a 32-iteration loop with a Q12.4 divisor of 1.5, while the host waits without
calling `tick()`. It checks every TX/RX/sync event and final architectural
state through public ports and CSR readback. Its waveform is about 12.6 us.

Generate waves for that one test from the repository root:

```sh
make -B -C test/block-level-tests/L4-PEm-core sim \
    WAVES=1 \
    COCOTB_TEST_FILTER=test_continuous_full_isa_sanity_during_host_wait \
    COCOTB_RESULTS_FILE=sim_build/rtl_0/sanity-results.xml
```

The core waveform is
`test/block-level-tests/L4-PEm-core/sim_build/rtl_0/pem_core.fst`.
`test/tb.fst` contains the top-level wrapper. `-B` recompiles waveform support.
Change the filter to run another individual test. Multiple filtered tests
run sequentially in one simulator and one waveform; each test resets its
bench. The core tests remain black-box even when debug waveforms include
internal signals.

### Consolidated divider checks

Divider verification lives in `L4-PEm-core/test_pem_core.py` alongside the core
instruction tests. Simulation compiles both RTL sources and checks execution
through public virtual pins, PC, SM_CTRL, and SM_STATUS. Every fractional code
is tested at integer parts 1, 2, 3, and 7, using exact pin timestamps. STEP checks
exercise first-enable/final-commit timing, the maximum Q12.4 divisor, deterministic
divisor samples, and phase retention during idle and frozen work. Full/local/external
reset and accepted/rejected CLKDIV writes check phase-reset priority.

From cleared phase, the kth execution enable occurs on enabled system clock
`ceil(k*raw_divisor/16)`. Integer intervals are exact; fractional intervals
alternate adjacent integer clocks. Below-1.0 writes are rejected by the core's
CSR checks; the divider's defensive direct-input clamp is unreachable through
that public CSR interface. Mid-run configuration writes are rejected.

### Integer-divider protocol timing

Five black-box tests measure exact pin-change timestamps, with no
timing tolerance. Integer divisors 1-9, 15, 16, 17, 31, 255, 256, and 4095
are exercised. Checks include separate STEP fetch/commit latency, restart
after idle, 64 consecutive pin transitions without drift, hardware wrapping,
and encoded delays up to 31 with zero, one, or two side-set lanes.

UART and SPI examples use divisors 3, 5, and 9 and independently constructed
expected bit sequences. The UART program transmits one start bit, eight
LSB-first data bits, and one stop bit. Every bit lasts exactly eight execution
enables. The SPI mode 0 program uses OUT on the low clock phase and IN on the
high phase, each lasting eight enables; both transmitted and received bytes,
clock edges, data setup, and chip-select transitions are checked. Pin changes
are observed continuously, and input/sample checks use simulator timestamps.
All observations use public ports or architectural CSR readback.

For system clock period `T` and integer divisor `N`, these programs produce
UART bit periods of `8*N*T` and SPI clock periods of `16*N*T`. An unstalled
instruction with encoded delay `D` takes `(2 + 2*D)*N*T`. Program overhead,
FIFO/WAIT stalls, and explicit halt/resume must be accounted for when choosing
protocol timing. The following command exercises the core and divider RTL.

Run just the integer timing tests from the repository root:

```sh
make -C test/block-level-tests/L4-PEm-core sim \
    COCOTB_TEST_FILTER=test_integer_divider \
    COCOTB_RESULTS_FILE=sim_build/rtl_0/integer-timing-results.xml
```

For a UART or SPI waveform, add `-B WAVES=1` and filter by
`test_integer_divider_uart_frame_has_exact_bit_widths` or
`test_integer_divider_spi_clock_data_and_sample_timing`. Each test runs its
divisor/data cases sequentially in the same waveform.

## PEm core functional coverage

Coverage is optional and disabled during ordinary `make` runs. Enable it through
the shared runner:

```sh
make -C test coverage
```

For the core alone:

```sh
make -C test/block-level-tests/L4-PEm-core coverage
```

These targets set `FUNCTIONAL_COVERAGE=1`. This option deliberately avoids
cocotb's reserved `COVERAGE` variable, which requests Python code coverage.
The functional collector uses the Python standard library and works with the
existing cocotb/Icarus setup.

All tests and coverage helpers remain in `L4-PEm-core/test_pem_core.py`. The
collector samples existing public-port events, CSR checks, and instruction
completion helpers. It adds no DUT cycles or internal signal access. Observations
from a test count only after that test passes; a failed test's observations are
discarded. Reports are rewritten after each test, so filtered and failed runs
show their own partial results. There is no coverage percentage failure threshold.

The report tracks 186 selected functional bins:

| Group | Bins |
|---|---:|
| Instruction families including NOP | 10 |
| Families with reserved encodings | 7 |
| CSR addresses read | 16 |
| Legal accepted/rejected CSR write outcomes | 28 |
| STEP, continuous run, halt, and three reset sources | 6 |
| Running/halted/invalid and active/frozen stall causes | 11 |
| Link transfers, diagnostics, autopull, and autopush | 6 |
| Sync set, clear, and WAIT-clear events | 3 |
| JMP predicates | 8 |
| WAIT polarity/source/relative modes | 6 |
| MOV sources, destinations, and transforms | 16 |
| SET destinations | 6 |
| IN/OUT direction crossed with counts 1-8 | 32 |
| ISR/OSR count values 0-8 | 18 |
| PUSH/PULL conditional and blocking modes | 8 |
| Zero/nonzero delay and side-set counts 0/1/2 | 5 |

This measures the selected scenarios exercised by passing black-box tests.
This functional target does not measure RTL line, branch, toggle, or FSM coverage. A 100% bin result
does not establish exhaustive instruction combinations or correctness of the
external FIFO, sync, or mapping blocks.

Reports are generated under the selected core build:

```text
test/block-level-tests/L4-PEm-core/sim_build/rtl_0/coverage/
    coverage.html
    coverage.txt
    coverage.json
```

Other CORE_ID values replace the trailing zero. HTML and text show covered/missing
bins; JSON also includes individual hit counts and passing/failing test names.
Generated reports are ignored by Git. A run with coverage disabled leaves prior
reports untouched; use `clean` for a fresh selected build. A filtered run replaces
the report, so use the full suite to obtain the regression's coverage result.

The push workflow uses the shared coverage target with the real divider RTL,
includes block XML results in its summary, and uploads coverage reports
in the `test-results` artifact. UART and the top-level test run normally; the
functional collector currently covers only the PEm core.

## How to view the waveform file

Using GTKWave

```sh
gtkwave test/tb.fst test/tb.gtkw
```

Using Surfer

```sh
surfer test/tb.fst
```

