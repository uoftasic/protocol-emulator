# L4: PEm core

`pem_core` ([pem_core.sv](../src/L1-PEm-system/L2-PEm-engine/L3-PEm-core-array/L4-PEm-core/pem_core.sv))

One core runs 16-bit instructions with an eight-bit datapath. It has 16 local
registers, a clock divider, and a state machine that fetches, executes, delays,
and freezes.

## 1. Specifications

### Scope and ownership

One core executes 16-bit instructions from a shared 32-word instruction memory. PC is five bits; X, Y, ISR, OSR, virtual output levels, and virtual output directions are eight bits. There are eight virtual I/O lanes and eight shared synchronization flags.

The core owns instruction execution, local CSRs, execution registers/counters, pin latches, and requests to Link and the sync bank. Instruction memory, FIFO storage/reset, SPI/UART transport, the GPIO Mapping Table (GMT), input synchronization, shared flag storage/arbitration, and global CSR routing belong to external blocks.

All sequential logic uses the common system clock. The divider supplies a clock enable, `clk_en`, for execution. CSR writes and reset commands remain responsive on system-clock edges while execution is halted or the enable is low.

### General I/O

Directions are from the core's perspective. Width is listed separately from the signal name.

| Direction | Signal | Width | Description |
| --- | --- | --- | --- |
| Input | `clk` | 1 | Common system clock. |
| Input | `rst` | 1 | Active-high synchronous full core reset, including configuration. |
| Input | `i_soft_reset` | 1 | External core soft-reset request. Clears execution state and retains configuration. Local `SM_CTRL RESET` is decoded internally. |
| Input | `i_halt_req` | 1 | External level-sensitive safe-halt request, combining global freeze and GMT hold. Prevents fetch/resume, drains ready work and delay, and freezes blocked work. Preserves STEP/RUN. |

Conditioning an asynchronous physical reset belongs to the wrapper. Running and stalled status are read through `SM_STATUS`; there are no separate halt/stall outputs. Software requests halt through `SM_CTRL`; `i_halt_req` supplies the external freeze/hold path.

### Instruction Memory I/O

| Direction | Signal | Width | Description |
| --- | --- | --- | --- |
| Output | `o_imem_addr` | 5 | Current PC/read address, 0–31. |
| Input | `i_imem_din` | 16 | Asynchronous instruction word at that address, captured on an accepted fetch. |

No instruction-read request/ready handshake or registered read-response cycle is included. A captured instruction remains latched through a stall or freeze; changing instruction memory does not replace retained work.

### CSR I/O — to the programmer's CSR router

| Direction | Signal | Width | Description |
| --- | --- | --- | --- |
| Input | `i_csr_addr` | 4 | Local index selecting one of 16 register mappings. |
| Input | `i_csr_din` | 16 | Write word for the selected register. |
| Input | `i_csr_wren` | 1 | Write strobe qualified for this core and sampled on rising `clk`. |
| Output | `o_csr_dout` | 16 | Combinational selected read data. Reads have no side effects. |
| Output | `o_csr_error` | 1 | Registered rejected-write indication, for aggregation by the outer router. Consecutive rejected writes can assert it on consecutive cycles. |

Global bank selection, address validation, sticky global access-error status, and safe-halt checks for shared resources belong to the outer router.

### Link FIFO I/O

Names follow the core's perspective. The **TX FIFO** carries bytes the core consumes to transmit on pins. The **RX FIFO** carries bytes the core captured from pins. In the system, PEm Link's `rx_*` output (bytes the Link received from the MCU) feeds the TX FIFO, and the RX FIFO feeds PEm Link's `tx_*` input.

| Direction | Signal | Width | Description |
| --- | --- | --- | --- |
| Input | `i_tx_fifo_data` | 8 | Current TX FIFO head, exposed combinationally. |
| Input | `i_tx_fifo_valid` | 1 | TX data is available. |
| Output | `o_tx_fifo_ready` | 1 | Consume one TX byte for a successful PULL or OUT autopull commit. |
| Output | `o_tx_fallback_event` | 1 | One diagnostic request when nonblocking PULL falls back to X. |
| Output | `o_rx_fifo_data` | 8 | Byte to enqueue into the RX FIFO. |
| Output | `o_rx_fifo_valid` | 1 | Produce one byte on a successful PUSH or IN autopush commit. |
| Input | `i_rx_fifo_ready` | 1 | RX space is available. |
| Output | `o_rx_drop_event` | 1 | One diagnostic request when nonblocking PUSH discards ISR because RX space is unavailable. |

TX consumption occurs on rising `clk` with `i_tx_fifo_valid && o_tx_fifo_ready`. RX enqueue occurs on rising `clk` with `o_rx_fifo_valid && i_rx_fifo_ready`. Requests are qualified for an eligible execution edge and do not repeat during stalls, delay, reset, or intervening clocks with `clk_en=0`. PEm Link owns FIFO storage, pointers, sticky diagnostics, and flush/reset behavior. No FIFO occupancy ports or FIFO-status CSR are required in the core.

### Virtual Pins I/O — to GMT

| Direction | Signal | Width | Description |
| --- | --- | --- | --- |
| Input | `i_virt_in` | 8 | GMT-routed, synchronized input vector. |
| Output | `o_virt_out` | 8 | Retained PIN_OUT levels. |
| Output | `o_virt_outen` | 8 | Retained PIN_DIR values: 0=input/release, 1=output/drive. |

IN/MOV input vectors use IN_BASE; OUT/SET/MOV output vectors use OUT_BASE. These vectors wrap modulo eight. WAIT PIN selects a lane directly; JMP PIN uses the lane in JMP_PIN. Side-set uses SIDESET_BASE and has a validated, nonwrapping range. Side-set wins overlapping PIN_OUT writes at final commit. Physical pin mapping and bidirectional-pad behavior remain external.

### IRQ I/O — to the shared sync bank

| Direction | Signal | Width | Description |
| --- | --- | --- | --- |
| Output | `o_irq_addr` | 3 | Effective flag index, including relative addressing. |
| Input | `i_irq_din` | 1 | Selected registered flag level from the common pre-update snapshot. |
| Output | `o_irq_dout` | 1 | Requested flag level: 1=set, 0=clear. |
| Output | `o_irq_wren` | 1 | One eligible system-clock write request. |
| Output | `o_irq_wait_clear` | 1 | Qualifies an automatic WAIT 1 IRQ clear so the bank can distinguish it from explicit IRQ writes. |

Relative addressing retains index bit 2 and adds CORE_ID modulo four to bits [1:0]. There is no grant/ready/retry interface. The external bank owns shared storage and arbitration: automatic WAIT clears coalesce with the smallest participating CORE_ID as their priority, and the smallest CORE_ID among logical requests wins a same-flag collision. Priority is core 0 > core 1 > core 2 > core 3. IRQ set-and-wait issues its set once, retains that phase across halt/resume, and checks for flag-low on a later execution enable. See the [core array](pem_core_array.md) for the shared-bank design.

### Parameters

| Parameter | Width/default | Description |
| --- | --- | --- |
| `CORE_ID` | Integer; default `0` | Immutable identity, valid 0–255, with a fatal diagnostic for out-of-range values. MOV CORE_ID reads all eight identity bits; relative sync addressing uses the low two bits and repeats every four IDs. The array supplies distinct values. |

The array generates IDs 0 through NUM_CORES-1. GMT selects the full core
identity using the array's NUM_CORES value; relative sync addressing uses its
low two bits. The outer CSR router addresses four core banks.

The core has no clock-frequency parameter. Execution rate is determined by the common system clock and the programmed CLKDIV value.

### Clock divider

The `clock_divider` module uses `clk`, `rst`, `i_enable`, `divisor[15:0]`, and `clk_en`, matching the instance in `pem_core`. The core owns the CLKDIV CSR and the enable policy. Full/soft reset and accepted CLKDIV writes reset divider phase regardless of enable; an accepted CLKDIV write suppresses execution enable on that edge.

The core asserts `i_enable` during active execution, ordinary stalls, and delay draining, or when an allowed STEP or RUN request can fetch/resume. Idle FETCH and frozen work with no allowed start pause the divider: it holds phase and outputs `clk_en=0`. STEP consumption and halt requests do not interrupt remaining instruction/delay ticks. Resume preserves phase, so its first enable may arrive sooner than a full divisor interval. CSR/control writes remain responsive on the common system clock.

CLKDIV is unsigned Q12.4: `integer + fraction/16`. Values below `0x0010` (1.0) are rejected atomically. While `i_enable` is high, `0x0010` enables every system clock, `0x0020` every two clocks, and `0x0028` represents 2.5 clocks per enable.

The build compiles `clock_divider.sv` together with `pem_core.sv`. Enabled clocks add 1.0 to
phase; an enable spends the divisor and retains the remainder. From cleared
phase the kth enable arrives on enabled system clock ceil(k*raw_divisor/16).
The divider holds phase while disabled, and reset suppresses its output.
It defensively clamps direct inputs below 1.0; the core CSR rejects those writes.

## 2. Block Diagram and Execution

```mermaid
flowchart LR
    Router[External CSR router] <--> CSR[Local CSR bank]
    IMEM[External shared instruction memory] --> Fetch[PC and instruction latch]
    Fetch --> IMEM
    CSR --> Divider[Divider instance]
    Divider --> Sequencer[Fetch / execute / delay / frozen]
    Sequencer -->|i_enable| Divider
    CSR <--> State[X / Y / ISR / OSR / shift counts / pin latches]
    Fetch --> Decode[Instruction decode and readiness]
    CSR --> Sequencer
    Decode --> Sequencer
    Sequencer --> Commit[Atomic commit and side-set merge]
    State --> Decode
    Commit --> State
    Commit --> Fetch
    TX[External TX FIFO] --> Decode
    Commit --> TX
    Commit --> RX[External RX FIFO]
    RX --> Decode
    GMT[External GMT] --> Decode
    State --> GMT
    Sync[External sync bank] --> Decode
    Commit --> Sync
    Sequencer --> Sync
```

### State machine

| State | Purpose |
| --- | --- |
| `STATE_FETCH` | Also serves as idle. On an allowed execution enable, capture IMEM and accept work without an extra arbitration tick. |
| `STATE_EXECUTE` | Recheck readiness. A ready instruction commits once; an ordinary blocked instruction retains its state and PC. IRQ set-and-wait has a separate one-time set phase. |
| `STATE_DELAY_1` | First enable tick of one encoded delay unit. |
| `STATE_DELAY_2` | Second enable tick; decrement the delay count and return to FETCH after the last unit. |
| `STATE_FROZEN` | Retain blocked work after a halt/freeze. Resume the same captured instruction when allowed; commit immediately on that resume enable if ready. |

Full or core soft reset aborts active/frozen work and returns to FETCH. An unstalled instruction takes **2 + 2D execution-enable ticks**: one fetch, one execute/commit, and two ticks per encoded delay unit D. Delay and side-set occur once after readiness is satisfied; stalls do not partially shift registers or transfer FIFO data. IRQ set-and-wait is the explicit exception: it issues its set before final completion.

PC selection at commit is an explicit taken JMP/OUT PC/MOV PC target, otherwise WRAP_BOTTOM when wrapping is enabled and the executing PC equals WRAP_TOP, otherwise `(PC + 1) mod 32`. Pin levels/directions retain their values between commits.

The instruction encoding is in [isa.md](isa.md#instruction-word), and each
instruction is described in [instruction_guide.md](instruction_guide.md).

## 3. CSRs and Reset

The core receives a four-bit local index. The engine maps system address
`0x20 + 16*CORE_ID + index` to it. The registers, their fields, the SM_CTRL
commands, and the SM_STATUS bits are in [csr_map.md](csr_map.md#core-registers).

- A rejected write keeps the stored value and pulses `o_csr_error`. Rejected ISR/OSR writes also preserve their shift counts.
- A new invalid-instruction event wins over a simultaneous clear of SM_STATUS bit 3.
- New STEP/RUN requests become eligible after the write edge. A halt write on the same edge prevents a fetch or resume.
- A software halt or `i_halt_req` prevents new fetch/resume. Ready work and its delay finish. Blocked work freezes, and STEP or RUN resumes the captured instruction after the halt sources are released. To discard it, soft-reset the core.
- IN_BASE and OUT_BASE are set by instructions and have no CSR.

### Reset behavior

| Resource | Full reset (`rst`) | Core soft reset (`i_soft_reset` or SM_CTRL RESET) |
| --- | --- | --- |
| PC | Zero. | Load retained INIT_PC. |
| X/Y/ISR/OSR/PIN_OUT/PIN_DIR | Zero. | Zero. |
| ISR_COUNT / OSR_COUNT | 0 / 8. | 0 / 8. |
| IN_BASE / OUT_BASE | 0 / 0. | 0 / 0. |
| STEP/RUN, instruction, delay, retained IRQ phase | Clear/abort. | Clear/abort. |
| WRAP/SHIFT_CTRL/SHIFT_THRESH/INIT_PC/PIN_CTRL | Stored bits zero. | Retain. |
| CLKDIV | `0x0010`. | Retain. |
| Divider phase | Clear. | Clear. |
| Sticky invalid-instruction status | Clear. | Retain; W1C clears it. |

Reset takes priority over execution and CSR writes and suppresses same-edge FIFO, sync, diagnostic, and pin effects. It cannot undo earlier external transfers or flag writes. Core soft reset does not implicitly flush Link FIFOs or reset shared IMEM, GMT, or flags.

To select an entry point: halt, write INIT_PC, issue core soft reset, then request STEP or RUN. If work is frozen, reset first to discard it before changing INIT_PC/configuration; reset again to load the new entry point.

## 4. Simulation and Waveforms

Core and divider block tests and functional coverage helpers are in
`test/block-level-tests/L4-PEm-core/test_pem_core.py`. Assertions use public ports
and architectural CSR readback; expected values come from the architecture
contract. The free-running 10 ns clock has 50% duty cycle. CSR writes align to
falling edges, reads settle for 1 ps, and `tick()` waits for completed edges.
IMEM, Link, and sync driving and transfer monitors run during host waits.

The suite covers all ISA families and reserved encodings, CSR validation,
run/step/halt, reset, retained work, FIFO/sync requests, exact pin timing, and
divider behavior (fractional codes, integer boundaries, STEP fetch/commit, idle
and frozen phase retention, reset/write priority). Divider checks observe core
execution rather than hierarchical divider signals. Below-1.0 CSR writes are
rejected.

Run from the repository root with Icarus and cocotb available:

```bash
make -C test/block-level-tests/L4-PEm-core sim CORE_ID=0
make -C test/block-level-tests/L4-PEm-core coverage CORE_ID=0
make -C test coverage
```

CORE_ID supports 0-255. Functional reports are written to
`sim_build/rtl_N/coverage/` relative to the block directory, as `coverage.html`,
`coverage.txt`, and `coverage.json`. Only passing tests contribute, so filtered
runs produce partial reports. There is no percentage failure gate, and selected
functional bins do not establish exhaustive coverage. CI summarizes block-test
XML and uploads reports to `test-results`.

### More

- [Waveforms](pem_core_waveforms.md): dump a waveform and view it with decoded instructions.
- [Synthesis](pem_core_synthesis.md): generic synthesis, schematics, and the state diagram.
- `make -C test/block-level-tests/L4-PEm-core lint` runs Verilator lint.
