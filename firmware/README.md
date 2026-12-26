# MCU firmware for the FPGA prototype

An STM32 NUCLEO-F446ZE plays the MCU side of the PEm link against the design on the
DE1-SoC. Wiring is in [fpga/de1soc/README.md](../fpga/de1soc/README.md). The protocol is in
[docs/pem-link_documentation.md](../docs/pem-link_documentation.md), and `test/test.py` is
the reference for the MCU behaviour.

| Path | Content |
| ---- | ------- |
| `common/pem_link_proto.[ch]` | Protocol layer in plain C: records, MISO ring, MOSI parser, credit, NACK resend, watchdog |
| `common/pem_programs.[ch]` | Core programs (UART TX, UART RX, SPI master, I2C master) and their loader |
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
setting that must fail (`miso_dly` 1 with a 22 ns MCU delay). The `board_*` scenarios run the
protocol programs inside the FPGA wrapper, with models of the ADC and of an I2C device that
check bus timing. `run.sh board` runs only those. The co-simulation does not cover `board.c`
and `main.c`: SPI, DMA and pin setup are only tested on the boards.

## Build, program, run

Needs the Arm GNU toolchain and GNU make.

```powershell
cd firmware/stm32f446
./get_cmsis.ps1     # once: downloads the CMSIS headers into cmsis/
gmake               # build/firmware.bin
./flash.ps1         # copies the image to the ST-LINK drive, no driver needed
./run.ps1 a         # stages 2 to 6; also 2, 3, 4, 5, 6, b (throughput), l (60 s soak), r
```

## How the link is driven

- SPI1 is a transmit slave on SCLK_RX, SPI3 a receive-only slave on SCLK_TX. Both use a
  software NSS that stays selected, and circular DMA.
- `spi_start()` resets both SPI peripherals and lets the DMA load the first idle byte
  before `link_en` is written, so bit 7 of the first byte is on MISO in time.
- A record goes into the ring as SEQ, payload, then header. If the DMA has come too close
  by then, the record is taken back and retried further ahead of the DMA.
- Bytes in flight per SM stay at 8 or fewer, also after a NACK.
- An ACK or NACK for bytes that were never sent (`bad_acks`) means the two sides are out
  of step. The link has no checksum, so only a reset recovers from that.

## Protocol programs

The cores share 32 instruction words, so not all four programs fit at once (39 words). Two
sets do:

| Set | Cores | Words | Peers on the boards |
| --- | ----- | ----- | ------------------- |
| UART TX, UART RX, SPI master | 0, 1, 2 | 20 | USART2 of the STM32; LTC2308 ADC on the DE1-SoC |
| UART TX, UART RX, I2C master | 0, 1, 3 | 31 | USART2 of the STM32; ADV7180 and WM8731 on the DE1-SoC |

UART runs at 115200 baud, SPI at 3.1 MHz (mode 0, 16-bit frames), I2C at 95 kHz. SDA is open
drain, SCL is push-pull, so a device that stretches the clock is not supported.

## Results on the boards

DE1-SoC at 50 MHz and NUCLEO-F446ZE, wired as in the table, 2026-12-26, one pair of boards at
room temperature. In stage 5 and the soak every byte is echoed by the cores and compared.

| Test | Result |
| ---- | ------ |
| Stage 2: UART, CSR values, sticky error | 10 of 10 checks pass |
| Stage 3: SCLK at /4, /8, /16, /32, and stop level | Within 0.2 % of nominal; both clocks and MOSI low when stopped |
| Stage 4: echo `5A C3 81 7E` at /16, `miso_dly` 3 | Echo correct, ACK C = 4, no NACK, no error status |
| Stage 5: injected gaps, /16, one SM | 545 gaps, 545 NACKs, all bytes intact |
| Stage 5: injected gaps, /4, four SMs | 650 gaps, 650 NACKs, all bytes intact |
| Stage 6: UART both ways, during all of the below | About 70,000 bytes each way, no error |
| Stage 6: SPI to the LTC2308 | 52,664 frames, none missing, the 4 bits after each result always 0 |
| Stage 6: I2C to the ADV7180 | IDENT 0x1C; 3,749 register write and read-back rounds, no error |
| Stage 6: I2C addressing | WM8731 acknowledges, absent address 0x60 does not |
| Soak: /4, `miso_dly` 3, four SMs, 60 s | 52,381,376 bytes, 873 kB/s, no error, NACK or watchdog resend |

The analog readings of the ADC are not verified: its inputs are open. That needs a known
voltage on the ADC header.

`miso_dly` 1 fails at every SCLK, 2 and 3 work at every SCLK. The sample comes 20 ns times
`miso_dly` after the falling edge whatever the divider, and the STM32 output delay alone can
be 22 ns. Use 3: at 2 the worst-case margin is about 4 ns.

### Throughput

Total echo rate with four SMs, `miso_dly` 3 (`run.ps1 b`):

| SCLK | Rate | MOSI in use | Limit |
| ---- | ---- | ----------- | ----- |
| /32, 1.56 MHz | 124 kB/s | not measured | |
| /16, 3.13 MHz | 250 to 270 kB/s | 99 % | link |
| /8, 6.25 MHz | 480 to 540 kB/s | 99 % | link |
| /4, 12.5 MHz | 700 to 850 kB/s | 92 % | MCU software, close to the link |

- **Up to /8 the MOSI wire is full.** Besides the echoed bytes it carries a header for every
  record and an ACK for every 4 bytes. `ack_every` 8 with `tx_batch` 8 gives 568 kB/s at /8.
- **At /4 the MCU was the limit.** The first firmware needed about 400 CPU cycles per byte and
  stopped at 455 kB/s with MOSI 56 % used. Handling received bytes in blocks and -O3 with LTO
  removed most of that. With the CPU at half speed the rate drops to 316 kB/s.
