# DE1-SoC prototype

`de1soc_top` wraps the Tiny Tapeout top level (`src/project.v`) for the Terasic
DE1-SoC (Cyclone V SoC 5CSEMA5F31C6). The design clock is `CLOCK_50`, 50 MHz, with no
PLL, so the UART stays at 115200 baud. An STM32 NUCLEO-F446ZE plays the MCU.

| File | Purpose |
| ---- | ------- |
| `de1soc_top.sv` | Wrapper: pins, reset, LEDs |
| `de1soc_top.sdc` | 50 MHz clock, SPI pin budgets, false paths |
| `hps_loan_io.sv` | The pins of the on-board Ethernet PHY, through the loan I/O of the HPS |
| `create_project.tcl` | Creates the Quartus project in `build/` from `info.yaml` |
| `hps/hps_pins.tcl` | Makes the HPS lend those pins, over JTAG. `dap.tcl` and `iocsr.tcl` belong to it |

## Board controls

| Control | Function |
| ------- | -------- |
| `KEY[0]` | Reset while pressed. The MCU can also reset the design (see below) |
| `SW[5:0]` | PHY 0-5 inputs, ORed with the loopback and the SPI wires. Leave them down (0) |
| `LEDR[7:0]` | `uo_out`: 0 UART TX, 1 SCLK_RX, 2 SCLK_TX, 3 MOSI, 7:4 PHY 6-9 |
| `LEDR[8]` | On when the design is out of reset |
| `LEDR[9]` | Blinks at about 1.5 Hz when the FPGA is configured and clocked |

After configuration `LEDR[0]` (UART idle) and `LEDR[8]` are on, `LEDR[9]` blinks, and
the rest are off.

## Wiring

GPIO_0 is header JP1. Header pin numbers are from the DE1-SoC schematic, FPGA pins from
the Quartus DE1-SoC baseline pinout, Nucleo pins from UM1974 table 18 and the STM32
functions from DS10693 table 11. Both boards use 3.3 V.

| Signal (chip side) | Direction | GPIO_0 | JP1 pin | FPGA pin | Nucleo pin | STM32 |
| ------------------ | --------- | ------ | ------- | -------- | ---------- | ----- |
| SCLK_RX, `uo_out[1]` | FPGA to MCU | [26] | 31 | AE18 | CN7-10 (D13) | PA5, SPI1_SCK |
| MISO, `ui_in[1]` | MCU to FPGA | [27] | 32 | AE19 | CN7-12 (D12) | PA6, SPI1_MISO |
| SCLK_TX, `uo_out[2]` | FPGA to MCU | [28] | 33 | AF20 | CN8-6 (D45) | PC10, SPI3_SCK |
| MOSI, `uo_out[3]` | FPGA to MCU | [29] | 34 | AF21 | CN8-10 (D47) | PC12, SPI3_MOSI |
| UART RX, `ui_in[0]` | MCU to FPGA | [30] | 35 | AF19 | CN9-6 (D53) | PD5, USART2_TX |
| UART TX, `uo_out[0]` | FPGA to MCU | [31] | 36 | AG21 | CN9-4 (D52) | PD6, USART2_RX |
| Reset, active low | MCU to FPGA | [32] | 37 | AF18 | CN9-8 (D54) | PD4, open drain |
| SPI SCLK, PHY 3 (or 6) | MCU to FPGA (or back) | [33] | 38 | AG20 | CN9-14 (D56) | PE2, SPI4_SCK |
| SPI MOSI, PHY 4 (or 7) | MCU to FPGA (or back) | [34] | 39 | AG18 | CN9-20 (D59) | PE6, SPI4_MOSI |
| SPI MISO, PHY 9 (or 12) | FPGA to MCU (or back) | [35] | 40 | AJ21 | CN9-18 (D58) | PE5, SPI4_MISO |
| SPI CS_N, PHY 5 (or 8) | MCU to FPGA (or back) | [25] | 28 | AD20 | CN9-16 (D57) | PE4, SPI4_NSS |
| GND | | | 30 | | CN7-8 | |
| GND | | | 12 | | CN8-11 | |
| GND | | GPIO_1 | JP2 pin 30 | | CN9-12 | |

The four SPI wires are for stages 8 to 10, and for clock stretching in stage 6. In stage 8 the MCU is the external master of a core.
In stage 9 a core is the master and the MCU the slave: **PHY 15 high turns the four wires around**,
to the values in brackets. PHY 15 is low after reset. The MCU releases the wires before it sets
PHY 15, and resets the design before it drives them again, so the two never drive the same wire.
PHY 12 then reads the wire instead of the ADC.

**PHY 16 high connects the MCU to the on-board I2C bus over the same wires**: a low level on SCLK or
MOSI pulls SCL or SDA low, and CS_N and MISO show the levels of SCL and SDA. The MCU can then be the
master of an I2C slave program (stage 10), or stretch the clock of an I2C master program (stage 6).
Before that, too, the MCU turns PE4 into an input.

The Nucleo does not print the pin numbers of CN9. With the ST-LINK USB connector up, the even
pins are the right column, so CN9-14 to 20 are the four holes below the ground wire at CN9-12.

**JP1 pin 11 is 5 V and pin 29 is 3.3 V. Connect neither to the Nucleo.** Pin 11 is next
to ground pin 12 and pin 29 is next to ground pin 30, so check both before powering up.
Each board is powered from its own USB or DC supply.

Keep the wires short (10 cm or less), above all the two SCLKs, and use all three grounds.
The DE1-SoC has 47 ohm series resistors on the GPIO lines.

## On-board devices on the PHY pins

Core programs can reach real devices without extra wires. Pins are from the user manual, tables
3-13, 3-17 and 3-22, and agree with the schematic.

| PHY | Device signal | FPGA pin |
| --- | ------------- | -------- |
| 6, 7, 8, 12 | ADC SCLK, DIN, CONVST (CS_N), DOUT | AK2, AK4, AJ4, AK3 |
| 10, 11 | I2C SDA, SCL (ADV7180 at 0x40, WM8731 at 0x34) | K12, J12 |
| 13, 14 | UART TX and RX, on the wires to the MCU | AG21, AF19 |
| 15, 16 | Use of the four SPI wires, see above | |
| 17 | High: the programmer does not hear its RX wire | |
| 0, 1, 2 | Read PHY 6, 7, 8 back: RMII loopback. Needs `SW[2:0]` down | |
| 0 to 13, with PHY 15 and 16 high | The Ethernet PHY instead of all of the above, see below | |

The user manual names the ADC AD7928, the schematic LTC2308. The board used here has an LTC2308.
PHY 13 shares its wire with the programmer's TX, and PHY 14 its RX wire. `pem_programmer` takes any 4
bytes it hears as a packet and answers every packet. So while PHY 17 is low the MCU must not send any
data to PHY 14, at any baud rate: the programmer would run it as commands, and its replies would
collide with PHY 13 on the wire to the MCU. Drive PHY 17 high from a free core first (stages 6 and
11 do this).

## The Ethernet port

The RJ45 of the board belongs to a KSZ9021RN PHY with RGMII, on pins of the HPS. With **PHY 15 and 16
both high** the wrapper connects the chip to it:

| PHY | Signal | FPGA pin |
| --- | ------ | -------- |
| 0, 1, 2, 3 | RXD0 to 3 | A21, B20, B18, D21 |
| 4, 5 | RX_CTL, RXC | K17, G20 |
| 6, 7, 8, 9 | TXD0 to 3 | F20, J19, F21, F19 |
| 11, 12 | TX_CTL, TXC | A20, H19 |
| 13, 10 | MDC, MDIO (address 1) | B21, E21 |

The FPGA reaches these pins only when the HPS lends them. Run this **once after each power-up**, before
or after programming the FPGA:

```powershell
quartus_stp -t hps/hps_pins.tcl
```

It needs no SD card and no software on the ARM. It writes registers of the HPS over its debug port on
the same USB cable: it holds both CPUs in reset, loads the I/O configuration that Quartus made for the
pins, and selects loan I/O. Nothing is stored, so a power cycle undoes it. **Do not use it while Linux
is running from an SD card.** The wrapper works without it, except for this port.

## Build and program

Needs Quartus Prime Lite 18.1 with Cyclone V support. Run in `fpga/de1soc`:

```powershell
quartus_sh -t create_project.tcl
cd build
quartus_sh --flow compile de1soc_top
quartus_pgm -c "DE-SoC [USB-1]" -m jtag -o "p;output_files/de1soc_top.sof@2"
```

The configuration is lost at power-off. The FPGA is the second device in the JTAG chain.

Quartus 18.1 rejects a few constructs in `gpio_mapping_table.sv`, `pem_core_array.sv`
and `uart-controller.sv`. `create_project.tcl` rewrites them in the copy it compiles,
`build/rtl`, and stops if a rewrite no longer matches the source. `src/` is not changed.

Result at 50 MHz: 3,562 ALMs (11 %), worst setup slack +0.505 ns (slow model, 85 C).

The wrapper adds no synchronizer to the UART RX, so the one in `pem_system` is tested here as in the
ASIC.
