# PEm core synthesis and diagrams

Run from the repository root with Python 3, Yosys, Graphviz, and Make available:

```bash
make -C test/block-level-tests/L4-PEm-core synth
```

Use `CORE_ID=N`, valid 0-255, for another instance. Override tool paths with
`YOSYS=/path/to/yosys`, `DOT=/path/to/dot`, and `PYTHON=/path/to/python3`.
The target runs independently of cocotb. On Ubuntu, the system packages are
`yosys`, `graphviz`, and `make`.

For this workspace, locally extracted tools are available under `/tmp`:

```bash
PATH=/tmp/pem-core-synth-tools/bin:/tmp/pem-core-test-tools/bin:$PATH \
make -C test/block-level-tests/L4-PEm-core synth
```

Those temporary tools may need to be reinstalled after the temporary directory
is cleared. The helper is `test/block-level-tests/L4-PEm-core/synth_pem_core.py`.

Outputs are in ignored `test/block-level-tests/L4-PEm-core/sim_build/synth_0/`
(or the selected CORE_ID):

| File | Contents |
|---|---|
| `pem_core_blocks.png` / `.svg` | Compact view of actual Yosys RTL-netlist connections, with cells grouped by their source section. Counts at arrow tips are distinct incoming connected net bits; two-way links have a count at each end. Common clock fanout is summarized. Groups and positions are display annotations, not RTL module or physical placement boundaries. |
| `pem_core_fsm.png` / `.svg` | FSM extracted by Yosys with the original enum encoding. Edge conditions are simplified using the actual control equations and a complete truth table; the header defines its predicates. Exact original cubes remain in KISS2/JSON. |
| `pem_core_schematic.png` / `.svg` | Full Yosys register/operator schematic. The PNG has a size limit; use SVG to zoom into the complete circuit. |
| `pem_core_fsm.kiss2`, `fsm_transitions.json` | Machine-readable extracted states, input/output patterns, and control-input definitions. KISS2 vectors list the highest input index first. |
| `pem_core_rtl.json`, `block_connections.json` | Original lowered RTL netlist and all connections represented in the grouped view. |
| `pem_core_synth.v`, `pem_core_synth.json`, `synth_stat.txt` | Generic synthesized gate netlist and cell statistics. |
| `synth.ys`, `synth.log`, `manifest.json` | Exact Yosys commands, full log, core/divider source hashes, CORE_ID, tool version, and result summary. |

The script requires and reads both `pem_core.sv` and `clock_divider.sv`.
The core drives divider `i_enable` while execution is active or a STEP/run start
is allowed. Full/soft reset and accepted CLKDIV writes clear divider phase;
idle/frozen execution pauses it. The manifest records both source hashes.
Missing or empty RTL is an error.

Yosys can skip automatic FSM extraction when recoding offers no benefit. The
script saves the original design, marks `state_q` for extraction in a separate
analysis copy, and exports that FSM without recoding. It then restores the
original design for schematic generation and synthesis. The chart removes
impossible combinations of dependent control inputs, such as simultaneous
RESET=0 and ACTIVE=0, before merging equivalent transition conditions. Both
reset sources are checked for equivalent effects in that simplification.
The chart states the universal RESET-to-FETCH transition once in its header;
drawn edges assume RESET is inactive. Complete conditions, including reset,
remain in JSON and KISS2.
IRQ set-and-wait uses
the separate `irq_set_issued` register, so its issue/acknowledgement phases do
not appear as extra sequencer states.

This flow synthesizes the core and divider to generic gates. Target-library
area, timing, and placement require a separate implementation flow.
Use `synth_stat.txt` and `manifest.json` for the cell counts and source hashes
of the current run. Regenerate diagrams/statistics after RTL changes to keep the recorded hashes
aligned with the source files.

Yosys command references:

- `help show`
- `help fsm`
- `help fsm_export`
- `help synth`

