# MCU firmware for the FPGA prototype

An STM32 NUCLEO-F446ZE plays the MCU side of the PEm link against the design on the
DE1-SoC. Wiring is in [fpga/de1soc/README.md](../fpga/de1soc/README.md). The protocol is in
[docs/pem-link_documentation.md](../docs/pem-link_documentation.md), and `test/test.py` is
the reference for the MCU behaviour.

| Path | Content |
| ---- | ------- |
| `common/pem_link_proto.[ch]` | Protocol layer in plain C: records, MISO ring, MOSI parser, credit, NACK resend, watchdog |
| `common/pem_programs.[ch]` | Core programs (UART, SPI and I2C master and slave, RMII, RGMII, MDIO) and their loader |
| `common/pem_eth.[ch]` | Ethernet frames to link bytes and back: FCS, padding, framing, or payloads for the frame builder of the chip; MDIO accesses |
| `common/pem_net.[ch]` | Answers to ARP, ping and UDP echo requests |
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
check bus timing. The `rmii_*` and `rgmii_*` scenarios run the Ethernet programs against PHY models,
one of them inside the FPGA wrapper. `net` checks `pem_net.c` without a simulator.
The `spi_slave_*`
scenarios clock the chip from an external SPI master, and in the `spi_master_*` scenarios the chip
clocks an external slave that checks bus timing. The `i2c_slave_*` scenarios have an external I2C
master at the limits of the I2C timing. `run.sh board` runs only one group. The co-simulation does
not cover `board.c` and `main.c`: SPI, DMA and pin setup are only tested on the boards.

## Build, program, run

Needs the Arm GNU toolchain and GNU make.

```powershell
cd firmware/stm32f446
./get_cmsis.ps1     # once: downloads the CMSIS headers into cmsis/
gmake               # build/firmware.bin
./flash.ps1         # copies the image to the ST-LINK drive, no driver needed
./run.ps1 a -Seconds 400   # everything: 2 ... 9, i (I2C slave), u (UART rates)
./run.ps1 l -Seconds 75    # one command. Longer runs: l (60 s soak), e (Ethernet), s (SPI slave), m (SPI master), j (I2C slave), v (UART)
./net_test.ps1             # the Ethernet port, with a cable to this PC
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
| UART TX, UART RX, I2C master with stretching | 0, 1, 3 | 19 | The same, and the STM32 holding SCL |
| RMII TX, RMII RX, MDIO | 0, 1, 2 | 28 | RMII loopback in the FPGA |
| RGMII TX, RGMII RX, MDIO, TXC | 0, 1, 2, 3 | 29 | KSZ9021RN Ethernet PHY on the DE1-SoC |
| I2C slave | any one | 32 | The STM32 as I2C master |

The SPI master for the ADC runs at 3.1 MHz (mode 0, 16-bit frames).

## UART

8N1. The programs are set to 115200 baud. `PEM_UART_CLKDIV(baud)` gives the divider for another rate.

| Test, both directions at once | Result |
| ----------------------------- | ------ |
| Simulation, 9600, 115200, 230400, 460800, 921600, 1 M, 2.5 M and 3.125 Mbaud | All bytes right |
| Simulation, 115200 with a peer 3 % fast or slow | All bytes right |
| Simulation, peer 8 % fast | Errors, as it must be |
| Boards, 11 rates from 9600 baud to 2.5 Mbaud (`run.ps1 v`) | 4,065,200 bytes out and 4,110,336 in, no error |
| Boards, 115200 with the STM32 2.8 % fast or slow | No error |

The first version of UART RX lost bytes when a peer that was 3 % fast sent back to back. It waited
almost a full bit after the last sample. The tests with an exact peer did not show this.
Stop bits are not checked: a framing error is not reported.

## I2C master with clock stretching

`pem_prog_i2c_od` (7 words) has both lines open drain and waits until SCL is really high. The MCU
sends one link byte per SCL pulse, made by `pem_i2c_od_unit()`, so this program needs 9 to 13 link
bytes per I2C byte. The two programs of the next section need 2.

| Test | Result |
| ---- | ------ |
| Simulation, 394 and 99 kHz, device that checks bus timing | No error |
| Simulation, 400 kHz, device holds SCL up to 6 us | No error |
| Boards, ADV7180, 100 and 400 kHz setting | 3,632 and 7,577 register rounds in 3 s, no error |
| Boards, 400 kHz, the STM32 holds SCL up to 23 us, 44,585 times | 5,986 rounds in 3 s, no error |

There is no arbitration for a bus with several masters.

## I2C slave

`pem_prog_i2c_slave` answers one 7-bit address at up to 400 kHz. It takes **all 32 instruction
words**, so nothing else can run beside it. The MCU sees each byte as a link record, and
`pem_i2c_slave_record()` turns it into calls of a device: `start`, `write`, `read`. The chip holds SCL
low after every byte for this address until the answer is there, so a slow MCU slows the bus
down but breaks nothing. **A master that does not support clock stretching cannot use this slave.**
Traffic for other addresses is not touched and not stretched.

| Test | Result |
| ---- | ------ |
| Simulation, 100 and 400 kHz at the limits of the I2C timing, three addresses | No error; SDA valid 0.24 us after SCL falls (limit 0.9 us) |
| Simulation, MCU 60 us late with every answer | No error, SCL held up to 78 us |
| Simulation, SCL low 500 ns and high 260 ns | No error |
| Simulation, SCL low 300 to 400 ns, high 200 to 260 ns | Errors |
| Boards, STM32 as master at 106 and 381 kHz, four addresses, 6 s each (`run.ps1 j`) | 183,083 bytes in, 148,346 out, no error; SCL held up to 36 us per byte |
| Boards, in between: ADV7180, WM8731, absent addresses | 85,907 transfers, none disturbed |
| Boards, all addresses 0x08 to 0x77 | Only this slave, the ADV7180 and the WM8731 acknowledge |

- With stretching the net rate on the boards is well below the bit rate.
- A STOP is not reported. The byte fetched for a read that the master ended is taken back at the next
  START (`unread`).
- General call, 10-bit addresses and several addresses on one core are not implemented.

## I2C master with push-pull SCL

The same 19 words run at 95 kHz (`pem_prog_i2c`) and at 397 kHz (`pem_prog_i2c_400k`). Only the
clock divider differs. SDA is open drain, SCL is push-pull, so they do not work with a device that stretches the clock.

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
| Boards, the same with every 16th frame 193 to 256 bytes long | 17,927,076 bytes each way in 402,862 frames, no error |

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
| A real RMII PHY | **Not tested**: neither board has one. The PHY of the DE1-SoC has RGMII, see below |

## Ethernet over RGMII

The same frames and link bytes, with 4 bits per period of a 2.5 MHz clock. **10 Mbit/s full duplex
only**: gigabit needs 125 MHz, and 100 Mbit/s is out of reach for the same reasons as above.

| Part | Does |
| ---- | ---- |
| RGMII TXC, 3 words | 2.5 MHz transmit clock. Sync flag 0 keeps TX in step with it |
| RGMII TX, 16 words | Preamble, SFD, nibbles, TX_CTL, 10.8 us frame gap. TXD changes 100 ns before the rising edge |
| RGMII RX, 8 words | Finds the SFD, takes a nibble in each period of RXC, ends at the loss of RX_CTL |
| MDIO, 2 words | PHY registers, 312 kHz |

- **The PHY needs no common clock with the chip**: TXC comes from the chip and RXC from the PHY. This
  is the advantage over RMII. The price is the fourth core.
- The PHY must be told to offer only 10BASE-T full duplex, before RX is started.
- The board side needs `hps_pins.tcl` after each power-up, see
  [fpga/de1soc/README.md](../fpga/de1soc/README.md#the-ethernet-port).

Command `n` sets up the PHY and answers ARP, ping and UDP echo at 169.254.77.2 until a key is pressed.
With a cable from the RJ45 of the DE1-SoC to a network port of the PC, `net_test.ps1` runs the PC side.
The port needs no settings: without a DHCP server Windows gives it an address in the same network.

```powershell
quartus_stp -t ../../fpga/de1soc/hps/hps_pins.tcl
./net_test.ps1
```

| Test | Result |
| ---- | ------ |
| Simulation, TX: 14 to 1514 bytes, against a PHY model | Bytes, FCS and gaps correct; TXD set-up and hold 100 ns |
| Simulation, RX: PHY clock exact and 200 ppm off, data 15 ns early, missing preamble, short gaps, broken frames | Good frames received, broken ones dropped |
| Simulation, both ways with MDIO polling, also inside the FPGA wrapper | No error; TX FIFO at least 4 of 8, RX FIFO at most 7 of 8 |
| DE1-SoC, MDIO from the FPGA through the loaned pins, without the chip | KSZ9021RN identified: 0x0022, 0x1611 |
| Boards, cable to a PC (Realtek USB adapter), `net_test.ps1 -Seconds 6`, 2026-12-28 | Link at 10 Mbit/s full duplex; 200 of 200 pings answered |
| The same, UDP echo with 18 to 1472 bytes, 1 to 8 datagrams at once | 57,570 datagrams, none lost or wrong; no frame with a bad FCS |
| The same, 4 datagrams of 1472 bytes at once | 9.34 Mbit/s of UDP data each way at the same time, 98 % of the possible 9.57 |

The board echoes a frame only after it has all of it, and the MCU buffers two large answers. More data
under way than in the test may be dropped. Tested with one link partner, one cable and one pair of boards.

## Ethernet frames built on the chip (experiment)

With ETH_CFG (CSR 0x6D) set, the chip builds the frames itself:
[`pem_eth_frame`](../src/L1-PEm-system/L2-eth-frame/L2_ETH_FRAME.md) sits between the link and the
TX core. The MCU sends a 2-byte prefix and the payload. The chip adds the byte count, a stored
header (destination, source, EtherType), the padding to 60 bytes and the FCS. The RMII and RGMII
programs are the same as above.

```c
write_csr(PEM_ETH_CFG_ADDR, PEM_ETH_CFG(SM_RMII_TX));
n = pem_eth_build_header(out, SM_RMII_TX, &seq, header);              /* once: 14 bytes */
n = pem_eth_build_payload(out, SM_RMII_TX, &seq, data, len, true);    /* header + data, up to 1500 */
n = pem_eth_build_payload(out, SM_RMII_TX, &seq, frame, len, false);  /* a whole frame without FCS */
```

Command `N` is the same as `n`, but its answers go through the builder: the MCU sends only the
payload behind the Ethernet header, and the header again when it changes. Run `./net_test.ps1 -Build` for it. Received frames are still checked by the
MCU.

| Test | Result |
| ---- | ------ |
| Block test, L from 0 to 2047, with and without header, random stalls on both sides | Every byte as in the model with zlib's CRC |
| Simulation, RMII and RGMII TX, 21 frames with and without header, two headers | Frames on the wire byte for byte correct; gap and TXD timing as without the builder |
| Simulation, RGMII both ways, also inside the FPGA wrapper | No error |
| Boards, 2026-12-28, `net_test.ps1 -Build`: DE1-SoC PHY to a PC, 10BASE-T full duplex | 200 of 200 pings and 145,298 of 145,298 UDP datagrams (4 to 1472 bytes) came back correct, up to 9.4 Mbit/s each way. The header was stored 8 times |
| Boards, the same with whole frames, without the stored header | 200 of 200 pings, 93,277 of 93,277 datagrams |
| Boards, builder off: `net_test.ps1` and all earlier tests (command `a`) | No check failed |

The lowest TX FIFO level in a frame was 2 of 8 instead of 4. This happens with short frames sent
back to back. A 15-byte payload goes as a 16-byte and a 1-byte record, the next prefix gets a record
of its own, and each record has a 2-byte header. For those few bytes the link delivers less than the
line takes. The FIFO is full again in the padding, and it never ran empty.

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
| Stage 6: UART both ways, during all of the below | About 36,000 bytes each way beside each of the six programs, no error |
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
