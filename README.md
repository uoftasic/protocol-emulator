![](../../workflows/gds/badge.svg) ![](../../workflows/docs/badge.svg) ![](../../workflows/test/badge.svg) ![](../../workflows/fpga/badge.svg)

# Protocol Emulator

The Protocol Emulator (PEm) is a chip that can be programmed to speak different hardware protocols, such as UART, SPI, or I2C. It has four small processor cores with an instruction set made for reading and writing pins at exact times. To use a different protocol, load a different program.

It is an open-source design by the UofT ASIC Team for the [Jane Street protocol emulator challenge](https://blog.janestreet.com/protocol-emulator-asic-competition/), built with [Tiny Tapeout](https://tinytapeout.com) on the IHP 130 nm process.

## Features

- Four independent cores that share a 32-instruction program memory
- Eight instructions, each 16 bits: `jmp`, `wait`, `in`, `out`, `push`/`pull`, `mov`, `irq`, `set`
- Fixed timing: an instruction with no delay takes 2 clocks (40 ns at 50 MHz), unless it has to wait for something
- A fractional clock divider in each core, from 1 to 4095.9375 in steps of 1/16
- 18 protocol pins (6 input, 4 output, 8 bidirectional) that can be connected to any core
- Eight shared flags for synchronizing cores
- Programmed over UART, with a separate SPI link for streaming data to and from a microcontroller

## How it works

![Block diagram of the PEm system](docs/images/pem_system.png)

- The **programmer** receives commands over UART. It writes the program into instruction memory and sets up the registers.
- The **cores** run the program. Each one has its own registers, clock divider, and eight virtual pins. The diagram numbers them 1 to 4; the docs and registers use CORE0 to CORE3.
- The **GPIO mapping table** connects the cores' virtual pins to the chip's pins.
- The **PEm Link** is an SPI master that moves data between a microcontroller and the cores while they run.

## Write and run a program

This program makes a square wave on `uo_out[4]`:

```
.csr
CORE0.CLKDIV   = div(3.5)
CORE0.PIN_CTRL = pinctrl(7, 1, 0)
CORE0.WRAP     = wrap(0, 1)
CORE0.INIT_PC  = start
PHY_MAP[6]     = map(0, 7)

.text sideset=1
start:
    nop side 1 [3]
    nop side 0 [3]
```

`.csr` sets up the chip and `.text` is the code. Assemble it with Python 3.11 or newer:

```sh
python firmware/assembler/pem_asm.py firmware/assembler/examples/square_wave.pem
```

This saves `square_wave.bin`, which holds the UART packets that load the program. To run it, connect to the chip's UART at 115200 baud, 8N1, and send:

| Step | Send (hex) | What it does |
| --- | --- | --- |
| 1 | `C1 01 00 01` | Resets the cores |
| 2 | The contents of `square_wave.bin` | Loads the program and settings |
| 3 | `C0 07 00 00`, then `C0 02 00 00` | Checks for errors. The replies should be `C0 07 00 00` and `C0 02 00 01`. |
| 4 | `C1 20 00 02` | Starts CORE0 |

The [programming guide](docs/hardware_programming_guide.md) explains the language and every step.

## Pins

| Pin | Name | Use |
| --- | --- | --- |
| `ui_in[0]` | UART_RX | Commands from the host |
| `ui_in[1]` | SPI_MISO | Data from the microcontroller |
| `ui_in[7:2]` | PHY5-PHY0 | Protocol pins, input only |
| `uo_out[0]` | UART_TX | Replies to the host |
| `uo_out[1]` | SPI_SCLK_RX | SPI clock for data from the microcontroller |
| `uo_out[2]` | SPI_SCLK_TX | SPI clock for data to the microcontroller |
| `uo_out[3]` | SPI_MOSI | Data to the microcontroller |
| `uo_out[7:4]` | PHY9-PHY6 | Protocol pins, output only |
| `uio[7:0]` | PHY17-PHY10 | Protocol pins, bidirectional |

## Documentation

**Programming the chip**

- [Hardware programming guide](docs/hardware_programming_guide.md): start here. Registers, assembly language, loading, and a full example.
- [Instruction set](docs/isa.md): timing, side-set, flags, and pins.
- [Instruction guide](docs/instruction_guide.md): each instruction in detail, with examples.
- [CSR map](docs/csr_map.md): every register and field.
- [Assembler](firmware/assembler/README.md)

**Hardware blocks**

- [L1: PEm system](src/L1-PEm-system/L1_PEM_SYSTEM.md)
- [L2: UART controller](src/L1-PEm-system/L2-uart-controller/L2_UART.md)
- [L2: Programmer](src/L1-PEm-system/L2-programmer/L2_PROGRAMMER.md)
- [L2: PEm Link](docs/pem-link_documentation.md)
- [L2: PEm engine](src/L1-PEm-system/L2-PEm-engine/L2_PEM_ENGINE.md)
- [L3: Core array and sync flags](docs/pem_core_array.md)
- [L3: GPIO mapping table](docs/gpio_mapping_table.md)
- [L4: PEm core](docs/pem_core.md)

**Testing and tools**

- [Running the tests](test/README.md)
- [PEm Link verification findings](test/block-level-tests/L2-pem-link/FINDINGS.md)
- [Core waveforms](docs/pem_core_waveforms.md)
- [Core synthesis](docs/pem_core_synthesis.md)
- [Tiny Tapeout datasheet page](docs/info.md)

## Run the tests

You need [Icarus Verilog](https://steveicarus.github.io/iverilog/), Make, and Python. From the repository root:

```sh
pip install -r test/requirements.txt
make -C test                          # chip tests
python -m pytest firmware/assembler   # assembler tests
```

## Repository layout

| Folder | Contents |
| --- | --- |
| `src/` | The chip, in SystemVerilog. Folders follow the block levels, L1 to L4. |
| `test/` | Top-level and block-level tests, in Python with cocotb |
| `firmware/` | Software for using the chip |
| `docs/` | Documentation |

## License

[Apache 2.0](LICENSE)
