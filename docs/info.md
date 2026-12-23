<!---

This file is used to generate your project datasheet. Please fill in the information below and delete any unused
sections.

You can also include images in this folder and reference them in the markdown. Each image must be less than
512 kb in size, and the combined size of all images must be less than 1 MB.
-->

## How it works

The Protocol Emulator is a configurable hardware peripheral that emulates multiple communication protocols using dedicated state machines. It runs from a 50 MHz clock.

- **Host programmer (UART):** a UART at 115200 baud, 8N1, is used by a host to program the emulator. The command framing is not defined yet, so the programmer path is tied off in this revision and only reset and idle behaviour is observable.
- **MCU link (SPI master):** the emulator is the SPI master to the MCU. It drives the SCLK and MOSI lines and reads MISO. The link block is a placeholder in this revision, so its pins are held low.
- **Protocol cores:** four protocol-emulation cores run their own programs from a shared instruction memory. Bytes are exchanged with the MCU link through FIFOs.
- **PHY pins:** 18 configurable pins are routed to the cores' virtual pins through the GPIO mapping table. Six are input-only, four are output-only, and eight are bidirectional.

The emulator is configured through Control and Status Registers (CSRs) that are reached from the host programmer.

## How to test

The test directory contains a top-level smoke test and block-level tests, run with Cocotb on Icarus Verilog.

- Top-level smoke test: after reset, checks the idle pin levels.
- Block-level tests: test the UART controller, the protocol cores, the GPIO mapping table, and the engine blocks individually.

From the repository root, `make -C test` runs both. `make -C test sim` runs only the top-level RTL test. For gate-level simulation, copy the hardened netlist to `test/gate_level_netlist.v` and run `make -C test -B GATES=yes`.

## External hardware

| Pin | Name | Direction | Function |
| --- | ---- | --------- | -------- |
| ui[0] | UART_RX | Input | UART receive from the host programmer (115200 8N1). |
| ui[1] | SPI_MISO | Input | SPI MISO from the MCU. |
| ui[2]-ui[7] | PHY0-PHY5 | Input | Configurable PHY pins, input only. |
| uo[0] | UART_TX | Output | UART transmit to the host programmer. Idles high. |
| uo[1] | SPI_SCLK_RX | Output | SPI clock for the receive side of the link. |
| uo[2] | SPI_SCLK_TX | Output | SPI clock for the transmit side of the link. |
| uo[3] | SPI_MOSI | Output | SPI MOSI to the MCU. |
| uo[4]-uo[7] | PHY6-PHY9 | Output | Configurable PHY pins, output only. |
| uio[0]-uio[7] | PHY10-PHY17 | Bidirectional | Configurable PHY pins. Direction is set through the GPIO mapping table. |
