# Hardware Programming Guide (HPG)

How to write a program for the Protocol Emulator (PEm), load it, and run it. Numbers are decimal unless prefixed `0x` or `0b`.

More detail is in the [instruction set](isa.md), the [instruction guide](instruction_guide.md), and the [CSR map](csr_map.md).

## 1. Model

- 4 cores (CORE0-CORE3), each with 8 VIO lanes and a 16-register CSR bank.
- Shared IMEM: 32 x 16, read asynchronously by each core. Not cleared by reset.
- 8 shared sync flags. 18 PHY pins, mapped to core lanes by the GPIO mapping table (GMT).
- Core state: X, Y, ISR, OSR (8 bits, reset 0); ISR and OSR counts (4 bits; OSR count resets to 8); PC (5 bits, reset 0); PIN_OUT, PIN_DIR (per lane, bit n = lane n, DIR 1 = output); IN_BASE, OUT_BASE (3 bits, reset 0, written only by `set`).
- Enable tick every CLKDIV/16 system clocks on average. An instruction takes 2 + 2D enable ticks (D = delay); at CLKDIV 0x0010 and D = 0, that is 2 clocks. A blocked instruction does not commit; it retries each tick.

| PHY | Type | Tiny Tapeout pin |
| --- | --- | --- |
| 0-5 | Input (two-flop synchronized) | `ui_in[n+2]` |
| 6-9 | Output | `uo_out[n-2]` |
| 10-17 | Bidirectional | `uio[n-10]` |
- Output-only pins drive PIN_OUT of their mapped lane regardless of PIN_DIR. Bidirectional pins drive PIN_OUT when the lane's PIN_DIR bit is 1.
- Pin types are fixed at build time (read at 0x1C-0x1E). UART and SPI are not in the GMT.

## 2. CSR map

### 2.1 Address decode

| Address | Target | Read | Write |
| --- | --- | --- | --- |
| 0x00-0x06 | Global and sync | 2.2 | 2.2, 2.4 |
| 0x07-0x1E | GMT | 2.5 | 2.5 |
| 0x1F | Reserved | 0 | Ignored |
| 0x20-0x5F | Core bank n = (addr - 0x20) >> 4 | 2.3 | 2.3 |
| 0x60-0x6F | Link CSR port ([layout](../src/L1-PEm-system/L2-PEm-engine/L2_PEM_ENGINE.md#link-csr-layout-0x60-0x6f-owned-by-pem-link--l1)) | Link | Forwarded to Link; not gated by cores |
| 0x70-0xFF | Unassigned | 0 | Rejected |

A rejected write sets CORE_STATUS[2] unless 2.5 says otherwise.

### 2.2 Global and sync registers

| Addr | Name | Access | Fields |
| --- | --- | --- | --- |
| 0x00 | CAPABILITIES | RO | 0x0F13: [3:0] NUM_CORES-1, [8:4] NUM_PHY-1, [11:9] lanes-1. Writes rejected. |
| 0x01 | CORE_CTRL | RW | Write [0] = 1: soft reset all cores (as SM_CTRL 0x4); reads 0. [1] FREEZE: loaded from bit 1 on every write; reads back at bit 1. |
| 0x02 | CORE_STATUS | RO; bit 2 W1C | [0] ALL_HALTED (no core RUNNING). [1] ANY_STALLED. [2] ERROR, sticky: set by rejected core, sync, global, or Link writes. |
| 0x03 | SYNC_STATE | RO | [7:0] flag levels. Writes rejected; sets CORE_STATUS[2]. |
| 0x04 | SYNC_SET | WO | 1 bits set flags. Gated (2.4). |
| 0x05 | SYNC_CLEAR | WO | 1 bits clear flags. Gated (2.4). |
| 0x06 | SYNC_STATUS | RO; bit 0 W1C | [0] COLLISION |

### 2.3 Core bank registers

Bank n at 0x20 + 16n; the low nibble is the local index. Idle = RUNNING 0 and no instruction in flight or retained.

| Local | Name | Access | Write when | Fields |
| --- | --- | --- | --- | --- |
| 0x0 | SM_CTRL | W: command (2.6). R: [1] RUN, [0] STEP. | Always | 2.6 |
| 0x1 | SM_STATUS | RO; bit 3 W1C | Always | 2.6 |
| 0x2 | PC | RO | Never | [4:0] |
| 0x3 | WRAP | RW | Idle | 2.7 |
| 0x4 | SHIFT_CTRL | RW | Idle | [0] OUT right; [1] IN right; [2] autopull; [3] autopush. Reset 0. |
| 0x5 | SHIFT_THRESH | RW | Idle | [2:0] pull, [5:3] push; 0 means 8. Reset 0. |
| 0x6 | CLKDIV | RW | Idle; >= 0x0010 | 2.7 |
| 0x7 | X | RW | Idle; [15:8] = 0 | [7:0] |
| 0x8 | Y | RW | Idle; [15:8] = 0 | [7:0] |
| 0x9 | ISR | RW | Idle; [15:8] = 0 | [7:0]; write clears ISR count |
| 0xA | OSR | RW | Idle; [15:8] = 0 | [7:0]; write clears OSR count |
| 0xB | SHIFT_COUNT | RO | Never | [7:4] OSR count, [3:0] ISR count |
| 0xC | INIT_PC | RW | Idle | [4:0] |
| 0xD | PIN_CTRL | RW | Idle; valid per 2.7 | 2.7 |
| 0xE | PIN_OUT | RW | Idle; [15:8] = 0 | [7:0] |
| 0xF | PIN_DIR | RW | Idle; [15:8] = 0 | [7:0]; 1 = output |

### 2.4 Sync flags and write gating

- `irq` sets or clears a flag; `wait ... irq` tests it.
- Collision: two or more requests to one flag in one cycle, unless all are `wait 1 irq` completions. The lowest CORE_ID's value applies and SYNC_STATUS[0] is set.

| Write | Requires | If not met |
| --- | --- | --- |
| IMEM (programmer) | All cores SAFE_IDLE; with FREEZE, all FROZEN_IDLE | Dropped silently |
| SYNC_SET, SYNC_CLEAR | Same as IMEM | Rejected; CORE_STATUS[2] |
| PHY_MAP (any write) | Same, and no core FROZEN_RETAINED | GMT RUNNING error |
| Core registers | Target core idle | Rejected; CORE_STATUS[2] |

### 2.5 GPIO mapping table

GMT_STATUS (0x07) reads `{errors[4:1], BUSY}`. Errors clear by writing 1. GMT errors never set CORE_STATUS[2].

| Bit | Name | Set when |
| --- | --- | --- |
| 0 | BUSY (RO) | Validation after an EN=1 PHY_MAP write; 18 clocks. Cores held while set. |
| 1 | DUPLICATE | EN=1 maps a core/lane another enabled slot uses. Slot keeps old value. |
| 2 | SELECTION | Write to 0x1A-0x1E, or EN=1 with core >= NUM_CORES |
| 3 | RUNNING | PHY_MAP write while cores are not write-safe (2.4) |
| 4 | BUSY error | PHY_MAP write while BUSY |

Request errors apply in order BUSY, RUNNING, SELECTION; the first one drops the write.

PHY_MAP[n] at 0x08 + n (n = 0-17): bit 5 EN (1 maps, 0 unmaps); bits [4:3] CORE; bits [2:0] LANE. Reads return bits [5:0].

- Reset: all unmapped. Restart and soft reset do not change slots.
- EN=0 unmaps at once with no BUSY. EN=1 sets BUSY for 18 clocks; the slot updates at the end unless DUPLICATE.
- Any PHY_MAP write during BUSY is dropped with the BUSY error. Poll GMT_STATUS bit 0 before each write.

PHY_TYPES (0x1C-0x1E, read-only): 2 bits per pin; pin n at bits [2(n%8)+1:2(n%8)] of register 0x1C + n/8. 00 absent, 01 input, 10 output, 11 bidirectional. Writes give SELECTION.

### 2.6 SM_CTRL and SM_STATUS

SM_CTRL write (bits [1:0] command; bit 2 restart):

- 0x0 Halt: clears RUN and STEP and latches halt. A ready instruction commits; a blocked one is retained (FROZEN_RETAINED).
- 0x1 Step: queues one instruction; clears RUN.
- 0x2 or 0x3 Run: sets RUN; clears a queued STEP. Bit 0 ignored.
- 0x4-0x7 Restart: PC = INIT_PC. Clears RUN, STEP, halt latch, retained instruction, X, Y, ISR, OSR, PIN_OUT, PIN_DIR, IN_BASE, OUT_BASE; ISR count 0, OSR count 8. Keeps WRAP, SHIFT_CTRL, SHIFT_THRESH, CLKDIV, INIT_PC, PIN_CTRL, and INVALID. Works while running.

SM_STATUS (read; bit 3 W1C):

| Bit | Name | Meaning |
| --- | --- | --- |
| 0 | RUNNING | In EXECUTE or DELAY; or STEP pending; or RUN with no halt request (FREEZE or GMT hold) and no halt latch |
| 1 | STALLED | STALL_CAUSE nonzero |
| 2 | WAITING_SYNC | Stalled, cause 2 |
| 3 | INVALID | Reserved encoding committed (3.1). Sticky; not cleared by restart. |
| 4 | SAFE_IDLE | No instruction in flight, no STEP, no RUN unless halt latch. Ignores FREEZE and GMT hold. |
| 7:5 | STALL_CAUSE | 0 none; 1 VIO wait; 2 IRQ wait; 3 TX unavailable; 4 RX unavailable |
| 8 | FROZEN_IDLE | No instruction in flight and no STEP. Ignores RUN and FREEZE. |
| 9 | FROZEN_RETAINED | Frozen with a blocked instruction retained |

Bits 8 and 9 can both be set. A frozen core with no STEP and no RUN reads SAFE_IDLE = 1.

### 2.7 Core configuration fields

- WRAP: [4:0] bottom, [9:5] top, [10] enable. Committing the instruction at top sets PC = bottom unless a jump or PC write took effect.
- CLKDIV: [15:4] integer, [3:0] sixteenths. Divisor = value / 16. Range 0x0010 (1.0) to 0xFFFF. Values below 0x0010 rejected. Reset 0x0010.
- PIN_CTRL: [2:0] SIDESET_BASE; [6:4] JMP_PIN; [9:8] SIDESET_COUNT (0-2; 3 rejected). Bits 3, 7, 15:10 dropped (write 0). If SIDESET_COUNT > 0, SIDESET_BASE + SIDESET_COUNT must be at most 8, or the write is rejected.

## 3. Instruction set

### 3.1 Layout

```
 15 14 13 | 12 ......... 8 | 7 ......... 0
  opcode  | side-set/delay |   operands
```

| SIDESET_COUNT | Side-set bits | Delay bits | Max delay |
| --- | --- | --- | --- |
| 0 | none | [12:8] | 31 |
| 1 | [12] | [11:8] | 15 |
| 2 | [12:11] | [10:8] | 7 |
- Side-set value V: bit 0 drives lane SIDESET_BASE, bit 1 drives SIDESET_BASE + 1. Applied to PIN_OUT on every commit; PIN_DIR is not changed.
- Opcodes: `000` JMP, `001` WAIT, `010` IN, `011` OUT, `100` PUSH/PULL, `101` MOV, `110` IRQ, `111` SET.
- A reserved encoding (a reserved field in 3.2) commits as a NOP with side-set and delay applied, and sets INVALID. It does not stall.
- NOP = `mov y, y` = 0xA042 (no side-set, no delay).

### 3.2 Families

Operand fields are bits [7:0].

- **JMP (000):** [7:5] condition: 0 always, 1 `!x`, 2 `x--`, 3 `!y`, 4 `y--`, 5 `x!=y`, 6 `pin` (lane PIN_CTRL.JMP_PIN high), 7 `!osre` (OSR count < pull threshold). `x--` and `y--` decrement on every commit. [4:0] target.
- **WAIT (001):** [7] polarity (1 high, 0 low); [6:5] source (1 PIN, 2 IRQ; 0, 3 reserved); [4:0] index. PIN: [4:3] = 0, [2:0] absolute lane. IRQ: [3] = 0, [2:0] flag, [4] relative, and polarity 1 clears the flag on completion. Relative flag = {flag[2], (flag[1:0] + CORE_ID) mod 4}.
- **IN (010):** [7:5] source (0 PINS, 1 X, 2 Y, 3 NULL, 6 ISR, 7 OSR; 4, 5 reserved); [4:3] = 0; [2:0] bit count (0 = 8). PINS are rotated so IN_BASE is bit 0. Shifts into ISR; right shift when SHIFT_CTRL[1] set.
- **OUT (011):** [7:5] destination (0 PINS, 1 X, 2 Y, 3 NULL, 4 PINDIRS, 5 PC, 6 ISR; 7 reserved); [4:3] = 0; [2:0] bit count (0 = 8). Shifts out of OSR; right shift when SHIFT_CTRL[0] set. PINS / PINDIRS write `count` lanes from OUT_BASE. PC jumps to bits [4:0] of the shifted value.
- **PUSH / PULL (100):** [7] 1 = PULL, 0 = PUSH; [6] IfFull / IfEmpty; [5] 1 = block, 0 = noblock; [4:0] = 0. PUSH copies ISR to RX and clears ISR when ISR count >= push threshold or IfFull is clear. PULL loads OSR from TX and clears OSR count when OSR count >= pull threshold or autopull is off and IfEmpty is clear. Block stalls (cause 3 TX, 4 RX). Noblock PULL with empty TX loads X into OSR; noblock PUSH with full RX drops the word.
- **MOV (101):** [7:5] destination (0 PINS, 1 X, 2 Y, 4 PC, 5 ISR, 6 OSR; 3, 7 reserved); [4:3] operation (0 copy, 1 invert, 2 reverse; 3 reserved); [2:0] source (0 PINS, 1 X, 2 Y, 3 NULL, 4 CORE_ID, 6 ISR, 7 OSR; 5 reserved). PINS destination writes all 8 lanes with bit 0 at OUT_BASE, no mask.
- **IRQ (110):** [7] 1 = clear, 0 = set; [6] 1 = wait (set only); [5] relative; [4:3] = 0; [2:0] flag. `set wait` raises the flag, then stalls (cause 2) until it reads 0. Bit 6 ignored for `clr`.
- **SET (111):** [7:5] destination (0 PINS, 1 X, 2 Y, 4 PINDIRS, 5 IN_BASE, 7 OUT_BASE; 3, 6 reserved); [4:0] data. PINS / PINDIRS: data bits drive five lanes from OUT_BASE, wrapping modulo 8, data bit 0 at OUT_BASE. X, Y: zero-extended. IN_BASE, OUT_BASE: [2:0] base; [4:3] = 0.

## 4. Assembly language

The assembler is [firmware/assembler](../firmware/assembler/README.md).

### 4.1 Source structure

- Two directives: `.csr` and `.text`. Each runs to the next directive.
- `.text [sideset=N]`: N = 0-2, default 0. N must equal the SIDESET_COUNT of every `CORE<n>.PIN_CTRL` in `.csr`. With N = 0, a core that is set up in `.csr` without PIN_CTRL gets `PIN_CTRL = 0` added by the assembler. With N = 1 or 2, every core set up in `.csr` must write PIN_CTRL.
- Instructions go to IMEM 0 upward in source order. Maximum 32 words.
- A label is written `name:` on its own line and needs an instruction after it.
- A program with instructions must set up at least one core in `.csr`.
- `;` starts a comment. Integers: decimal, `0x`, or `0b`. Mnemonics, keywords, and directives are case-insensitive; names (labels, `let`, registers) are case-sensitive.

### 4.2 CSR section

```
REG = expr          ; CSR write, applied in source order
let NAME = expr     ; named value for later expressions
```

| REG form | Example | Target |
| --- | --- | --- |
| Global | `CORE_CTRL` | 2.2 |
| Core register | `CORE0.CLKDIV` | 2.3 (n = 0-3) |
| PHY map slot | `PHY_MAP[6]` | 2.5 (n = 0-17) |
| Raw address | `[0x23]` | 0x00-0xFF |

`expr` may use integers, helpers, `let` names, and labels. A `let` name can be used only in `.csr`, after the line that defines it. A label's value is its IMEM address, so `CORE0.INIT_PC = start` is valid.

### 4.3 Helpers

| Helper | Value |
| --- | --- |
| `div(x)` | 16x; x decimal, multiple of 1/16, at least 1.0. `div(3.5)` = 0x0038. |
| `wrap(b, t)` | 0x400 + (t << 5) + b; b, t in 0-31 |
| `map(c, v)` | 0x20 + (c << 3) + v; c in 0-3, v in 0-7 |
| `pinctrl(base, count, jmp)` | base + (jmp << 4) + (count << 8); base, jmp in 0-7; count in 0-2 |

### 4.4 Instruction statements

```
jmp always, label     wait 1 pin 3         wait 0 irq 2 rel
in pins, 4            out x, 8             push iffull noblock
pull ifempty block    mov pins, !x         mov y, rev isr
irq set 5 rel wait    irq clr 1            set pins, 0x1F
set pindirs, 0x0F     set x, 31            set out_base, 3
```

- Form: `mnemonic operands [side V] [[D]]`. `[D]` is delay (default 0, max per 3.1). `side V` needs SIDESET_COUNT > 0 and V < 2^count. With SIDESET_COUNT > 0 every instruction must have a `side`, because the chip drives the side-set lanes on every commit.
- `in`/`out` bit count 1-8. `push`/`pull`: optional `iffull`/`ifempty`, then `block` (default) or `noblock`.
- `wait`: polarity, then `pin N` (0-7) or `irq N [rel]` (0-7). `irq`: `set N [rel] [wait]` or `clr N [rel]`; `wait` only with `set`.
- `mov` takes optional `!` (invert) or `rev` before the source.

### 4.5 Assembler errors

Each reports its line number:

- Undefined or redefined name or label; unknown directive, keyword, or mnemonic; malformed statement; more than 32 instruction words.
- `.text sideset=N` not matching SIDESET_COUNT in `.csr`; missing PIN_CTRL with side-set on; `side` without side-set, missing `side` with side-set on, or V too wide; delay above maximum; reserved operand.
- `div` not a multiple of 1/16 or below 1.0; `pinctrl`, `wrap`, or `map` field out of range; REG above 0xFF; core or PHY index out of range; value above 0xFFFF.
- Value the chip would reject while loading: CLKDIV below 0x0010, an 8-bit register above 0xFF, side-set past lane 7.
- Write to a read-only register: CAPABILITIES, SYNC_STATE, PHY_TYPES, PC, SHIFT_COUNT.

### 4.6 Output

The assembler saves a `.bin` with the programmer packets of section 6 in the order to send them: IMEM words first, then the `.csr` writes. With `--c-array` it also saves a `.h` with the same words and CSR writes for the STM32 code.

## 5. Load and run sequence

1. Soft-reset all cores: `CORE_CTRL = 0x0001`. Restarts every core and clears FREEZE.
2. Read SM_STATUS of every core; bit 4 (SAFE_IDLE) must be set.
3. Write program words to IMEM from address 0.
4. Apply `.csr` writes in order. Core-register writes need that core idle.
5. Before each PHY_MAP write, poll GMT_STATUS until BUSY is clear. PHY_MAP survives restart, so unmap stale slots with EN=0.
6. Check GMT_STATUS bits 4:1 and CORE_STATUS bit 2 are 0. If any is set, the load failed: write 1 to clear it, fix the cause, and reload.
7. Start each core the program configures: `SM_CTRL = 0x2`.

The assembler's `.bin` does steps 3 and 4. Whatever sends it has to do the rest. Over UART a packet takes longer than the 18 clocks of a GMT scan, so the packets of a `.bin` can be sent back to back without polling BUSY between them.

## 6. Programmer UART transport

115200 baud, 8N1, with a 50 MHz clock. RX is `ui_in[0]` and TX is `uo_out[0]`. Every packet is 4 bytes, `CMD ADDR DATA_HI DATA_LO`, and every packet gets a 4-byte reply.

| Command | Bytes | Reply |
| --- | --- | --- |
| CSR write | `C1 addr hi lo` | `C1 addr hi lo` |
| CSR read | `C0 addr 00 00` | `C0 addr hi lo` |
| IMEM write | `11 addr hi lo` | `11 addr hi lo` |
| Ping | `A5 addr 00 00` | `A5 addr 50 45` |
| Anything else | | `EE addr 00 cmd` |

- The reply to a write is an echo. It does not mean the chip accepted the write, so check CORE_STATUS and GMT_STATUS after loading (section 5, step 6).
- IMEM writes are dropped with no error if the 2.4 gate is not met.
- If a packet stops partway for 20 ms, the bytes received so far are dropped.

The full protocol is in [L2_PROGRAMMER.md](../src/L1-PEm-system/L2-programmer/L2_PROGRAMMER.md).

## 7. Examples

### 7.1 PHY6 square wave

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

PHY 6 (`uo_out[4]`) maps to core 0 lane 7 and toggles through side-set. Each instruction is 8 enable ticks, so the loop is 16 ticks = 56 clocks (1.12 us at 50 MHz), high for 28 clocks and low for 28.

| Statement (`nop` = `mov y, y`) | Bits 15:0 | Hex |
| --- | --- | --- |
| `nop side 1 [3]` | 101 / 1 / 0011 / 01000010 | 0xB342 |
| `nop side 0 [3]` | 101 / 0 / 0011 / 01000010 | 0xA342 |

| Register | Expression | Value | Address |
| --- | --- | --- | --- |
| CORE0.CLKDIV | div(3.5) | 0x0038 | 0x26 |
| CORE0.PIN_CTRL | pinctrl(7, 1, 0) | 0x0107 | 0x2D |
| CORE0.WRAP | wrap(0, 1) | 0x0420 | 0x23 |
| CORE0.INIT_PC | start (0) | 0x0000 | 0x2C |
| PHY_MAP[6] | map(0, 7) | 0x0027 | 0x0E |

### 7.2 Loading 7.1 over the programmer

The source is [square_wave.pem](../firmware/assembler/examples/square_wave.pem). Steps 3 to 9 are the contents of its `.bin`.

| Step | Host sends | Reply | Purpose |
| --- | --- | --- | --- |
| 1 | `C1 01 00 01` | Echo | Soft-reset all cores; clears FREEZE |
| 2 | `C0 21 00 00`, `C0 31 00 00`, `C0 41 00 00`, `C0 51 00 00` | `C0 addr hi lo` each | SM_STATUS cores 0-3; bit 4 must be 1 |
| 3 | `11 00 B3 42` | Echo | IMEM[0] = 0xB342 |
| 4 | `11 01 A3 42` | Echo | IMEM[1] = 0xA342 |
| 5 | `C1 26 00 38` | Echo | CORE0.CLKDIV = 0x0038 |
| 6 | `C1 2D 01 07` | Echo | CORE0.PIN_CTRL = 0x0107 |
| 7 | `C1 23 04 20` | Echo | CORE0.WRAP = 0x0420 |
| 8 | `C1 2C 00 00` | Echo | CORE0.INIT_PC = 0 |
| 9 | `C1 0E 00 27` | Echo | PHY_MAP[6] = 0x0027 |
| 10 | `C0 07 00 00` | `C0 07 00 00` | GMT_STATUS; repeat until bit 0 = 0; expect 0x0000 |
| 11 | `C0 02 00 00` | `C0 02 00 01` | CORE_STATUS; expect 0x0001 |
| 12 | `C1 20 00 02` | Echo | CORE0.SM_CTRL = Run |
