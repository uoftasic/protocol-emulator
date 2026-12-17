# Simulation tests

The testbench for `tt_um_uoftasic_protocol_emulator` uses [cocotb](https://docs.cocotb.org/en/stable/) to drive the DUT and check its outputs. See the [Tiny Tapeout testing guide](https://tinytapeout.com/hdl/testing/) for background.

## Top-level testbench setup

- [tb.v](tb.v) instantiates `tt_um_uoftasic_protocol_emulator`.
- `PROJECT_SOURCES` in the [Makefile](Makefile) lists the RTL files. Keep it in sync with `source_files` in `info.yaml`.

## How to run

From the repository root, with Icarus and the cocotb environment on `PATH`:

```sh
make -C test
```

The default target runs the top-level test and each directory with a Makefile
under `test/block-level-tests/`. A failing block fails the shared runner. Each
block writes its own `results.xml`; the top-level result is `test/results.xml`.
`make -C test clean` also cleans each block's selected build.

Core and array builds compile `clock_divider.sv` together with the core RTL.
`CORE_ID=N` (0-255, default 0) selects a separately compiled core instance.

The core drives the divider's `i_enable` while an instruction is active, stalled,
or delayed, and while a STEP or run start is allowed. It pauses while idle or
frozen. The divider holds its phase while disabled, and resume preserves it.
Full reset, core soft reset, and accepted CLKDIV writes clear the phase.

For block tests only:

```sh
make -C test block-tests
```

For gate-level simulation, harden the project and copy
`runs/wokwi/results/final/verilog/gl/tt_um_uoftasic_protocol_emulator.v` to
`test/gate_level_netlist.v`. Then run:

```sh
make -C test -B GATES=yes
```

Gate-level simulation runs the top-level test only. For top-level RTL simulation
only, use `make -C test sim`.

To save the waveform in VCD format instead of FST, edit `tb.v` to use
`$dumpfile("tb.vcd");` and run:

```sh
make -C test -B FST=
```

## PEm core array tests

The array regression is `test/block-level-tests/L3-PEm-core-array/test_pem_core_array.py`.
It uses public flat ports and architectural CSR readback only. The bench supplies
one shared 32-word instruction image and independent Link endpoints.

From the repository root:

```sh
# Default four-core array.
make -C test/block-level-tests/L3-PEm-core-array sim

# Another core count; eight sync flags are required.
make -C test/block-level-tests/L3-PEm-core-array sim NUM_CORES=8

# One test.
make -C test/block-level-tests/L3-PEm-core-array sim \
    COCOTB_TEST_FILTER=test_continuous_token_ring_program_exercises_sync_link_and_pins
```

Tests that need competing cores or core IDs 0 and 4 skip when the configured
array does not contain them. The full-byte CORE_ID check runs at the maximum core count:

```sh
make -C test/block-level-tests/L3-PEm-core-array sim NUM_CORES=256 \
    COCOTB_TEST_FILTER=test_shared_imem_independent_pcs_and_full_core_id_bytes
```

`make -C test coverage` also collects core functional coverage; the array has no
coverage collector. Builds live under
`test/block-level-tests/L3-PEm-core-array/sim_build/`, and the default result is
`test/block-level-tests/L3-PEm-core-array/results.xml`.

## GPIO Mapping Table tests

The RTL module is `gpio_mapping_table`. Its block tests and Python helpers are in
`test/block-level-tests/L3-GPIO-mapping-table/test_gpio_mapping_table.py`.
Assertions use public physical and virtual buses, CSR readback and errors, and
mapping hold. The integration fixture connects the table to the real core array,
cores, and clock dividers.

From the repository root:

```sh
make -C test/block-level-tests/L3-GPIO-mapping-table
make -C test/block-level-tests/L3-GPIO-mapping-table sim
make -C test/block-level-tests/L3-GPIO-mapping-table matrix
make -C test/block-level-tests/L3-GPIO-mapping-table parameter-checks
make -C test/block-level-tests/L3-GPIO-mapping-table integration
make -C test/block-level-tests/L3-GPIO-mapping-table lint
```

- The default target runs the standalone and core-array integration fixtures
  with four cores, 18 physical slots, and the mixed pad-type layout. `sim` runs
  only the standalone tests; `integration` runs only the array fixture.
- `NUM_CORES`, `NUM_PHY`, and `PHY_LAYOUT` select another configuration. Layouts
  are `mixed`, `absent`, `input`, `output`, and `bidirectional`. Production pad
  types come from the wrapper.
- `matrix` covers other core counts, slot counts, and layouts. `parameter-checks`
  requires the range diagnostic for invalid counts. `lint` accepts only the named
  unused-input advisories caused by fixed absent, input, or output pad types.
- `make -C test` and `make -C test coverage` run both fixtures and write one
  combined `results.xml`.

Builds are in the ignored `sim_build/` directory. Combined results are at
`test/block-level-tests/L3-GPIO-mapping-table/results.xml`; each fixture's raw XML
stays in its build directory.

For a standalone waveform:

```sh
make -B -C test/block-level-tests/L3-GPIO-mapping-table sim WAVES=1 \
    COCOTB_TEST_FILTER=test_seeded_transactions_match_endpoint_ownership
```

The waveform is
`test/block-level-tests/L3-GPIO-mapping-table/sim_build/standalone_4_18_mixed/gpio_mapping_table.fst`.
See [GPIO Mapping Table](../docs/gpio_mapping_table.md) for the register, routing,
input-pipeline, and programming contracts.

## PEm core clock and waveforms

For decoded instructions, execution phases, and individual virtual-pin traces
in Surfer, see [PEm core waveform decoding](../docs/pem_core_waveforms.md).

The PEm bench uses a free-running 10 ns clock with a 50% duty cycle. Memory, FIFO,
and sync models run independently of the host test and monitor every rising edge.
CSR writes start on falling edges, and asynchronous CSR reads settle for 1 ps.
`tick()` waits for completed clock edges; it does not generate or pause the clock.
Reset and halt leave the system clock running.

Generate waves for one test from the repository root:

```sh
make -B -C test/block-level-tests/L4-PEm-core sim \
    WAVES=1 \
    COCOTB_TEST_FILTER=test_continuous_full_isa_sanity_during_host_wait \
    COCOTB_RESULTS_FILE=sim_build/rtl_0/sanity-results.xml
```

The core waveform is `test/block-level-tests/L4-PEm-core/sim_build/rtl_0/pem_core.fst`.
`-B` recompiles the waveform support. Change the filter to run another test.
Multiple filtered tests run sequentially in one simulator and one waveform, and
each test resets its bench. The core tests stay black-box even when the debug
waveform includes internal signals.

### Divider behaviour

From cleared phase, the kth execution enable occurs on enabled system clock
`ceil(k*raw_divisor/16)`, where `raw_divisor` is the UQ12.4 CLKDIV value. Integer
intervals are exact; fractional intervals alternate between adjacent integer
clocks. Writes below 1.0 are rejected by the core's CSR checks, so the divider's
direct-input clamp is unreachable through the public CSR interface. Mid-run
configuration writes are rejected.

### Integer-divider protocol timing

The integer-divider tests check exact pin-change timestamps with no timing
tolerance. The UART and SPI examples use independently constructed expected bit
sequences. The UART program sends one start bit, eight LSB-first data bits, and
one stop bit, with each bit lasting eight execution enables. The SPI mode 0
program uses OUT on the low clock phase and IN on the high phase, with each
phase lasting eight enables. All observations use public ports or CSR readback.

For system clock period `T` and integer divisor `N`, these programs produce UART
bit periods of `8*N*T` and SPI clock periods of `16*N*T`. An unstalled instruction
with encoded delay `D` takes `(2 + 2*D)*N*T`. FIFO or WAIT stalls and explicit
halt/resume add to these times.

Run only the integer timing tests from the repository root:

```sh
make -C test/block-level-tests/L4-PEm-core sim \
    COCOTB_TEST_FILTER=test_integer_divider \
    COCOTB_RESULTS_FILE=sim_build/rtl_0/integer-timing-results.xml
```

For a UART or SPI waveform, add `-B WAVES=1` and filter by
`test_integer_divider_uart_frame_has_exact_bit_widths` or
`test_integer_divider_spi_clock_data_and_sample_timing`.

## PEm core functional coverage

Coverage is optional and disabled during ordinary `make` runs:

```sh
make -C test coverage                              # top-level and all blocks
make -C test/block-level-tests/L4-PEm-core coverage  # core only
```

These targets set `FUNCTIONAL_COVERAGE=1`. The name avoids cocotb's reserved
`COVERAGE` variable, which requests Python code coverage. The collector uses the
Python standard library and samples public-port events, CSR checks, and
instruction-completion helpers without adding DUT cycles or reading internal
signals. A test's observations count only if the test passes.

The report measures selected functional bins. It does not measure RTL line,
branch, toggle, or FSM coverage. A 100% result does not establish exhaustive
instruction combinations or the correctness of the external FIFO, sync, or
mapping blocks. There is no coverage percentage failure threshold.

Reports are written under the selected core build:

```text
test/block-level-tests/L4-PEm-core/sim_build/rtl_0/coverage/
    coverage.html
    coverage.txt
    coverage.json
```

Other CORE_ID values replace the trailing zero. Reports are rewritten after each
test, so a filtered or failed run shows only its own partial results. Use the full
suite for the regression's coverage result, and `clean` for a fresh build.

The push workflow runs the shared coverage target and uploads the coverage reports
in the `test-results` artifact.

## How to view the waveform file

Using GTKWave:

```sh
gtkwave test/tb.fst test/tb.gtkw
```

Using Surfer:

```sh
surfer test/tb.fst
```
