# MCU firmware for the FPGA prototype

An STM32 NUCLEO-F446ZE plays the MCU side of the PEm link against the design on the
DE1-SoC. Wiring is in [fpga/de1soc/README.md](../fpga/de1soc/README.md). The protocol is in
[docs/pem-link_documentation.md](../docs/pem-link_documentation.md), and `test/test.py` is
the reference for the MCU behaviour.

| Path | Content |
| ---- | ------- |
| `common/pem_link_proto.[ch]` | Protocol layer in plain C: records, MISO ring, MOSI parser, credit, NACK resend, watchdog |
| `common/pem_programs.[ch]` | Core programs (UART, SPI master and slave, I2C master, RMII, MDIO) and their loader |
| `common/pem_eth.[ch]` | Ethernet frames to link bytes and back: FCS, padding, framing; MDIO accesses |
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
check bus timing. The `rmii_*` scenarios run the Ethernet programs against a PHY model.
The `spi_slave_*`
scenarios clock the chip from an external SPI master, and in the `spi_master_*` scenarios the chip
clocks an external slave that checks bus timing. `run.sh board` runs only one group. The co-simulation does not cover `board.c`
and `main.c`: SPI, DMA and pin setup are only tested on the boards.

## Build, program, run

Needs the Arm GNU toolchain and GNU make.

```powershell
cd firmware/stm32f446
./get_cmsis.ps1     # once: downloads the CMSIS headers into cmsis/
gmake               # build/firmware.bin
./flash.ps1         # copies the image to the ST-LINK drive, no driver needed
./run.ps1 a         # stages 2 to 9; also 2 ... 9, b (throughput), l (60 s soak), e (3 min Ethernet), s (SPI slave), m (SPI master), r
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

The cores share 32 instruction words, so only some programs fit at once:

| Set | Cores | Words | Peers on the boards |
| --- | ----- | ----- | ------------------- |
| UART TX, UART RX, SPI master for the ADC | 0, 1, 2 | 20 | USART2 of the STM32; LTC2308 ADC on the DE1-SoC |
| UART TX, UART RX, I2C master | 0, 1, 3 | 31 | USART2 of the STM32; ADV7180 and WM8731 on the DE1-SoC |
| RMII TX, RMII RX, MDIO | 0, 1, 2 | 28 | RMII loopback in the FPGA; no Ethernet PHY yet |

UART runs at 115200 baud and the SPI master for the ADC at 3.1 MHz (mode 0, 16-bit frames).

## I2C master

The same 19 words run at 95 kHz (`pem_prog_i2c`) and at 397 kHz (`pem_prog_i2c_400k`). Only the
clock divider differs. SDA is open drain, SCL is push-pull, so a device that stretches the clock is
not supported.

| 400 kHz program | Value | Fast mode limit |
| --------------- | ----- | --------------- |
| SCL period | 2.52 us | 2.5 us or more |
| SCL low | 1.56 us | 1.3 us or more |
| SCL high | 0.96 us | 0.6 us or more |

The device model in the simulation checks these and the START, STOP, bus free and data set-up
times. The values are at the chip: the rise time of SDA on the boards was not measured.
**The WM8731 data sheet (Rev 3.4) gives SCLK low 600 ns and high 1.3 us, the reverse of the I2C
limits.** This looks like a mistake in the data sheet. Taken literally, 0.96 us high is too short.
The WM8731 on the board acknowledged every one of 1,000 address bytes at 397 kHz.

## SPI master

`pem_prog_spi_master[mode]` (10 words) covers modes 0 to 3, MSB first, full duplex, with CS_N low
for a whole frame of 1 to 256 bytes. The first link byte of a frame is its length minus 1. SCLK is
4.17 MHz divided by the clock divider of the core.

| Test | Result |
| ---- | ------ |
| Simulation, each mode at 4.17 MHz, mode 0 at 2.08 MHz, slave with 40 ns delay | All frames right, no timing error; MOSI set-up 40 ns or more, hold 120 ns or more |
| Simulation, slave with 230 ns delay | MISO wrong, as it must be |
| Boards, each mode at 4.17 and 2.08 MHz, SPI4 of the STM32 as slave (`run.ps1 m`) | 17,891,752 bytes each way in 550,506 frames of 1 to 64 bytes, no error |

- The board test checks data and frame ends, not edge timing. That each mode uses the right edges
  is shown by the simulation.
- By design SCLK pauses with CS_N low when the MCU is late with a byte. No test forces this.

## SPI slave

`pem_prog_spi_slave[mode]` (5 words) covers modes 0 to 3, MSB first, full duplex.
`pem_prog_spi_slave_cs` (9 words, mode 0) also ignores clocks while CS_N is high. **Full
duplex works up to about 4.2 MHz**, in simulation and on the boards. On the boards SPI4 of the
STM32 is the external master, over four extra wires, with its own crystal.

| SCLK | Simulation | Boards |
| ---- | ---------- | ------ |
| 1.00 MHz | No error | Not run |
| 2.81 and 4.00 MHz | 3.98 MHz: no error | No error in any mode or with CS_N |
| 4.17 / 4.18 MHz | No error | No error (mode 0, and with CS_N) |
| 4.34 / 4.37 MHz | No error in modes 0 to 3, set-up too short with CS_N | MISO errors |
| 4.5 MHz and above | MISO errors | MISO errors |

Only the reply on MISO limits this. MOSI was received without error up to 5.62 MHz on the boards,
and up to 4.75 MHz with the CS_N check. The longer run (`run.ps1 s`), at 2.81 and 4.00 MHz, carried
21,630,948 bytes each way without an error.

- MISO changes 4 to 5 chip clocks after the SCLK edge: two input flip-flops, then WAIT and OUT.
  Half an SCLK period has to cover that, the pads (10 ns assumed) and the set-up time of the
  master (5 ns assumed).
- The MCU has to supply reply bytes in advance. If the FIFO is empty the core loses bit alignment.
- CS_N does not restart a byte, so frames have to be whole bytes. MISO is always driven, so the
  slave cannot share MISO with another device.

## Ethernet over RMII

**10 Mbit/s full duplex works at line rate; 100 Mbit/s is not possible.** At 10 Mbit/s a di-bit
lasts 10 REF_CLK cycles, and an instruction takes 2. At 100 Mbit/s every cycle carries a new
di-bit, and the link to the MCU has only 12.5 Mbit/s.

| Part | Does |
| ---- | ---- |
| RMII TX, 18 words | Preamble, SFD, di-bits, TX_EN, 10.4 us frame gap |
| RMII RX, 8 words | Finds the SFD, samples di-bits, ends at the loss of CRS_DV |
| MDIO, 2 words | PHY registers, 312 kHz |
| `pem_eth.c` on the MCU | FCS, padding, frame boundaries, CRS_DV end and dribble bits |

- The link runs in mode 1 at SCLK /4 with ACKs off. RX at full rate needs about 90 % of MOSI, so
  no other busy program can share the link with it.
- **The chip clock must be the 50 MHz REF_CLK of the PHY.** With two separate oscillators the
  samples would drift out of the di-bit within a long frame.
- Half-duplex operation (collisions) is not implemented: the PHY must be set to full duplex.

What is tested, and what is not:

| Test | Result |
| ---- | ------ |
| Simulation, TX: 14 to 1514 bytes, against a PHY model | Bytes, FCS, timing of every di-bit and gaps correct |
| Simulation, RX: missing preamble, short gaps, CRS_DV toggling, dribble bits, broken frames | Good frames received, broken ones dropped |
| Simulation, both ways with MDIO polling | No error; TX FIFO at least 4 of 8, RX FIFO at most 7 of 8 |
| Boards, loopback in the FPGA, 3 minutes (`run.ps1 e`) | 987,359 frames, none lost or wrong, line 98 to 99 % used |
| Boards, CPU at 90 MHz instead of 180 | Still 99 % with large frames, 87 to 90 % with 60-byte frames |
| A real PHY, cable and link partner | **Not tested**: needs hardware |

Neither board has a usable PHY: the Ethernet port of the DE1-SoC is RGMII and wired to the HPS,
and the NUCLEO-F446ZE has no Ethernet. A LAN8720A module fits. By its schematic, the Waveshare
LAN8720 ETH Board has a 50 MHz oscillator with an output on the header, an MDIO pull-up and PHY
address 1. It needs 9 signals plus 3.3 V and ground. The wrapper then has to take the chip clock
from the module, and the other end has to support 10BASE-T full duplex.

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
| Stage 6: I2C to the ADV7180, 95 kHz | IDENT 0x1C; 3,742 register write and read-back rounds in 3 s, no error |
| Stage 6: the same at 397 kHz | IDENT 0x1C; 11,045 rounds in 3 s, no error |
| Stage 6: I2C addressing, both speeds | WM8731 acknowledges 1,000 of 1,000 times, absent address 0x60 does not |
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
