# L2: Programmer

`pem_programmer` ([pem_programmer.sv](pem_programmer.sv)) turns UART packets from
the host into CSR and IMEM accesses on `pem_engine`, and answers every packet.

| File | Contents |
| ---- | -------- |
| `pem_prog_pkg.sv` | Command encodings and bus widths. Must come first in every source list. |
| `pem_programmer.sv` | Top of the block. |
| `pem_prog_engine.sv` | Packet assembler, decoder and data router. |
| `pem_pkt_timeout.sv` | Drops a partial packet after `TIMEOUT_CYCLES` idle clocks. |
| `pem_fifo.sv` | 8-byte ready/valid FIFO, one for RX and one for TX. |

## Protocol

8N1. Every packet is 4 bytes, `CMD, ADDR, DATA[15:8], DATA[7:0]`. Reads and PING
still send the two data bytes; their value is ignored. Every packet gets a 4-byte reply.

| CMD | Hex | Action | Reply |
| --- | --- | ------ | ----- |
| PING | `A5` | none | `A5 addr 50 45` |
| CSR_RD | `C0` | read CSR[addr] | `C0 addr hi lo` |
| CSR_WR | `C1` | CSR[addr] <= data | `C1 addr hi lo` (echo) |
| IMEM_WR | `11` | IMEM[addr[4:0]] <= data | `11 addr hi lo` (echo) |
| IMEM_RD | `10` | read IMEM[addr[4:0]] | NACK, unless `IMEM_READBACK = 1` |
| other | | none | `EE addr 00 cmd` (NACK) |

If 1 to 3 bytes arrive and nothing follows for `TIMEOUT_CYCLES` clocks (default
1,000,000, 20 ms at 50 MHz), they are dropped. A host that has lost sync waits longer
than that and sends again.

## What the host must know

- **The reply to a write is an echo, not proof that the engine took it.** After CSR
  writes, check CORE_STATUS[2]; GMT errors are only in GMT_STATUS.
- **IMEM writes are dropped without any error while a core runs.** Halt or freeze the
  cores first (see "Write gating" in [L2_PEM_ENGINE.md](../L2-PEm-engine/L2_PEM_ENGINE.md)).
- **Streaming.** A host may send packets without waiting for replies, but the UART has no
  flow control. With a host clock 2 % fast and no gaps, the first byte is lost after about
  180 packets (120 at 3 %). A full image and setup fits. For longer streams, wait for replies
  or leave a few idle bits between packets.

## Hookup

| Port | Connect to |
| ---- | ---------- |
| `rst_n` | `!rst`, with `rst` from the reset synchronizer. |
| `soft_rst` | `1'b0`. Not the engine's soft reset: that would drop the reply to the write that caused it. |
| `uart_rx_valid`, `uart_rx_data` | `o_rx_ready`, `o_rx_data` of `uart_controller`. `uart_rx_ready` is left open. |
| `uart_tx_valid`, `uart_tx_data` | `i_tx_en`, `i_tx_data`. |
| `uart_tx_ready` | `!o_tx_busy`. |
| `csr_addr`, `csr_din`, `csr_we`, `csr_dout` | The engine's `i_csr_*` and `o_csr_dout`. |
| `imem_addr`, `imem_din`, `imem_we` | The engine's `i_imem_*`. |
| `imem_dout` | `16'd0`. The engine has no IMEM read port. |

`csr_addr` is 0x00 except during a CSR command. The engine drops IMEM writes while
a core bank (0x20-0x5F) is addressed.

## Tests

`make -C test/block-level-tests/L2-programmer` runs the block between the real
`uart_controller` and `pem_engine`, through the serial pins.
