# L3: PEm core array

`pem_core_array` ([pem_core_array.sv](../src/L1-PEm-system/L2-PEm-engine/L3-PEm-core-array/pem_core_array.sv))

The array instantiates four independently executing PEm cores and one shared
bank of eight synchronization flags. Core count and flag count are parameters.
Every core can read, set, or clear any flag.

**Same-flag write priority: the smallest CORE_ID wins** (core 0 > core 1 > core 2 > core 3 for four cores).

## 1. Specifications

### Parameters and fixed widths

Array parameters:

| Parameter | Default | Meaning |
| --- | --- | --- |
| `NUM_CORES` | 4 | Number of instantiated `pem_core` modules. The array accepts 1-256; the L2 engine instantiates 1-4. |
| `NUM_SYNC_FLAGS` | 8 | Number of shared synchronization levels; must equal eight for the current ISA. |

These are elaboration-time counts, not software controls. Invalid counts select a
generate block with a fatal elaboration diagnostic.

The array generates distinct IDs 0 through NUM_CORES-1. Each core has its own PC,
execution registers, local CSRs, pin latches, and clock-divider instance. The
standalone core's CORE_ID covers 0-255, and MOV reads all eight ID bits. GMT uses
the same NUM_CORES value and selects the full core ID. Flag addresses are three
bits and relative sync addressing uses CORE_ID modulo four, so IDs separated by
four share the same relative flag offsets. The system CSR router addresses four
core banks; the array's local CSR interface has no global-address input or
CAPABILITIES register.

### Array responsibilities

- Instantiate the cores with their immutable IDs.
- Store the shared flag levels.
- Give each core an independent combinational flag-read selection.
- Resolve same-edge writes independently for each flag.
- Coalesce automatic WAIT clears and detect logical write collisions.
- Decode the sync CSR port (STATE, SET, CLEAR, STATUS) against the flag bank.
The L2 engine performs the global-address routing onto this port.
- Pass through each core's instruction-memory, CSR, FIFO, virtual-I/O, and
external reset/halt endpoints.

The outer CSR router (in the L2 engine), shared instruction-memory storage,
Link FIFO storage and transport, GMT, and physical-pin synchronization are
external to the array. Their connections to the array are described below.
Array ports are flat one-dimensional buses; the [L4 core](pem_core.md) port definitions are
the endpoint contract.

## 2. Block Diagram and Integration

```mermaid
flowchart LR
    Programmer[Programmer / outer CSR router] <--> CoreCSR[Per-core CSR selection]
    CoreCSR <--> Cores["4 x pem_core: IDs 0, 1, 2, 3"]
    IMEM[Shared external instruction memory] <--> Cores
    FIFO[External per-core TX/RX FIFOs] <--> Cores
    GMT[External GMT and synchronized virtual inputs] <--> Cores
    Cores --> Requests["Per-flag write resolution: 0 > 1 > 2 > 3"]
    Requests --> Flags["8 registered sync flags"]
    Flags --> Reads[Independent combinational read selection]
    Reads --> Cores
    Requests --> Collision[Sticky collision status]
    Programmer <--> SyncCSR[SYNC CSR access]
    SyncCSR --> Flags
    Flags --> SyncCSR
    Collision --> SyncCSR
```

All sequential state uses the common `clk`. Each core advances execution on its
own divider enable, but the flag bank accepts already-qualified requests on
common system-clock edges, with no added instruction tick or grant/retry handshake.

### Per-core execution timing

Every generated core has its own CLKDIV CSR and clock-divider instance. CLKDIV
is unsigned Q12.4; raw value R represents R/16 system clocks per enable. From
cleared phase, the kth enable occurs on enabled system clock ceil(k*R/16).
An unstalled instruction consumes one fetch enable, one execute/commit enable,
and two enables per encoded delay unit. A core's rate does not set another
core's rate or the synchronization bank's update clock.

Each core enables its divider for active work, ordinary stalls, delay draining,
and allowed STEP/run starts. Idle or frozen work with no allowed start holds
phase. Full/core soft reset and accepted CLKDIV writes clear phase.

### External connection groups

| Group | Array connection |
| --- | --- |
| Clock/reset | Common `clk` and active-high synchronous full `rst`. |
| Core control | External core soft-reset and halt/freeze/hold requests are forwarded to each core. Local SM_CTRL commands are handled inside that core. |
| Instruction memory | NUM_CORES independent five-bit addresses and asynchronous 16-bit read-data paths to the shared 32-word image. All cores can fetch on the same edge without read arbitration. |
| Local CSRs | Shared four-bit local index and write data, with per-core write-enable bits, read-data slices, and registered error pulses. The outer router selects a core and aggregates errors. |
| TX FIFO (toward pins) | Per core: eight-bit FIFO head, valid input, ready output, and fallback-event output. |
| RX FIFO (from pins) | Per core: eight-bit captured data, valid output, ready input, and drop-event output. |
| Virtual I/O | Per core: eight input levels, eight output-latch levels, and eight output enables. GMT owns physical routing. |
| Shared sync CSR access | Current flag vector, programmer set/clear masks, and collision status/W1C. These accesses refer to the same bank used by instructions. |

The TX FIFO (`i_tx_fifo_*`) carries bytes the core consumes to transmit on pins.
The RX FIFO (`o_rx_fifo_*`) carries bytes the core captured from pins. In the
system, PEm Link's `rx_*` output (bytes the Link received from the MCU) feeds the
TX FIFO, and the RX FIFO feeds PEm Link's `tx_*` input. Cores do not share FIFO
handshake signals or pin latches.

The outer CSR router maps local core CSR banks to `0x20 + 16*CORE_ID + local_index`:

| Core | System CSR range |
| --- | --- |
| 0 | `0x20–0x2F` |
| 1 | `0x30–0x3F` |
| 2 | `0x40–0x4F` |
| 3 | `0x50–0x5F` |

Halted and stalled state is read through each core's SM_STATUS bits. The L2
engine uses those readbacks for global status and for shared-access
eligibility. The array has no separate halt/stall output ports.

### Public ports

All buses are flat. Core c occupies `[c*W +: W]` on a W-bit endpoint;
one-bit endpoints use `[c]`. Core 0 occupies the least significant slice.

| Direction | Signal | Width |
| --- | --- | --- |
| Input | clk, rst | 1 each |
| Input | i_soft_reset, i_halt_req | NUM_CORES each |
| Input | i_csr_addr | 4 |
| Input | i_csr_din | 16 |
| Input | i_csr_wren | NUM_CORES |
| Output | o_csr_dout | NUM_CORES*16 |
| Output | o_csr_error | NUM_CORES |
| Output | o_imem_addr | NUM_CORES*5 |
| Input | i_imem_din | NUM_CORES*16 |
| Input | i_tx_fifo_data | NUM_CORES*8 |
| Input | i_tx_fifo_valid | NUM_CORES |
| Output | o_tx_fifo_ready, o_tx_fallback_event | NUM_CORES each |
| Output | o_rx_fifo_data | NUM_CORES*8 |
| Output | o_rx_fifo_valid, o_rx_drop_event | NUM_CORES each |
| Input | i_rx_fifo_ready | NUM_CORES |
| Input | i_virt_in | NUM_CORES*8 |
| Output | o_virt_out, o_virt_outen | NUM_CORES*8 each |
| Input | i_sync_csr_addr | 2 |
| Input | i_sync_csr_din | 16 |
| Input | i_sync_csr_wren | 1 |
| Output | o_sync_csr_dout | 16 |
| Output | o_sync_csr_error | 1 |

The outer router broadcasts the selected local CSR index/data and asserts the
selected core's i_csr_wren bit. Reads from every core are available concurrently,
so the router can select one readback or aggregate SM_STATUS for global status.
The core IRQ endpoints connect internally to the shared bank.

## 3. Shared Synchronization Flags

### Storage and access

The bank stores eight one-bit levels, flags 0–7. Flags have no owning core:
core 3 can access flag 0, core 0 can access flag 7, and all cores can select the
same flag simultaneously. A flag carries synchronization state. Repeated sets
while it is already high do not count or queue multiple events.

Each core connects to the bank through its IRQ interface:

| L4 core signal | Width | Bank behavior |
| --- | --- | --- |
| `o_irq_addr` | 3 | Effective selected flag index. |
| `i_irq_din` | 1 | Combinational read of the selected stored flag level. |
| `o_irq_dout` | 1 | Requested new level: 1=set, 0=clear. |
| `o_irq_wren` | 1 | Request to update that flag at the common rising edge. |
| `o_irq_wait_clear` | 1 | Marks an automatic WAIT 1 IRQ clear. Relevant only when write enable is asserted. |

The core already qualifies requests for reset, execution enable, readiness,
and its instruction phase. Retained address/data values do not create writes
while a core remains idle, delayed, frozen, or between execution enables.
A frozen instruction can issue or commit when its core accepts a resume.

### Read timing

All cores evaluate the same stored **pre-update** flag levels at a rising edge.
Writes at that edge update the bank afterward. Reads are combinational from
registered storage; they do not add a separately registered response cycle.

Use `sync_flags_q[core_irq_addr]` for read data. Do not forward an unresolved
same-edge write or `sync_flags_d` into core readiness logic. This keeps WAIT
decisions independent of arbitration and avoids a read/write feedback path.

For example, if flag 2 is zero before an edge and core 0 sets it on that edge,
a concurrent WAIT 1 IRQ on core 1 remains blocked for that edge. It can observe
the high level on a later eligible execution edge.

### Per-flag arbitration

For each flag, on each common rising edge:

1. Collect asserted core write requests targeting that flag.
2. Coalesce all automatic WAIT clears into one logical clear request. Attribute
that request to the **smallest CORE_ID** among those waiters.
3. Treat each explicit IRQ write as a separate logical request.
4. Choose the logical request with the **smallest CORE_ID** and write its value.
5. If there is no request, retain the stored flag value.
6. Set sticky collision status when two or more logical requests target that
flag, even if their requested values agree.

Arbitration is per flag. Core 0 winning a write to flag 2 does not prevent core
3 from updating flag 5 on the same edge. Writes on different edges are ordered
by those edges, regardless of core priority.

Losing writes are dropped. There is no grant, acknowledgement, retry, or extra
execution latency; ordinary IRQ instructions still finish locally. Fixed
priority does not guarantee that every writer's requested value is stored.

### WAIT clear behavior

WAIT 1 IRQ completes when the selected pre-update level is one and emits an
automatic clear. Multiple satisfied waiters can complete together. Their
clears form one logical request, so waiter-only clears do not set collision
status.

A waiter group and an explicit IRQ write are separate logical requests. They
compete using the same core-ID priority. Waiters still finish even if their
coalesced clear loses and the flag remains high. WAIT 0 IRQ performs no clear.

IRQ SET WAIT issues its set once and then waits to observe flag-low on a later
eligible enable. A losing set is not retried. The core retains its issued phase
through halt/resume; side-set, PC update, and encoded delay occur at final
completion.

### Collision examples

All requests in each row target the same flag on the same edge unless stated
otherwise. WAIT clears assume the pre-update flag is high.

| Requests | Stored result | Winner | Collision? |
| --- | --- | --- | --- |
| Core 0 SET, core 3 CLEAR | 1 | Core 0 | Yes |
| Core 0 CLEAR, core 1 SET | 0 | Core 0 | Yes |
| Core 2 SET, core 3 CLEAR | 1 | Core 2 | Yes |
| Core 1 SET, core 2 SET | 1 | Core 1 | Yes, even though values agree |
| Core 0 and core 2 automatic WAIT clears | 0 | Coalesced waiter group, priority of core 0 | No |
| Core 1 and core 3 WAIT clears, core 2 SET | 0 | Waiter group, priority of core 1 | Yes |
| Core 2 and core 3 WAIT clears, core 0 SET | 1 | Core 0; both waiters still finish | Yes |
| Core 0 writes flag 2, core 3 writes flag 5 | Both writes apply | Separate per-flag winners | No |

### Relative flag addressing

The L4 core resolves relative addresses before sending `o_irq_addr`:

```
effective_flag[2]   = requested_flag[2]
effective_flag[1:0] = (requested_flag[1:0] + CORE_ID) mod 4
```

Flags 0–3 and 4–7 form two relative-address groups. A relative flag 0 resolves
to flags 0, 1, 2, and 3 for cores 0, 1, 2, and 3 respectively. A relative flag
4 resolves to flags 4, 5, 6, and 7. Absolute addressing still gives every core
access to every flag. The array uses the effective address directly and does
not apply CORE_ID a second time.

## 4. Programmer Access and Reset

### Sync CSR mappings

The outer router maps these global addresses to the shared bank:

| Address | Register | Access | Behavior |
| --- | --- | --- | --- |
| `0x03` | SYNC_STATE | RO | Current flags in [7:0]; upper bits zero. Reads have no side effects. |
| `0x04` | SYNC_SET | WO | Write-one-to-set mask in [7:0]; zero bits retain their levels. |
| `0x05` | SYNC_CLEAR | WO | Write-one-to-clear mask in [7:0]; zero bits retain their levels. |
| `0x06` | SYNC_STATUS | RO/W1C | Bit 0 is sticky logical write-collision status. |

The array's `i_sync_csr_addr` indices are 0=STATE, 1=SET, 2=CLEAR, 3=STATUS.
SET and CLEAR read zero; upper write bits are ignored. Writing read-only STATE
has no flag-update effect and asserts the registered `o_sync_csr_error` pulse.
Each rejected write asserts the error for its request edge; an edge without a
rejection clears it, so consecutive rejections keep the output high. Core and
sync error pulses are aggregated by the outer router into global access-error
status.

Programmer SYNC_STATE reads are available while cores run. SYNC_SET and
SYNC_CLEAR writes are accepted only when every core is in a safe-halt state
(safe-idle, or frozen-idle under freeze). The outer router checks this before
forwarding a write and keeps cores halted through its write edge. The array
accepts the already-qualified strobe. A CSR transaction selects SET or CLEAR.
Keeping cores halted through that edge prevents programmer writes from
competing with instruction requests. Rejected programmer writes have no
flag-update effect; independently qualified core requests follow the
arbitration rules.

Clear collision status by writing SYNC_STATUS bit 0 as one. A new collision
event wins a simultaneous W1C clear. Collision status reports contention; it
does not stop execution or change the winner.

### Reset contract

| Event | Cores | Shared flag bank | Collision status |
| --- | --- | --- | --- |
| Full array/system `rst` | Full reset of all instances | Clear all flags to zero | Clear |
| Global core soft reset | Soft reset of all instances | Preserve | Preserve |
| One core's soft reset | Soft reset of that instance | Preserve | Preserve |
| Halt/freeze/hold | Follow each core's safe-halt policy | Preserve | Preserve |

Full reset wins same-edge flag writes and collision/W1C updates. A reset core
does not contribute a same-edge instruction request. A core soft reset cannot
undo an earlier shared flag update or clear another core's synchronization
state.

## 5. Simulation

The block tests are in
`test/block-level-tests/L3-PEm-core-array/test_pem_core_array.py`. The block
Makefile compiles pem_core_array.sv, pem_core.sv, and clock_divider.sv, with
`NUM_CORES` (default 4) and `NUM_SYNC_FLAGS` (default 8) as build parameters.
The bench uses a free-running 10 ns clock, a shared asynchronous 32-word
instruction image, independent Link endpoints, and background transfer
monitors. Assertions use public flat ports and architectural CSR readback.

The suite covers endpoint packing, core identity, CSR masks and errors,
backpressure, per-flag priority, distinct-flag writes, coalesced WAIT clears,
pre-update reads, relative offsets, collision W1C, IRQ
issue/acknowledgement/halt/resume, reset isolation, and independent divider
timing. A multi-round token-ring program uses sync flags, Link, and pins at
divisors 1, 2, 3.5, and 5 during a host wait. Programmer SET/CLEAR stimulus
obeys the outer router's all-cores-halted precondition.

From repository root with Icarus and cocotb available:

```bash
make -C test/block-level-tests/L3-PEm-core-array sim
make -C test/block-level-tests/L3-PEm-core-array sim NUM_CORES=8
make -C test/block-level-tests/L3-PEm-core-array sim \
    COCOTB_TEST_FILTER=test_continuous_token_ring_program_exercises_sync_link_and_pins
make -C test coverage
```

NUM_SYNC_FLAGS must be eight. Tests that need competing cores or IDs 0 and 4
skip when those cores are absent. The filter form selects a single test; for
example, the maximum-count identity check without the pairwise arbitration cases:

```bash
make -C test/block-level-tests/L3-PEm-core-array sim NUM_CORES=256 \
    COCOTB_TEST_FILTER=test_shared_imem_independent_pcs_and_full_core_id_bytes
```

Builds go to `sim_build/rtl_<NUM_CORES>_<NUM_SYNC_FLAGS>/` in the block
directory, and the XML result is written to `results.xml` there. The shared
test Makefile discovers block Makefiles, propagates failures, and collects
their XML files. Functional coverage samples the standalone core suite; array
tests use assertions without a separate percentage collector.
