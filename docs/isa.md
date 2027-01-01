# Instruction set

The rules that apply to every instruction: the instruction word, timing, program counter, sync flags, and pins. Each instruction is described in the [instruction guide](instruction_guide.md). Registers are in the [CSR map](csr_map.md).

The instruction set is based on the RP2040 PIO (RP2040 datasheet, chapter 3), cut down to 8-bit data registers.

## Core state

There are four cores, CORE0 to CORE3. Each one is a separate state machine with its own copy of everything in this table except the shared rows.

| State | Width | Use |
| --- | --- | --- |
| PC | 5 bits | Address of the next instruction. |
| INIT_PC | 5 bits | Address loaded into PC on a core soft reset. |
| CORE_ID | 8 bits, constant | Core number, 0-3. Read with `mov`. |
| X, Y | 8 bits each | Scratch registers. |
| OSR | 8 bits | Output shift register. Filled by `pull` or autopull, emptied by `out`. |
| ISR | 8 bits | Input shift register. Filled by `in`, emptied by `push` or autopush. |
| OSR count | 4 bits | Bits shifted out since OSR was loaded. Stops at 8. Resets to 8 (empty). |
| ISR count | 4 bits | Bits shifted in since ISR was cleared. Stops at 8. Resets to 0. |
| PIN_OUT | 8 bits | Output level of each lane. Holds its value until changed. |
| PIN_DIR | 8 bits | Direction of each lane: 0 input, 1 output. |
| IN_BASE, OUT_BASE | 3 bits each | First lane used by pin reads and pin writes. Set only by `set`. |
| Instruction memory | 32 x 16 bits, shared | One program image that all cores read. |
| Sync flags | 8 bits, shared | One bit per flag, visible to all cores. |

Each core also has one 8-byte TX FIFO (bytes to send on pins) and one 8-byte RX FIFO (bytes read from pins). They belong to the [PEm Link](pem-link_documentation.md). TX and RX are named from the core's side.

Registers are 8 bits wide, but protocol fields can be wider. A program sends or receives a wide field one byte at a time.

## Instruction word

| Bits | Field |
| --- | --- |
| [15:13] | Opcode |
| [12:8] | Side-set and delay |
| [7:0] | Operands |

| Opcode | Instruction | Use |
| --- | --- | --- |
| 000 | `jmp` | Jump, with an optional condition. |
| 001 | `wait` | Wait for a pin or a sync flag. |
| 010 | `in` | Shift 1-8 bits into ISR. |
| 011 | `out` | Shift 1-8 bits out of OSR. |
| 100 | `push`, `pull` | Move a byte between ISR or OSR and the FIFOs. |
| 101 | `mov` | Copy, invert, or bit-reverse a value. |
| 110 | `irq` | Set or clear a sync flag. |
| 111 | `set` | Write a constant. |

`nop` is another name for `mov y, y` (0xA042).

An encoding marked reserved runs as a `nop`, with its normal side-set, delay, and PC update. It also sets the sticky INVALID bit in SM_STATUS.

## Timing

There is no pipeline. Each core has a clock divider that produces an enable tick, and the core only moves forward on a tick. CLKDIV sets the average number of system clocks per tick.

A ready instruction takes two ticks:

1. **Fetch:** read the word at PC.
2. **Execute:** do the operation, update the registers and pins, and pick the next PC.

Each unit of delay adds two ticks, so an instruction with delay D takes **2 + 2D ticks**.

| Delay D | Ticks |
| --- | --- |
| 0 | 2 |
| 1 | 4 |
| 3 | 8 |
| 31 (side-set off) | 64 |

At 50 MHz with CLKDIV at 1.0, an instruction with no delay takes 2 clocks (40 ns), so a core runs up to 25 million instructions per second.

### Stalls

An instruction that cannot finish yet holds its PC and tries again on each tick. It changes nothing until it is ready, then it completes once. These can stall:

| Instruction | Waits for |
| --- | --- |
| `wait` | The pin or flag to reach the requested level. |
| `in` with autopush | Space in the RX FIFO. |
| `out` with autopull | A byte in the TX FIFO. |
| `push block`, `pull block` | Space in the RX FIFO, or a byte in the TX FIFO. |
| `irq set ... wait` | The flag to be cleared. |

The delay starts after the instruction completes, so a stall does not use up the delay.

`irq set ... wait` is the one exception to "changes nothing until it is ready". It sets the flag on its first execute tick and checks the flag from the next tick on, so it takes at least 3 ticks.

## Side-set and delay

Side-set changes one or two lanes in the same tick as another instruction. It shares bits [12:8] with the delay. SIDESET_COUNT in PIN_CTRL sets the split.

| SIDESET_COUNT | Side-set bits | Delay bits | Max delay |
| --- | --- | --- | --- |
| 0 | none | [12:8] | 31 |
| 1 | [12] | [11:8] | 15 |
| 2 | [12:11] | [10:8] | 7 |

- Bit 0 of the side-set value drives lane SIDESET_BASE. Bit 1 drives the next lane.
- With SIDESET_COUNT above 0, every instruction drives the side-set lanes. There is no way to skip it for one instruction.
- Side-set is applied once, when the instruction completes.
- If an instruction and its side-set write the same lane, side-set wins.
- Side-set changes levels only. It does not change PIN_DIR.

## Program counter

When an instruction completes, the next PC is the first of these that applies:

1. The target of a taken `jmp`, or of `out pc` or `mov pc`.
2. WRAP bottom, if wrap is enabled and this instruction is at WRAP top.
3. PC + 1. After 31 it goes back to 0.

Wrapping takes no extra ticks. All addresses are absolute, 0-31.

## Sync flags

Cores use the eight shared flags to signal each other. `irq` sets or clears a flag and `wait ... irq` waits for one.

- With `rel`, the core adds its CORE_ID to the low two bits of the flag number (modulo 4) and keeps bit 2. Flag 0 `rel` is flag 0 on CORE0, flag 1 on CORE1, and so on.
- `wait 1 irq` clears the flag when it completes. If several cores are waiting for the same flag, they all complete together.
- If several cores write one flag on the same clock, **the lowest CORE_ID wins**. The other writes are dropped and not retried, and SYNC_STATUS bit 0 is set.
- Several `wait 1 irq` clears of one flag on the same clock count as one write, so they do not set SYNC_STATUS.

The exact rules and a table of examples are in [pem_core_array.md](pem_core_array.md#3-shared-synchronization-flags).

## Pins

Programs use eight virtual lanes, numbered 0-7. They never name a physical pin. The [GPIO mapping table](gpio_mapping_table.md) connects lanes to physical pins through the PHY_MAP registers, so the same program can run on different pins.

| Operation | First lane |
| --- | --- |
| `in pins`, `mov ..., pins` | IN_BASE |
| `out pins`, `out pindirs`, `set pins`, `set pindirs`, `mov pins` | OUT_BASE |
| `wait ... pin N` | Lane N directly |
| `jmp pin` | JMP_PIN in PIN_CTRL |
| Side-set | SIDESET_BASE in PIN_CTRL |

- Lanes after the first follow in ascending order. IN_BASE and OUT_BASE operations wrap from lane 7 to lane 0. Side-set does not wrap.
- A lane with no physical pin reads 0. Writing it updates PIN_OUT and has no other effect.
- Input-only pins ignore PIN_OUT and PIN_DIR.
- Output-only pins always drive, ignore PIN_DIR, and read as 0.
- Bidirectional pins drive when the lane's PIN_DIR bit is 1. They can be read at any time, including while driving.
- Every input goes through a two-flop synchronizer.
