# PEm assembler

Converts PEm assembly into the instruction words and CSR values for the chip. The syntax is in the HPG.

Run it from the top of the repo:

```
python firmware/assembler/pem_asm.py firmware/assembler/examples/square_wave.pem
```

Tests:

```
python -m pytest firmware/assembler
```

Notes:

- It only prints the result for now, the output file format isn't decided yet
- PIN_CTRL is only written if the program sets it
- If sideset is 1 or 2, every instruction needs a `side`
- Labels go on their own line
