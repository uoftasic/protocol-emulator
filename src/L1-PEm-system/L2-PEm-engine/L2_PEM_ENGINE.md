# L2: PEm engine

`pem_engine` ([pem_engine.sv](pem_engine.sv)) is the L2 PEm engine. It groups
the PEm core array, the shared instruction memory (`pem_imem`), and the GPIO
mapping table behind one programmer CSR and IMEM interface. It decodes the
global CSR map and routes each access to the global bank, the sync flags, the
GMT, a core bank, or the Link CSR port. It also exports the core array's FIFO
endpoints and diagnostic pulses for L1.

PEm Link is a separate L2 block, a sibling of the engine under
`L1-PEm-system`. The engine does not instantiate it and holds no Link state.
L1 wires the two together (see "What L1 must provide").

## Block diagram

```text
 Programmer side                                                    Link side (wired by L1)
                 +------------------- pem_engine -------------------+
 clk, rst ------>|                                                  |
 i_csr_addr ---->|  Global CSR logic (inline)                       |
 i_csr_din ----->|   0x00-0x02 global, 0x03-0x06 sync, 0x07-0x1E GMT|
 i_csr_wren ---->|   0x1F reserved, 0x20-0x5F core banks 0-3        |
 o_csr_dout <----|   0x60-0x6F forwarded --------------------------------> o_link_csr_addr[3:0]
                 |   0x70-0xFF unassigned (reject, sticky)          |    o_link_csr_din[15:0]
                 |                                                  |    o_link_csr_wren
                 |                                                  |<--- i_link_csr_dout[15:0]
                 |                                                  |<--- i_link_csr_error
 i_imem_addr --->|  pem_imem 32x16 (gated write, no reset clear)    |
 i_imem_din ---->|                                                  |
 i_imem_wren --->|  pem_core_array (NUM_CORES 1-4)                  |<--> i_tx_fifo_data/valid, o_tx_fifo_ready
                 |                                                  |<--> o_rx_fifo_data/valid, i_rx_fifo_ready
 o_all_cores_ <--|                                                  |---> o_tx_fallback_event[N]
   halted        |  gpio_mapping_table (NUM_PHY 18)                 |---> o_rx_drop_event[N]
                 |                                                  |---> o_soft_reset (1-cycle strobe)
                 +------------------------+-------------------------+
                                          v
                          i_phy_in / o_phy_out / o_phy_outen
```

## Parameters

| Parameter   | Default | Description |
| ----------- | ------- | ----------- |
| `NUM_CORES` | 4       | Number of PEm cores, 1-4. `CAPABILITIES[3:0]` holds `NUM_CORES-1`. The limit comes from the Link SM index (2 bits) and the four core banks in the CSR map. |
| `NUM_PHY`   | 18      | Number of physical pin slots, 1-20. `CAPABILITIES[8:4]` holds `NUM_PHY-1`. |
| `PHY_TYPES` | `'0`    | Two bits per physical pin: `00` absent, `01` input-only, `10` output-only, `11` bidirectional. Pin `i` uses bits `[2i+1:2i]`. Fixed by wrapper integration. |

## Ports

| Port | Dir | Width | Description |
| ---- | --- | ----- | ----------- |
| `clk` | in | 1 | Clock. |
| `rst` | in | 1 | Active-high synchronous reset. Must come from a flop output (synchronized outside the engine). |
| `i_csr_addr` | in | 8 | Programmer CSR address. |
| `i_csr_din` | in | 16 | Programmer CSR write data. |
| `i_csr_wren` | in | 1 | Programmer CSR write strobe. |
| `o_csr_dout` | out | 16 | CSR readback. Unassigned addresses read zero. |
| `o_all_cores_halted` | out | 1 | Live all-cores-halted flag (RUNNING-based). Drives CORE_STATUS[0]. |
| `i_imem_addr` | in | 5 | Programmer IMEM write address. |
| `i_imem_din` | in | 16 | Programmer IMEM write data. |
| `i_imem_wren` | in | 1 | Programmer IMEM write strobe. Dropped unless the write gate is set (see "Write gating"). |
| `i_tx_fifo_data` | in | `NUM_CORES*8` | Per-core head byte from L1 (core TX side, see the direction note below). Presented combinationally. |
| `i_tx_fifo_valid` | in | `NUM_CORES` | Per-core: a TX byte is available. |
| `o_tx_fifo_ready` | out | `NUM_CORES` | Per-core: the core is ready to take the head byte. A byte is consumed on a clock where this and `i_tx_fifo_valid` are both high, and only when the instruction commits. |
| `o_tx_fallback_event` | out | `NUM_CORES` | Per-core raw pulse: a NOBLOCK PULL found no TX byte. |
| `o_rx_fifo_data` | out | `NUM_CORES*8` | Per-core byte the core pushes toward L1 (core RX side). |
| `o_rx_fifo_valid` | out | `NUM_CORES` | Per-core: an RX byte is offered. Transfers when this and `i_rx_fifo_ready` are both high. |
| `i_rx_fifo_ready` | in | `NUM_CORES` | Per-core: L1 can accept an RX byte. |
| `o_rx_drop_event` | out | `NUM_CORES` | Per-core raw pulse: a NOBLOCK PUSH drops its byte. |
| `o_soft_reset` | out | 1 | One-clock strobe for each accepted CORE_CTRL[0] write (gated by `!rst`). It is the same strobe that goes to the cores. |
| `o_link_csr_addr` | out | 4 | Low four bits of `i_csr_addr` for a 0x60-0x6F access. |
| `o_link_csr_din` | out | 16 | `i_csr_din`, forwarded. |
| `o_link_csr_wren` | out | 1 | Write strobe for 0x60-0x6F. |
| `i_link_csr_dout` | in | 16 | Link readback. Returned on `o_csr_dout` for 0x60-0x6F. |
| `i_link_csr_error` | in | 1 | Link CSR reject from the Link CSR owner. Sets CORE_STATUS[2]. |
| `i_phy_in` | in | `NUM_PHY` | Pad inputs, passed to the GMT. The GMT's routed virtual inputs are registered once in the engine (`virt_in_q`) before the core array, so a pad change reaches the cores 3 clocks after it is sampled (2 GMT synchronizer stages + 1). See [gpio_mapping_table.md](../../../docs/gpio_mapping_table.md). |
| `o_phy_out` | out | `NUM_PHY` | Pad outputs from the GMT. |
| `o_phy_outen` | out | `NUM_PHY` | Pad output enables from the GMT. |

**Direction note.** The core array names are kept. The core's `i_tx_fifo_*`
side is the Link's RX side (bytes from the MCU to the SM). The core's
`o_rx_fifo_*` side is the Link's TX side. L1 performs the swap; the engine
does not.

## Global CSR map

All addresses are 8 bits. Access words are 16 bits.

| Address | Register | Access | Behavior |
| ------- | -------- | ------ | -------- |
| 0x00 | CAPABILITIES | RO | `[3:0]` NUM_CORES-1; `[8:4]` NUM_PHY-1; `[11:9]` 7; `[15:12]` 0. Writes rejected. |
| 0x01 | CORE_CTRL | RW/strobe | `[0]` soft-reset strobe (reads zero). `[1]` global freeze, set from each write. |
| 0x02 | CORE_STATUS | RO/W1C | `[0]` all cores halted (live); `[1]` any core stalled (live); `[2]` sticky access error, W1C. |
| 0x03 | SYNC_STATE | RO | Shared sync flag levels. |
| 0x04 | SYNC_SET | WO | Write-one-to-set mask. Gated (see "Write gating"). |
| 0x05 | SYNC_CLEAR | WO | Write-one-to-clear mask. Gated (see "Write gating"). |
| 0x06 | SYNC_STATUS | RO/W1C | Sticky multi-writer collision. |
| 0x07 | GMT_STATUS | RO/W1C | BUSY, DUPLICATE, INVALID_SELECTION, WRITE_WHILE_RUNNING, WRITE_WHILE_BUSY. |
| 0x08-0x1B | PHY_MAP[0..19] | RW | One address per pin, `0x08 + p`. Validated by the GMT. |
| 0x1C-0x1E | PHY_TYPES_0..2 | RO | Pin type fields (2 bits per pin). |
| 0x1F | Reserved | - | Reads zero, writes ignored, no error. |
| 0x20-0x5F | Core banks 0-3 | per core | Bank `(addr-0x20)>>4`; local index `addr[3:0]`. Banks at or above NUM_CORES read zero and reject writes (sets CORE_STATUS[2]). |
| 0x60-0x6F | Link CSRs | forwarded | Forwarded on the Link CSR port. The engine does not reject any write here. Register layout is owned by PEm Link and L1 (see [Link CSR layout](#link-csr-layout-0x60-0x6f-owned-by-pem-link--l1)). |
| 0x70-0xFF | Unassigned | - | Reads zero; writes rejected (sets CORE_STATUS[2]). |

Core and sync access errors, and `i_link_csr_error`, set the sticky
CORE_STATUS[2] bit. GMT errors are reported only in GMT_STATUS. Reads have no
side effects.

### Link CSR layout (0x60-0x6F, owned by PEm Link / L1)

The engine only forwards 0x60-0x6F accesses on the Link CSR port. It does not implement or check
these registers. The table below is the contract for the Link CSR owner, which is PEm Link and the
L1 adapter.

| Address | Register | Access | Fields/use |
|---|---|---|---|
| 0x60 | LINK_CTRL | RW | [0] cfg_link_en; [1] cfg_mode; [3:2] cfg_sclk_sel; [5:4] cfg_miso_dly. Reset 0x0020. Latched on link_en rise per PEm Link doc. Not gated by core state. |
| 0x61 | LINK_TX_CFG | RW | [3:0] cfg_tx_batch; [11:4] cfg_tx_age. Reset 0x0104. |
| 0x62 | LINK_HDR_ERR | RO/strobe | Read [7:0] st_hdr_err (saturating MISO format-error count). Write bit 0 = 1 clears it. |
| 0x63 | LINK_SM_RST | RW | [N-1:0] per-SM reset level. Held while set. Reset 0. |
| 0x64+s | LINK_SM_CFG[s] | RW | [7:0] ack_every; [15:8] ack_timeout (0 means 256). Reset 0x2004 for each SM. |
| 0x68+s | LINK_SM_STATUS[s] | RO/strobe | [7:0] NACK count (saturating); [11:8] RX FIFO level; [15:12] TX FIFO level. Write bit 0 = 1 clears the NACK count. |
| 0x6C | LINK_DIAG | RW1C | [N-1:0] TX fallback sticky per SM; [7:4] RX drop sticky per SM (bit 4+s). Write 1 clears. Fed by the engine's `o_tx_fallback_event` (NOBLOCK PULL fallback) and `o_rx_drop_event` (NOBLOCK PUSH drop) pulses; held by the Link/L1 adapter. PEm Link has no diagnostic ports. Not an error. |
| 0x6D | ETH_CFG | RW | [0] Ethernet frame builder on; [2:1] its SM. Held in `pem_system`, not in `pem_link_csr`; never rejected. See [L2_ETH_FRAME.md](../L2-eth-frame/L2_ETH_FRAME.md). |
| 0x6E-0x6F | Reserved | - | Link CSR owner: read 0; writes rejected through `i_link_csr_error` (sets CORE_STATUS[2]). |

SM blocks s >= NUM_CORES read 0 and reject writes through `i_link_csr_error`. The RW-while-retained rule for cores does not apply to Link CSRs. Port timing: readback on `i_link_csr_dout` is combinational, in the same cycle as `o_link_csr_addr`. `i_link_csr_error` is a one-cycle pulse registered by the Link CSR owner; it sets CORE_STATUS[2].

## Write gating

Each core reports three read-only SM_STATUS bits:

- `safe_idle` (SM_STATUS[4]): no active or pending work, no pending STEP, and
  no CONT_RUN without a local halt. Ignores `i_halt_req`.
- `frozen_idle` (SM_STATUS[8]): no active work and no pending STEP. Ignores
  `i_halt_req` and CONT_RUN.
- `frozen_retained` (SM_STATUS[9]): the core is FROZEN and holds a blocked
  instruction.

The engine forms one gate, `writes_safe_halt`: for each core, `frozen_idle`
when CORE_CTRL[1] (freeze) is set and `safe_idle` otherwise, ANDed across all
cores. The gate does not read RUNNING or use `i_halt_req`, so it does not loop
back through the GMT hold.

A frozen-retained core counts as halted for IMEM and SYNC writes. It does not
count as halted for GMT mapping writes.

- **IMEM write** (`i_imem_wren`): accepted only when `writes_safe_halt`, no core
  bank is addressed by `i_csr_addr`, and `!rst`. Otherwise it is dropped with
  no error output.
- **SYNC_SET / SYNC_CLEAR**: accepted only when `writes_safe_halt`.
- **GMT mapping write**: accepted only when `writes_safe_halt` and no core is
  frozen-retained. A blocked instruction stops mapping changes until a soft
  reset clears it.
- **Core configuration and writable-state CSRs**: still rejected while a core
  holds a retained instruction, even if it is frozen.
- **Link CSR writes** (0x60-0x6F): not gated by core state.
- **Shared IMEM** is not cleared by full or soft reset.

## What L1 must provide

The engine exposes the Link side as ports. L1-PEm-system must supply the rest:

1. **Link instance and wiring.** Instantiate PEm Link (RTL on
   `origin/L2/pem-link`). Connect its RX side to `i_tx_fifo_*` and its TX side
   to `o_rx_fifo_*` (the direction swap). Drive the Link's async active-low
   reset as `rst_n = !rst`.
2. **Link CSR owner.** Decode `o_link_csr_addr` (0x60-0x6F local index),
   implement the Link registers in the layout in [Link CSR layout](#link-csr-layout-0x60-0x6f-owned-by-pem-link--l1), and
   return readback on `i_link_csr_dout`, with the port timing given in the Link
   CSR section. Raise `i_link_csr_error` for writes to reserved addresses
   (0x6E-0x6F; 0x6D is ETH_CFG in `pem_system`) and SM-index blocks at or above NUM_CORES.
3. **`sm_rst` stretch.** On `o_soft_reset`, hold per-SM link reset high for 1024
   clk (chosen to exceed one MISO byte time, 256 clk at the slowest divider).
   Full reset clears the stretch.
4. **LINK_DIAG sticky bits.** Set the per-SM TX fallback and RX drop bits (0x6C)
   from `o_tx_fallback_event` and `o_rx_drop_event`. Write-1-to-clear. These
   bits do not set CORE_STATUS[2].
5. **Synchronized reset.** Drive `rst` from a flop output.

The UART programmer adapter (framing, IMEM write sequence, CSR packets) sits in
L1, above this block. L1 currently drives these ports from a temporary
byte-level bridge (`temp_uart_programmer`); see `L1_PEM_SYSTEM.md`.

## Tests

Block-level cocotb tests are in
[test/block-level-tests/L2-PEm-engine/](../../../test/block-level-tests/L2-PEm-engine/).
They drive `pem_engine` directly: CSR and IMEM ports, the core array's FIFO and
diagnostic ports, and the Link CSR port. PEm Link itself is not in the bench.

```sh
make -C test/block-level-tests/L2-PEm-engine NUM_CORES=4          # default
make -C test/block-level-tests/L2-PEm-engine NUM_CORES=1
make -C test/block-level-tests/L2-PEm-engine NUM_CORES=4 SIM=verilator
```
