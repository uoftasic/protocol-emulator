# Instruction guide

What each instruction does and how it is encoded. Timing, side-set, delay, and sync flag rules are in [isa.md](isa.md). Assembly syntax is in the [programming guide](hardware_programming_guide.md#4-assembly-language).

Bit numbers on this page are within the operand byte, bits [7:0] of the instruction word. Reserved values run as a `nop` and set INVALID.

## jmp

Opcode 000. `[7:5]` condition, `[4:0]` target address.

| Value | Condition | Jumps when |
| --- | --- | --- |
| 000 | `always` | Always. |
| 001 | `!x` | X is 0. |
| 010 | `x--` | X was not 0. X is then decremented. |
| 011 | `!y` | Y is 0. |
| 100 | `y--` | Y was not 0. Y is then decremented. |
| 101 | `x!=y` | X and Y differ. |
| 110 | `pin` | The lane selected by JMP_PIN is high. |
| 111 | `!osre` | OSR is not empty: OSR count is below the pull threshold. |

`x--` and `y--` decrement whether or not the jump is taken. With X = 1, `jmp x--, loop` jumps and leaves X = 0. With X = 0, it does not jump and leaves X = 0xFF.

A taken jump overrides wrap. A jump that is not taken can still wrap.

## wait

Opcode 001. `[7]` level to wait for, `[6:5]` source, `[4:0]` index.

| Source | Meaning | Index |
| --- | --- | --- |
| 00 | Reserved | |
| 01 | `pin` | `[2:0]` lane, `[4:3]` must be 0. |
| 10 | `irq` | `[2:0]` flag, `[3]` must be 0, `[4]` is `rel`. |
| 11 | Reserved | |

If the level already matches, the instruction does not stall. `wait 1 irq` clears the flag when it completes. `wait 0 irq` does not change it.

`wait ... pin` names the lane directly and does not use IN_BASE.

## in

Opcode 010. `[7:5]` source, `[4:3]` must be 0, `[2:0]` bit count (0 means 8).

| Value | Source |
| --- | --- |
| 000 | `pins`, starting at IN_BASE |
| 001 | `x` |
| 010 | `y` |
| 011 | `null` (zeros) |
| 100, 101 | Reserved |
| 110 | `isr` |
| 111 | `osr` |

Takes the low `count` bits of the source and shifts them into ISR. SHIFT_CTRL bit 1 sets the direction:

- **Right (1):** new bits enter at bit 7 and move down.
- **Left (0):** new bits enter at bit 0 and move up.

ISR count goes up by `count` and stops at 8.

With autopush on, if the new count reaches the push threshold, ISR goes to the RX FIFO and ISR and its count are cleared. If the FIFO is full, the instruction stalls before it samples or shifts anything.

## out

Opcode 011. `[7:5]` destination, `[4:3]` must be 0, `[2:0]` bit count (0 means 8).

| Value | Destination |
| --- | --- |
| 000 | `pins`, starting at OUT_BASE |
| 001 | `x` |
| 010 | `y` |
| 011 | `null` (discard) |
| 100 | `pindirs`, starting at OUT_BASE |
| 101 | `pc` (jump to the low 5 bits) |
| 110 | `isr`, and sets ISR count to the bit count |
| 111 | Reserved |

Takes `count` bits from OSR. SHIFT_CTRL bit 0 sets the direction:

- **Right (1):** takes the low bits of OSR first.
- **Left (0):** takes the high bits of OSR first.

The bits arrive at the destination right-aligned. For `pins` and `pindirs`, bit 0 goes to OUT_BASE and only `count` lanes change. Registers are zero-extended.

OSR count goes up by `count` and stops at 8.

With autopull on, if OSR count is already at the pull threshold, the instruction first loads a new byte from the TX FIFO, then shifts. If the FIFO is empty, it stalls. One `out` loads at most one byte.

## push

Opcode 100 with `[7]` = 0. `[6]` is `iffull`, `[5]` is `block`, `[4:0]` must be 0.

Sends ISR to the RX FIFO, then clears ISR and its count.

- `iffull`: does nothing unless ISR count is at the push threshold.
- `block` (default): stalls while the FIFO is full.
- `noblock`: if the FIFO is full, the byte is lost. ISR is still cleared, and the RX drop bit in LINK_DIAG is set.

## pull

Opcode 100 with `[7]` = 1. `[6]` is `ifempty`, `[5]` is `block`, `[4:0]` must be 0.

Loads OSR from the TX FIFO and sets OSR count to 0.

- `ifempty`: does nothing unless OSR count is at the pull threshold.
- `block` (default): stalls while the FIFO is empty.
- `noblock`: if the FIFO is empty, X is copied to OSR, and the TX fallback bit in LINK_DIAG is set.

With autopull on, `pull` always does nothing while OSR count is below the pull threshold, as if `ifempty` were set.

## mov

Opcode 101. `[7:5]` destination, `[4:3]` operation, `[2:0]` source.

| Value | Destination | Source |
| --- | --- | --- |
| 000 | `pins`, starting at OUT_BASE | `pins`, starting at IN_BASE |
| 001 | `x` | `x` |
| 010 | `y` | `y` |
| 011 | Reserved | `null` (zeros) |
| 100 | `pc` (jump to the low 5 bits) | `core_id` |
| 101 | `isr`, and sets ISR count to 0 | Reserved |
| 110 | `osr`, and sets OSR count to 0 | `isr` |
| 111 | Reserved | `osr` |

| Operation | Syntax | Effect |
| --- | --- | --- |
| 00 | `mov x, y` | Copy |
| 01 | `mov x, !y` | Invert all 8 bits |
| 10 | `mov x, rev y` | Reverse the order of all 8 bits |
| 11 | | Reserved |

`mov pins` writes all eight lanes. Reading `osr` does not trigger autopull.

## irq

Opcode 110. `[7]` clear, `[6]` wait, `[5]` `rel`, `[4:3]` must be 0, `[2:0]` flag.

- `irq set N`: sets the flag and continues.
- `irq clr N`: clears the flag and continues.
- `irq set N wait`: sets the flag, then stalls until it is low again. Another core clears it with `wait 1 irq` or `irq clr`.

`irq set ... wait` sets the flag once. If it loses to a lower-numbered core writing the same flag on that clock, it does not try again.

## set

Opcode 111. `[7:5]` destination, `[4:0]` value.

| Value | Destination |
| --- | --- |
| 000 | `pins`: 5 lanes starting at OUT_BASE |
| 001 | `x`, 0-31 |
| 010 | `y`, 0-31 |
| 011 | Reserved |
| 100 | `pindirs`: 5 lanes starting at OUT_BASE |
| 101 | `in_base`, 0-7 |
| 110 | Reserved |
| 111 | `out_base`, 0-7 |

`set pins` and `set pindirs` always write five lanes, including the ones where the value has a 0. The other three lanes keep their values.

For `in_base` and `out_base`, bits [4:3] must be 0.

## Examples

### Send a byte, LSB first

Sends 8 bits on lane 0. Needs SHIFT_CTRL bit 0 set (shift right) and OUT_BASE = 0.

```
    pull
    set x, 7
bit:
    out pins, 1
    jmp x--, bit
```

X starts at 7 and the loop runs 8 times, because `x--` checks X before decrementing it.

### Receive bits

```
    wait 0 pin 0
    in pins, 1
```

Waits for lane 0 to go low, then shifts one bit from lane IN_BASE into ISR. With autopush on, the byte goes to the RX FIFO when the push threshold is reached.

### Use different lanes for input and output

```
    set in_base, 0
    set out_base, 4
    in pins, 3          ; reads lanes 0, 1, 2
    out pins, 3         ; writes lanes 4, 5, 6
```

### Run different code on each core

All cores share one program. `mov pc, core_id` jumps to address 0-3, so four jumps at the start act as a table.

```
    jmp always, core0
    jmp always, core1
    jmp always, core2
    jmp always, core3
setup:
    set in_base, 0
    set out_base, 4
    mov pc, core_id
core0:
    jmp always, core0
core1:
    jmp always, core1
core2:
    jmp always, core2
core3:
    jmp always, core3
```

Set INIT_PC to `setup` on every core and soft-reset them. Each core runs the setup, then jumps to its own code. X and Y are not used. The `core0` to `core3` loops stand in for real programs.

The other way is to give each core its own INIT_PC.

### Run code on one core only

```
    mov x, core_id
    set y, 1
    jmp x!=y, others
    nop                 ; only core 1 gets here
others:
    nop
```
