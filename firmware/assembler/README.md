# PEm assembler

Converts PEm assembly into the instruction words and CSR values for the chip. The syntax is in the
[programming guide](../../docs/hardware_programming_guide.md#4-assembly-language) (HPG).

Run it from the top of the repo:

```
python firmware/assembler/pem_asm.py firmware/assembler/examples/square_wave.pem
```

This saves `square_wave.bin` next to the `.pem`. It's the 4 byte UART programmer packets in the order they
should be sent, instructions first and then the CSR writes. Add `--c-array` to also save `square_wave.h` for
the STM32 code. It has the instructions and the CSR writes as C arrays, in the same order as the `.bin`.

Tests:

```
python -m pytest firmware/assembler
```

Notes:

- The `.bin` only loads the program. Whatever sends it has to reset the cores before, then check for errors
  and start the cores after (HPG section 5)
- If a core is set up without PIN_CTRL, the assembler writes 0 to it so it doesn't keep the old side-set count.
  With sideset 1 or 2 it's an error instead
- If sideset is 1 or 2, every instruction needs a `side`
- Labels go on their own line
