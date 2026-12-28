# L1: PEm system

`pem_system` ([pem_system.sv](pem_system.sv)) is the L1 top of the PEm design.
The Tiny Tapeout wrapper `tt_um_uoftasic_protocol_emulator`
([project.v](../project.v)) instantiates it and maps the Tiny Tapeout pins
onto its ports. `pem_system` holds the reset and UART RX synchronisers, the host programmer
UART, the temporary UART programmer, the L2 engine, the PEm Link block and
its CSR bank.

The Link is the real `pem_link` RTL. `pem_link_csr` implements the Link CSRs
at 0x60-0x6F, so the host enables and configures the link through LINK_CTRL.
The link is off after reset (LINK_CTRL reset value 0x0020). The temporary
programmer gives the host a way to read and write engine and Link CSRs and
IMEM over the UART, so those are observable at the pins. See "Temporary
programmer" below.

## Hierarchy

```text
tt_um_uoftasic_protocol_emulator        project.v
└── pem_system                          L1-PEm-system/pem_system.sv
    ├── uart_controller                 L2-uart-controller/uart-controller.sv
    ├── temp_uart_programmer (TEMPORARY) L2-temp-programmer/temp_uart_programmer.sv
    ├── pem_engine                      L2-PEm-engine/pem_engine.sv
    │   ├── pem_imem                    L2-PEm-engine/L3-instruction-memory/pem_imem.sv
    │   ├── pem_core_array              L2-PEm-engine/L3-PEm-core-array/pem_core_array.sv
    │   │   └── pem_core (x NUM_CORES)  .../L4-PEm-core/pem_core.sv
    │   │       └── clock_divider       .../L4-PEm-core/clock_divider.sv
    │   └── gpio_mapping_table          L2-PEm-engine/L3-GPIO-mapping-table/gpio_mapping_table.sv
    ├── pem_link                        L2-PEm-link/pem_link*.sv
    ├── pem_link_csr                    L2-PEm-link/pem_link_csr.sv
    └── pem_eth_frame                   L2-eth-frame/pem_eth_frame.sv
```

The engine and UART are documented in
[L2_UART.md](L2-uart-controller/L2_UART.md) and
[L2_PEM_ENGINE.md](L2-PEm-engine/L2_PEM_ENGINE.md).

## Connections

- **Programmer UART.** `uart_controller` is on the UART pins at 50 MHz,
  115200 baud, 8N1. It receives on `UART_RX` and transmits on `UART_TX`.
  `UART_RX` is asynchronous to `clk` and passes two flops first (idle high in reset).
- **Temporary programmer.** `temp_uart_programmer` turns UART bytes into engine
  CSR and IMEM accesses and sends CSR read replies back on the UART. See
  "Temporary programmer" below.
- **Engine.** The programmer CSR and IMEM ports are driven by the temporary
  programmer. The engine's PHY ports go to the 18 PHY pins.
- **Link.** The engine's FIFO endpoints connect to `pem_link` with the
  direction swap the engine requires (the Link RX side takes the engine's
  `i_tx_fifo_*`, the Link TX side drives `o_rx_fifo_*`). The Link SPI pins
  come from `pem_link`. Both SCLKs and MOSI stay 0 until LINK_CTRL[0]
  (`cfg_link_en`) is written 1.
- **Link CSRs.** The engine forwards 0x60-0x6F on its Link CSR port to
  `pem_link_csr`, which holds the `cfg_*` registers, returns readback and
  write rejects, and drives `pem_link`'s `cfg_*`, `sm_rst` and `clr_*` inputs.
  It reads `pem_link`'s `st_*` outputs. The register layout is in
  [L2_PEM_ENGINE.md](L2-PEm-engine/L2_PEM_ENGINE.md), "Link CSR layout".
- **Ethernet frame builder.** `pem_eth_frame` sits on the link to core stream of the SM set in
  ETH_CFG (0x6D). The register is held here, and the Link CSR bank does not see accesses to
  0x6D. While ETH_CFG[0] is 0 the builder acts as a wire. See
  [L2_ETH_FRAME.md](L2-eth-frame/L2_ETH_FRAME.md).
- **Soft reset.** `o_soft_reset` from the engine resets the cores. In
  `pem_link_csr` it also holds every SM's link reset high for 1024 clocks.

## Parameters

These values are fixed by the top level. They are instance parameters of the
blocks below; the block docs define their allowed ranges.

| Block | Parameter | Value | Meaning |
| ----- | --------- | ----- | ------- |
| `uart_controller` | `CLK_PER_BIT` | 434 | 50 MHz / 115200 baud. |
| `uart_controller` | `NUM_STOP_BITS` | 1 (default) | 8N1 frame. |
| `uart_controller` | `PARITY_EN` | 0 (default) | No parity. |
| `pem_engine` | `NUM_CORES` | 4 | Four protocol cores. |
| `pem_engine` | `NUM_PHY` | 18 | 18 PHY pin slots. |
| `pem_engine` | `PHY_TYPES` | pins 0-5 `01`, 6-9 `10`, 10-17 `11` | Input-only, output-only, bidirectional. |

The clock is 50 MHz (`clock_hz: 50000000` in `info.yaml`).

## Pin map

Pin numbers are the Tiny Tapeout `ui_in`, `uo_out`, and `uio` ports.
`PHY_TYPES` is the engine's per-pin type field: `01` input-only, `10`
output-only, `11` bidirectional.

| Pin | Name | Dir | PHY type | Function |
| --- | ---- | --- | -------- | -------- |
| ui[0] | UART_RX | in | - | UART RX, host programmer. |
| ui[1] | SPI_MISO | in | - | Link MISO, MCU to PEm. |
| ui[2] | PHY0 | in | `01` | Engine PHY pin 0. |
| ui[3] | PHY1 | in | `01` | Engine PHY pin 1. |
| ui[4] | PHY2 | in | `01` | Engine PHY pin 2. |
| ui[5] | PHY3 | in | `01` | Engine PHY pin 3. |
| ui[6] | PHY4 | in | `01` | Engine PHY pin 4. |
| ui[7] | PHY5 | in | `01` | Engine PHY pin 5. |
| uo[0] | UART_TX | out | - | UART TX, host programmer. Idles high. |
| uo[1] | SPI_SCLK_RX | out | - | Link CLK1. |
| uo[2] | SPI_SCLK_TX | out | - | Link CLK2. |
| uo[3] | SPI_MOSI | out | - | Link MOSI, PEm to MCU. |
| uo[4] | PHY6 | out | `10` | Engine PHY pin 6. |
| uo[5] | PHY7 | out | `10` | Engine PHY pin 7. |
| uo[6] | PHY8 | out | `10` | Engine PHY pin 8. |
| uo[7] | PHY9 | out | `10` | Engine PHY pin 9. |
| uio[0] | PHY10 | bidir | `11` | Engine PHY pin 10. `uio_oe` from the GPIO mapping table. |
| uio[1] | PHY11 | bidir | `11` | Engine PHY pin 11. |
| uio[2] | PHY12 | bidir | `11` | Engine PHY pin 12. |
| uio[3] | PHY13 | bidir | `11` | Engine PHY pin 13. |
| uio[4] | PHY14 | bidir | `11` | Engine PHY pin 14. |
| uio[5] | PHY15 | bidir | `11` | Engine PHY pin 15. |
| uio[6] | PHY16 | bidir | `11` | Engine PHY pin 16. |
| uio[7] | PHY17 | bidir | `11` | Engine PHY pin 17. |

## Temporary programmer

`temp_uart_programmer` ([temp_uart_programmer.sv](L2-temp-programmer/temp_uart_programmer.sv))
is a **TEMPORARY** placeholder. It gives the host a way to exercise the engine
over the UART until the programmer command framing is specified. It will be
replaced then, so do not build on this byte protocol beyond bring-up.

Bytes arrive on the UART RX (`ui_in[0]`, 115200 baud, 8N1, LSB first). Fields
are one byte each, and 16-bit data is high byte first:

| Command | Bytes received | Effect |
| ------- | -------------- | ------ |
| CSR write | `0x01, addr, data_hi, data_lo` | One-cycle CSR write of `{data_hi, data_lo}` to `addr`. |
| CSR read | `0x02, addr` | Reads `addr` and sends two UART TX bytes: `data_hi`, then `data_lo`. |
| IMEM write | `0x03, addr, data_hi, data_lo` | One-cycle IMEM write of `{data_hi, data_lo}` to `addr[4:0]`. |

Any other command byte is ignored. There is no timeout, so a partial command
waits for its remaining bytes. RX bytes that arrive while a read reply is being
sent are dropped.

The FSM is idle, then one of: CSR write (addr, hi, lo, then the write pulse),
CSR read (addr, capture, reply hi, reply lo), or IMEM write (addr, hi, lo, then
the write pulse). Each reply byte waits for `i_tx_busy` to rise and fall before
the next byte is sent.

Engine timing that the bridge relies on:

- CSR readback is combinational from `i_csr_addr` with no side effects
  (`pem_engine.sv`, the `o_csr_dout` `always_comb`). The read is captured in the
  cycle after the address is loaded, and the address is held.
- A CSR write is accepted on the edge where `i_csr_wren` is high.
- An IMEM write is dropped when a core bank (0x20-0x5F) is addressed
  (`pem_engine.sv`, `i_write_allowed`). The bridge sets `o_csr_addr` to 0x00
  (CAPABILITIES) with the IMEM write pulse, so an earlier core-bank read or
  write cannot drop it. IMEM writes are also dropped unless the cores are halted
  (the engine's write gate).

## Reset

- `rst_n` (Tiny Tapeout, active low) passes through two flops to give `rst`
  (active high, synchronous). `rst` is the only reset used by the engine.
- `rst` must come from a flop output, as the engine requires.
- The Link's active-low reset is `rst_n = !rst`.
- Soft reset is CORE_CTRL[0] in the engine. It pulses `o_soft_reset` for one
  clock. `pem_link_csr` stretches it to 1024 clocks on the Link's per-SM
  reset, longer than one MISO byte time (256 clocks at the slowest divider).
  `rst` clears the stretch.

After reset with all inputs at 0 (UART_RX held high), the pins read:

| Pins | Value |
| ---- | ----- |
| `uo_out[0]` (UART_TX) | 1 (idle high) |
| `uo_out[3:1]` (SPI) | 0 |
| `uo_out[7:4]` (PHY6-9) | 0 |
| `uio_out` | 0 |
| `uio_oe` | 0 |

## Placeholder and tie-off status

| Item | Current state |
| ---- | ------------- |
| Programmer (`temp_uart_programmer`, TEMPORARY) | Driven by the temporary byte protocol above. Engine CSR and IMEM inputs come from it; no tie-offs remain. It is replaced once the programmer command framing is specified. |
| Link IP (`pem_link`) | Real RTL in `L2-PEm-link/` (six files), configured through the Link CSRs. |
| Link CSR bank, 0x60-0x6F | `pem_link_csr`, per the layout in `L2_PEM_ENGINE.md`, except 0x6D (ETH_CFG, in `pem_system`). |
| `sm_rst` stretch | In `pem_link_csr`: 1024 clocks after `o_soft_reset`. |
| LINK_DIAG sticky bits | In `pem_link_csr`: set by `o_tx_fallback_event` / `o_rx_drop_event`, write 1 to clear. |

## Tests

The top-level tests are in [test/test.py](../../test/test.py). They use
top-level ports only.

- `test_project` holds reset for 10 cycles at 50 MHz, releases it, waits 10
  more cycles, and checks the idle pin levels listed above.
- `test_temp_programmer_csr` drives UART frames on `ui_in[0]` and decodes
  `uo_out[0]`. It sends an unknown command byte (ignored), reads CAPABILITIES
  (expected 0x0F13 for NUM_CORES=4, NUM_PHY=18), writes core 0 WRAP (0x23) with
  0xF456, and reads it back as 0x0456. It also checks that CORE_STATUS has no
  sticky error and that the cores are halted.
- `test_link_csr` reads the Link CSR reset values over the UART, sets
  LINK_CTRL[0] and checks that both SCLKs run at clk/4 on `uo_out[2:1]`,
  clears it and checks that they stop, and checks that a write to the reserved
  address 0x6E sets CORE_STATUS[2] (0x6D is ETH_CFG, see below).
- `test_link_echo_data_path` is a system test of the link data path. It loads
  a PULL / MOV ISR,OSR / PUSH / JMP echo program into core 0 over the UART,
  starts the core, and enables the link at clk/8. An MCU model on the SPI
  pins drives MISO on SCLK_RX falling edges (bit 7 of the first byte before
  link start) and samples MOSI on SCLK_TX rising edges. One MISO record for
  SM 0 must come back as an SM 0 TX record with the same payload, with an ACK
  for the 4 pulled bytes and no NACK. LINK_HDR_ERR, LINK_SM_STATUS[0] and
  CORE_STATUS are then read back clean while the link is running.

```sh
make -C test sim                       # top-level RTL tests only
make -C test                           # top-level test plus all block tests
make -C test -B GATES=yes              # gate level, after copying the netlist to test/gate_level_netlist.v
```

Block-level tests for the blocks under this system:

```sh
make -C test/block-level-tests/L2-uart-controller
make -C test/block-level-tests/L2-pem-link-csr N=4
make -C test/block-level-tests/L2-eth-frame
make -C test/block-level-tests/L2-PEm-engine NUM_CORES=4
make -C test/block-level-tests/L3-GPIO-mapping-table
make -C test/block-level-tests/L3-PEm-core-array sim
make -C test/block-level-tests/L4-PEm-core sim
```

No `pem_system` block test exists yet. Its coverage is the top-level tests
above.
