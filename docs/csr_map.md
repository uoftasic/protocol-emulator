# CSR map

Every control and status register (CSR) in the chip. Addresses are 8 bits and data is 16 bits. The host reads and writes them over UART with the commands in [L2_PROGRAMMER.md](../src/L1-PEm-system/L2-programmer/L2_PROGRAMMER.md).

Reads have no side effects. Reserved bits read 0 and ignore writes. Access types: **RO** read only, **RW** read and write, **WO** write only (reads 0), **W1C** write 1 to clear.

| Address | Registers |
| --- | --- |
| 0x00-0x02 | [Global control and status](#global-registers) |
| 0x03-0x06 | [Sync flags](#sync-flags) |
| 0x07-0x1E | [GPIO mapping table](#gpio-mapping-table) |
| 0x1F | Reserved. Reads 0, writes are ignored. |
| 0x20-0x2F | [CORE0](#core-registers) |
| 0x30-0x3F | CORE1 |
| 0x40-0x4F | CORE2 |
| 0x50-0x5F | CORE3 |
| 0x60-0x6F | PEm Link. See [Link CSR layout](../src/L1-PEm-system/L2-PEm-engine/L2_PEM_ENGINE.md#link-csr-layout-0x60-0x6f-owned-by-pem-link--l1). |
| 0x70-0xFF | Unused. Reads 0, writes are rejected. |

## Global registers

| Address | Name | Access | Bits |
| --- | --- | --- | --- |
| 0x00 | CAPABILITIES | RO | [3:0] number of cores - 1. [8:4] number of physical pins - 1. [11:9] lanes per core - 1. Reads 0x0F13. |
| 0x01 | CORE_CTRL | RW | [0] write 1 to soft-reset all cores, reads 0. [1] FREEZE: 1 stops all cores. Every write sets FREEZE from bit 1. |
| 0x02 | CORE_STATUS | RO, bit 2 W1C | [0] all cores halted. [1] at least one core stalled. [2] ERROR: a write was rejected. |

ERROR is sticky. It is set by a rejected write to a global, sync, core, or Link register, or to an unused address. Errors from the GPIO mapping table are only in GMT_STATUS. An instruction memory write that is dropped does not set any error bit.

## Sync flags

| Address | Name | Access | Bits |
| --- | --- | --- | --- |
| 0x03 | SYNC_STATE | RO | [7:0] level of each flag. |
| 0x04 | SYNC_SET | WO | [7:0] write 1 to set a flag. |
| 0x05 | SYNC_CLEAR | WO | [7:0] write 1 to clear a flag. |
| 0x06 | SYNC_STATUS | RO, W1C | [0] COLLISION: two or more cores wrote the same flag on the same clock. |

SYNC_SET and SYNC_CLEAR are rejected unless all cores are halted. How the flags work is in [isa.md](isa.md#sync-flags).

## GPIO mapping table

| Address | Name | Access | Bits |
| --- | --- | --- | --- |
| 0x07 | GMT_STATUS | RO, [4:1] W1C | Below. |
| 0x08-0x19 | PHY_MAP[0]-PHY_MAP[17] | RW | [2:0] lane. [4:3] core. [5] enable. |
| 0x1A-0x1B | PHY_MAP[18]-PHY_MAP[19] | | No such pins in this build. Reads 0, writes set INVALID_SELECTION. |
| 0x1C | PHY_TYPES_0 | RO | Type of pins 0-7, 2 bits per pin. |
| 0x1D | PHY_TYPES_1 | RO | Type of pins 8-15. |
| 0x1E | PHY_TYPES_2 | RO | Type of pins 16-17. |

Pin types: 00 not present, 01 input, 10 output, 11 bidirectional.

| GMT_STATUS bit | Name | Meaning |
| --- | --- | --- |
| 0 | BUSY | A mapping is being checked. Read only. |
| 1 | DUPLICATE | That core and lane are already connected to another pin. |
| 2 | INVALID_SELECTION | The pin or core does not exist, or the register is read only. |
| 3 | WRITE_WHILE_RUNNING | PHY_MAP was written while a core was not halted. |
| 4 | WRITE_WHILE_BUSY | PHY_MAP was written during another check. |

To connect a pin, write `0x20 | core << 3 | lane` to its PHY_MAP register. For example, writing 0x33 to 0x0E connects pin 6 to CORE2 lane 3. To disconnect it, write 0.

Each core lane can connect to one pin only. A new connection is checked against all the others, which takes 18 clocks. If it is a duplicate, the old mapping stays in place and DUPLICATE is set. To move a lane to another pin, disconnect the old pin first.

Details are in [gpio_mapping_table.md](gpio_mapping_table.md).

## Core registers

Each core has 16 registers at `0x20 + 16 * core + index`. For example, CORE2's CLKDIV is at 0x46.

| Index | Name | Access | Soft reset | Use |
| --- | --- | --- | --- | --- |
| 0x0 | SM_CTRL | RW | 0 | Run, step, halt, or reset the core. |
| 0x1 | SM_STATUS | RO, bit 3 W1C | | What the core is doing. |
| 0x2 | PC | RO | INIT_PC | Address of the next instruction. |
| 0x3 | WRAP | RW | Keeps value | Loop part of the program with no jump. |
| 0x4 | SHIFT_CTRL | RW | Keeps value | Shift directions, autopull, autopush. |
| 0x5 | SHIFT_THRESH | RW | Keeps value | Pull and push thresholds. |
| 0x6 | CLKDIV | RW | Keeps value | Clock divider. |
| 0x7 | X | RW | 0 | Scratch register. |
| 0x8 | Y | RW | 0 | Scratch register. |
| 0x9 | ISR | RW | 0 | Input shift register. |
| 0xA | OSR | RW | 0 | Output shift register. |
| 0xB | SHIFT_COUNT | RO | ISR 0, OSR 8 | Bits shifted so far. |
| 0xC | INIT_PC | RW | Keeps value | Start address, loaded into PC on a soft reset. |
| 0xD | PIN_CTRL | RW | Keeps value | Side-set lanes and the `jmp pin` lane. |
| 0xE | PIN_OUT | RW | 0 | Output level of each lane. |
| 0xF | PIN_DIR | RW | 0 | Direction of each lane, 1 = output. |

A full reset (`rst_n`) clears every register to 0, except CLKDIV, which resets to 0x0010, and the OSR count, which resets to 8.

Except for SM_CTRL and SM_STATUS, a core register can be written only while that core is halted with no queued step and no blocked instruction. Otherwise the write is rejected, the register keeps its value, and CORE_STATUS bit 2 is set.

### Fields

| Register | Bits | Meaning |
| --- | --- | --- |
| SM_CTRL | [0] | STEP |
| | [1] | RUN |
| | [2] | RESET, reads 0 |
| WRAP | [4:0] | Bottom: the address to go back to. |
| | [9:5] | Top: the last address of the loop. |
| | [10] | Enable |
| SHIFT_CTRL | [0] | `out` direction: 1 right, 0 left. |
| | [1] | `in` direction: 1 right, 0 left. |
| | [2] | Autopull enable |
| | [3] | Autopush enable |
| SHIFT_THRESH | [2:0] | Pull threshold, 1-7. 0 means 8. |
| | [5:3] | Push threshold, 1-7. 0 means 8. |
| CLKDIV | [15:4] | Whole part |
| | [3:0] | Sixteenths |
| X, Y, ISR, OSR, PIN_OUT, PIN_DIR | [7:0] | Value. A write with any of [15:8] set is rejected. |
| SHIFT_COUNT | [3:0] | ISR count, 0-8 |
| | [7:4] | OSR count, 0-8 |
| PC, INIT_PC | [4:0] | Address, 0-31 |
| PIN_CTRL | [2:0] | SIDESET_BASE: first side-set lane. |
| | [6:4] | JMP_PIN: lane read by `jmp pin`. |
| | [9:8] | SIDESET_COUNT: 0, 1, or 2. |

- **CLKDIV** is the number of system clocks per enable tick, from 1.0 (0x0010) to 4095.9375 (0xFFFF). Values below 1.0 are rejected. A fractional value mixes two spacings to get the right average: at 1.5, ticks are 1 or 2 clocks apart.
- **PIN_CTRL** is rejected if SIDESET_COUNT is 3, or if SIDESET_BASE + SIDESET_COUNT is above 8 with side-set on.
- Writing **ISR** or **OSR** also sets its count to 0.
- Writing **INIT_PC** does not move PC. To start from a new address, write INIT_PC, soft-reset the core, then run it.
- A soft reset keeps **PIN_CTRL**, so a program has to set it even when it does not use side-set. The assembler does this.

### SM_CTRL commands

| Write | Effect |
| --- | --- |
| 0x0000 | **Halt.** The current instruction and its delay finish first. An instruction that is stalled is kept and continues on the next step or run. |
| 0x0001 | **Step.** Run one instruction, including its delay, then stop. |
| 0x0002 | **Run.** Run until halted. |
| 0x0003 | Same as 0x0002. |
| 0x0004 | **Reset.** Soft-reset the core and leave it halted. Works at any time. |

- One step can be queued while an instruction is running. Writing more steps before it starts still gives one step.
- Write these values directly. Reading SM_CTRL, changing a bit, and writing it back can start an extra step.
- STEP going back to 0 means the instruction started, not that it finished. Wait for RUNNING to be 0.

If two things happen on the same clock, this order applies:

| Event | Result |
| --- | --- |
| Reset | Clears STEP and RUN, and cancels everything else the core would do on that clock. |
| Write with RUN = 1 | RUN is set and STEP is cleared. |
| Write with RUN = 0 | RUN is cleared and STEP takes the written value, even if an earlier step starts on that clock. |
| A step starts | STEP is cleared. |

### SM_STATUS

| Bits | Name | Meaning |
| --- | --- | --- |
| [0] | RUNNING | An instruction is executing, stalled, or in its delay, a step is queued, or the core is free to run. |
| [1] | STALLED | The current instruction is waiting for something. |
| [2] | WAITING_SYNC | It is waiting for a sync flag. |
| [3] | INVALID | A reserved encoding was executed. Write 1 to clear. A soft reset does not clear it. |
| [4] | SAFE_IDLE | No instruction in progress, no step queued, and not running. |
| [7:5] | STALL_CAUSE | 0 none, 1 pin, 2 sync flag, 3 TX FIFO empty, 4 RX FIFO full. |
| [8] | FROZEN_IDLE | No instruction in progress and no step queued. |
| [9] | FROZEN_RETAINED | Halted while an instruction was stalled. |

FREEZE does not affect SAFE_IDLE. A core that was running when it was frozen has RUNNING = 0, SAFE_IDLE = 0, and FROZEN_IDLE = 1.

## When shared writes are accepted

| Write | Needs | If not |
| --- | --- | --- |
| Instruction memory | SAFE_IDLE on all cores, or FROZEN_IDLE on all cores while FREEZE is set | Dropped with no error |
| SYNC_SET, SYNC_CLEAR | Same | Rejected, sets CORE_STATUS bit 2 |
| PHY_MAP | Same, and no core has FROZEN_RETAINED | Rejected, sets WRITE_WHILE_RUNNING |
| Link registers | Nothing | |

The simplest way to meet all of these is to write CORE_CTRL = 0x0001, which soft-resets every core.
