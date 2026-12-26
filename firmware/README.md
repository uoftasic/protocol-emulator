# MCU firmware for the FPGA prototype

An STM32 NUCLEO-F446ZE plays the MCU side of the PEm link against the design on the
DE1-SoC. Wiring is in [fpga/de1soc/README.md](../fpga/de1soc/README.md). The protocol is in
[docs/pem-link_documentation.md](../docs/pem-link_documentation.md), and `test/test.py` is
the reference for the MCU behaviour.

| Path | Content |
| ---- | ------- |
| `common/pem_link_proto.[ch]` | Protocol layer in plain C: records, MISO ring, MOSI parser, credit, NACK resend, watchdog |
| `common/test_pem_link_proto.c` | PC unit test against a byte-level model of the PEm side |
| `cosim/` | The protocol layer against the chip RTL |
| `stm32f446/` | Bare-metal firmware (CMSIS headers only) with the bring-up tests |

## PC unit test

```powershell
cd firmware/common
mkdir build
gcc -std=gnu99 -Wall -Wextra -O2 -o build/test_proto pem_link_proto.c test_pem_link_proto.c
./build/test_proto
```

## Co-simulation with the RTL

`cosim/run.sh` runs the protocol layer against the chip RTL in Icarus (Linux or WSL, with
cocotb), with a bit-level model of the two STM32 SPI slaves and a set MISO delay:

```bash
bash firmware/cosim/run.sh
RTL_DIR=$PWD/fpga/de1soc/build/rtl bash firmware/cosim/run.sh   # the copy Quartus compiles
```

It covers one and four SMs at /4 and /8, SEQ wrap, injected gaps, slow servicing, and a
setting that must fail (`miso_dly` 1 with a 22 ns MCU delay). It does not cover `board.c`
and `main.c`: SPI, DMA and pin setup are only tested on the boards.

## Build, program, run

Needs the Arm GNU toolchain and GNU make.

```powershell
cd firmware/stm32f446
./get_cmsis.ps1     # once: downloads the CMSIS headers into cmsis/
gmake               # build/firmware.bin
./flash.ps1         # copies the image to the ST-LINK drive, no driver needed
./run.ps1 a         # stages 2 to 5; also 2, 3, 4, 5, l (60 s soak), r (chip reset)
```

## How the link is driven

- SPI1 is a transmit slave on SCLK_RX, SPI3 a receive-only slave on SCLK_TX. Both use a
  software NSS that stays selected, and circular DMA.
- `spi_start()` resets both SPI peripherals and lets the DMA load the first idle byte
  before `link_en` is written, so bit 7 of the first byte is on MISO in time.
- A record goes into the ring as SEQ, payload, then header. If the DMA has come too close
  by then, the record is taken back and retried.
- Bytes in flight per SM stay at 8 or fewer, also after a NACK.
- An ACK or NACK for bytes that were never sent (`bad_acks`) means the two sides are out
  of step. The link has no checksum, so only a reset recovers from that.

## Results on the boards

DE1-SoC at 50 MHz and NUCLEO-F446ZE, wired as in the table, 2026-12-25. Echo program on
the state machines; every returned byte is compared with the one sent.

| Test | Result |
| ---- | ------ |
| Stage 2: UART, CSR values, sticky error | 10 of 10 checks pass |
| Stage 3: SCLK at /4, /8, /16, /32, and stop level | Within 0.2 % of nominal; both clocks and MOSI low when stopped |
| Stage 4: echo `5A C3 81 7E` at /16, `miso_dly` 3 | Echo correct, ACK C = 4, no NACK, no error status |
| Stage 5: injected gaps at /16, one SM | 538 gaps, 538 NACKs, 139,808 bytes intact |
| Soak: /4, `miso_dly` 3, four SMs, 60 s | 28,334,496 bytes, no error, NACK or watchdog resend |

Sweep with four SMs, 1 s per point, total echo rate in one direction:

| SCLK | `miso_dly` 1 | `miso_dly` 2 | `miso_dly` 3 |
| ---- | ------------ | ------------ | ------------ |
| /32, 1.56 MHz | fails | 124 kB/s | 125 kB/s |
| /16, 3.13 MHz | fails | 250 kB/s | 250 kB/s |
| /8, 6.25 MHz | fails | 480 kB/s | 480 kB/s |
| /4, 12.5 MHz | fails | 471 kB/s | 472 kB/s |

`miso_dly` 1 fails at every clock because the sample comes 20 ns after the falling edge
whatever the divider, and the STM32 output delay alone can be 22 ns. Use 3: at 2 the
worst-case margin is about 4 ns, and only one board at room temperature was tested.

/4 is no faster than /8 here, so something other than SCLK limits the rate. The cause has
not been measured.
