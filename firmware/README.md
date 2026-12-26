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
