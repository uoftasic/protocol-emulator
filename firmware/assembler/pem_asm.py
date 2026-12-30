# PEm assembler
# usage: python pem_asm.py program.pem [--c-array]
#
# saves program.bin (and program.h with --c-array) next to the input file
# Encodings are from the HPG (hardware programming guide)

import os
import re
import sys

MAX_WORDS = 32

# UART programmer commands, see L2_PROGRAMMER.md
CMD_IMEM_WR = 0x11
CMD_CSR_WR = 0xC1


class AsmError(Exception):
    pass


# operand tables, HPG 3.2
JMP_COND = {"always": 0, "!x": 1, "x--": 2, "!y": 3, "y--": 4, "x!=y": 5, "pin": 6, "!osre": 7}
IN_SRC = {"pins": 0, "x": 1, "y": 2, "null": 3, "isr": 6, "osr": 7}
OUT_DEST = {"pins": 0, "x": 1, "y": 2, "null": 3, "pindirs": 4, "pc": 5, "isr": 6}
MOV_DEST = {"pins": 0, "x": 1, "y": 2, "pc": 4, "isr": 5, "osr": 6}
MOV_SRC = {"pins": 0, "x": 1, "y": 2, "null": 3, "core_id": 4, "isr": 6, "osr": 7}
SET_DEST = {"pins": 0, "x": 1, "y": 2, "pindirs": 4, "in_base": 5, "out_base": 7}

GLOBAL_REGS = {
    "CAPABILITIES": 0x00, "CORE_CTRL": 0x01, "CORE_STATUS": 0x02, "SYNC_STATE": 0x03,
    "SYNC_SET": 0x04, "SYNC_CLEAR": 0x05, "SYNC_STATUS": 0x06, "GMT_STATUS": 0x07,
    "PHY_TYPES": 0x1C,
}

# position in this list = register number inside the core
CORE_REGS = ["SM_CTRL", "SM_STATUS", "PC", "WRAP", "SHIFT_CTRL", "SHIFT_THRESH", "CLKDIV", "X",
             "Y", "ISR", "OSR", "SHIFT_COUNT", "INIT_PC", "PIN_CTRL", "PIN_OUT", "PIN_DIR"]


def clean(line):
    return line.split(";")[0].strip()


def to_number(text):
    try:
        return int(text, 0)  # base 0 handles 0x and 0b too
    except ValueError:
        raise AsmError(f"expected a number, got '{text}'")


def check(name, value, low, high):
    if value < low or value > high:
        raise AsmError(f"{name} must be {low} to {high}, got {value}")
    return value


def lookup(table, name, kind):
    name = name.lower()
    if name not in table:
        raise AsmError(f"unknown {kind} '{name}'")
    return table[name]


def split_args(text, count):
    args = [a.strip() for a in text.split(",")]
    if len(args) != count or "" in args:
        raise AsmError(f"expected {count} operands, got '{text}'")
    return args


# ---- instructions ----
# each of these returns the bottom 8 bits, make_word() adds the rest

def encode_jmp(text, labels):
    cond, target = split_args(text, 2)
    if target not in labels:
        raise AsmError(f"no label called '{target}'")
    return lookup(JMP_COND, cond.replace(" ", ""), "jmp condition") << 5 | labels[target]


def encode_wait(text, labels):
    # wait 1 pin 3  /  wait 0 irq 2 rel
    args = text.lower().split()
    if len(args) < 3 or args[1] not in ("pin", "irq") or args[3:] not in ([], ["rel"]):
        raise AsmError("wait should look like 'wait 1 pin 3' or 'wait 0 irq 2 rel'")
    polarity = check("polarity", to_number(args[0]), 0, 1)
    index = check("wait index", to_number(args[2]), 0, 7)
    if args[1] == "pin":
        if "rel" in args:
            raise AsmError("rel only works with irq")
        return polarity << 7 | 1 << 5 | index
    rel = "rel" in args
    return polarity << 7 | 2 << 5 | rel << 4 | index


def encode_in(text, labels):
    src, count = split_args(text, 2)
    count = check("bit count", to_number(count), 1, 8)
    return lookup(IN_SRC, src, "in source") << 5 | count % 8  # 8 is stored as 0


def encode_out(text, labels):
    dest, count = split_args(text, 2)
    count = check("bit count", to_number(count), 1, 8)
    return lookup(OUT_DEST, dest, "out destination") << 5 | count % 8


def push_pull(text, condition):
    args = text.lower().split()
    bits = 0
    if args and args[0] == condition:
        bits |= 1 << 6
        args = args[1:]
    if args == [] or args == ["block"]:
        bits |= 1 << 5
    elif args != ["noblock"]:
        raise AsmError(f"expected [{condition}] [block/noblock], got '{text}'")
    return bits


def encode_push(text, labels):
    return push_pull(text, "iffull")


def encode_pull(text, labels):
    return 1 << 7 | push_pull(text, "ifempty")


def encode_mov(text, labels):
    dest, src = split_args(text, 2)
    op = 0
    if src.startswith("!"):
        op = 1
        src = src[1:].strip()
    elif src.lower().split()[0] == "rev":
        op = 2
        src = src[3:].strip()
    return lookup(MOV_DEST, dest, "mov destination") << 5 | op << 3 | lookup(MOV_SRC, src, "mov source")


def encode_irq(text, labels):
    # irq set 5 [rel] [wait]  /  irq clr 1 [rel]
    args = text.lower().split()
    if len(args) < 2 or args[0] not in ("set", "clr") \
            or args[2:] not in ([], ["rel"], ["wait"], ["rel", "wait"]):
        raise AsmError("irq should look like 'irq set 5 rel wait' or 'irq clr 1 rel'")
    flag = check("irq flag", to_number(args[1]), 0, 7)
    clear = args[0] == "clr"
    wait = "wait" in args
    rel = "rel" in args
    if clear and wait:
        raise AsmError("wait only works with irq set")
    return clear << 7 | wait << 6 | rel << 5 | flag


def encode_set(text, labels):
    dest, value = split_args(text, 2)
    dest_num = lookup(SET_DEST, dest, "set destination")
    limit = 31
    if dest.lower() in ("in_base", "out_base"):
        limit = 7
    return dest_num << 5 | check("set value", to_number(value), 0, limit)


def encode_nop(text, labels):
    if text:
        raise AsmError("nop doesn't take operands")
    return encode_mov("y, y", labels)


INSTRUCTIONS = {
    "jmp": (0, encode_jmp),
    "wait": (1, encode_wait),
    "in": (2, encode_in),
    "out": (3, encode_out),
    "push": (4, encode_push),
    "pull": (4, encode_pull),
    "mov": (5, encode_mov),
    "irq": (6, encode_irq),
    "set": (7, encode_set),
    "nop": (5, encode_nop),  # nop is just mov y, y
}


def make_word(opcode, operands, side, delay, sideset):
    # side-set and delay share bits 12:8
    delay_bits = 5 - sideset
    check("delay", delay, 0, 2**delay_bits - 1)
    check("side", side, 0, 2**sideset - 1)
    middle = side << delay_bits | delay
    return opcode << 13 | middle << 8 | operands


def encode_line(line, labels, sideset):
    delay = 0
    side = 0

    # take [delay] off the end, then side, whatever is left is the instruction
    match = re.search(r"\[([^\[\]]*)\]$", line)
    if match:
        delay = to_number(match.group(1).strip())
        line = line[:match.start()].strip()

    match = re.search(r"\sside\s+(\S+)$", line, re.IGNORECASE)
    if match:
        if sideset == 0:
            raise AsmError("side needs .text sideset=1 or 2")
        side = to_number(match.group(1))
        line = line[:match.start()].strip()
    elif sideset > 0:
        # the chip always drives the side-set pins, so forgetting this would set them to 0
        raise AsmError("missing side")

    parts = line.split(maxsplit=1)
    if not parts:
        raise AsmError("missing instruction")
    operands = parts[1] if len(parts) > 1 else ""
    opcode, encode = lookup(INSTRUCTIONS, parts[0], "instruction")
    return make_word(opcode, encode(operands, labels), side, delay, sideset)


# ---- csr section ----

def get_address(name):
    core = re.fullmatch(r"CORE(\d+)\.(\w+)", name)
    phy = re.fullmatch(r"PHY_MAP\[(.+)\]", name)
    raw = re.fullmatch(r"\[(.+)\]", name)
    if core:
        num = check("core", int(core.group(1)), 0, 3)
        if core.group(2) not in CORE_REGS:
            raise AsmError(f"unknown core register '{core.group(2)}'")
        addr = 0x20 + 16 * num + CORE_REGS.index(core.group(2))
    elif phy:
        addr = 0x08 + check("PHY_MAP pin", to_number(phy.group(1).strip()), 0, 17)
    elif raw:
        addr = check("address", to_number(raw.group(1).strip()), 0, 0xFF)
    elif name in GLOBAL_REGS:
        addr = GLOBAL_REGS[name]
    else:
        raise AsmError(f"unknown register '{name}'")

    if addr in (0x00, 0x03, 0x1C, 0x1D, 0x1E) or core_reg(addr) in ("PC", "SHIFT_COUNT"):
        raise AsmError(f"{name} is read-only")
    return addr


def core_reg(addr):
    # name of the core register at this address, None if it isn't one
    if 0x20 <= addr <= 0x5F:
        return CORE_REGS[addr % 16]
    return None


def div(text, names):
    if text in names:
        x = names[text]
    else:
        try:
            x = float(text)
        except ValueError:
            raise AsmError(f"div needs a number, got '{text}'")
    if not 1 <= x < 4096:
        raise AsmError(f"div must be from 1.0 to 4095.9375, got {text}")
    if x * 16 != int(x * 16):
        raise AsmError(f"div({text}) is not a multiple of 1/16")
    return int(x * 16)


def get_value(text, names):
    match = re.fullmatch(r"(\w+)\s*\((.*)\)", text)
    if match:
        helper = match.group(1).lower()
        args = match.group(2)
        if helper == "div":
            return div(args.strip(), names)
        if helper == "wrap":
            bottom, top = [get_value(a, names) for a in split_args(args, 2)]
            check("wrap bottom", bottom, 0, 31)
            check("wrap top", top, 0, 31)
            return 0x400 + (top << 5) + bottom
        if helper == "map":
            core, lane = [get_value(a, names) for a in split_args(args, 2)]
            check("map core", core, 0, 3)
            check("map lane", lane, 0, 7)
            return 0x20 + (core << 3) + lane
        if helper == "pinctrl":
            base, count, jmp = [get_value(a, names) for a in split_args(args, 3)]
            check("pinctrl base", base, 0, 7)
            check("pinctrl count", count, 0, 2)
            check("pinctrl jmp", jmp, 0, 7)
            return base + (jmp << 4) + (count << 8)
        raise AsmError(f"unknown helper '{helper}'")

    if text in names:
        return names[text]
    if re.fullmatch(r"[A-Za-z_]\w*", text):
        raise AsmError(f"'{text}' is not defined")
    return to_number(text)


def check_csr(addr, value, sideset):
    # the chip rejects these when loading so catch them here
    check("value", value, 0, 0xFFFF)
    reg = core_reg(addr)
    if reg == "CLKDIV":
        check("CLKDIV", value, 0x10, 0xFFFF)
    elif reg in ("X", "Y", "ISR", "OSR", "PIN_OUT", "PIN_DIR"):
        check(reg, value, 0, 0xFF)
    elif reg == "PIN_CTRL":
        base = value & 7
        count = value >> 8 & 3
        if count != sideset:
            raise AsmError(f"PIN_CTRL side-set count is {count} but .text has sideset={sideset}")
        if base + count > 8:
            raise AsmError("side-set goes past lane 7")


def add_pin_ctrl(csr_writes, sideset):
    # restarting a core doesn't clear PIN_CTRL, so without this a program could end up
    # with the side-set count of whatever ran before it
    cores = sorted({(addr - 0x20) // 16 for addr, _ in csr_writes if core_reg(addr)})
    if not cores:
        raise AsmError("no core is set up in .csr, need at least one CORE<n> setting")

    addrs = [addr for addr, _ in csr_writes]
    for core in cores:
        pin_ctrl = 0x2D + 16 * core
        if pin_ctrl in addrs:
            continue
        if sideset > 0:
            raise AsmError(f"CORE{core} needs a PIN_CTRL because .text has sideset={sideset}")
        # has to go before the core's other writes, in case one of them starts it
        base = 0x20 + 16 * core
        first = 0
        while not base <= csr_writes[first][0] < base + 16:
            first += 1
        csr_writes.insert(first, (pin_ctrl, 0))


def add_name(names, name, value):
    if not re.fullmatch(r"[A-Za-z_]\w*", name):
        raise AsmError(f"'{name}' is not a valid name")
    if name in names:
        raise AsmError(f"'{name}' is already used")
    names[name] = value


# ---- putting it together ----

def read_sections(source):
    csr = []
    text = []
    section = None
    sideset = None
    text_line = 0

    for num, line in enumerate(source.splitlines(), start=1):
        line = clean(line)
        if line == "":
            continue
        if line.lower() == ".csr":
            section = csr
        elif line.lower().startswith(".text"):
            match = re.fullmatch(r"\.text(\s+sideset\s*=\s*([012]))?", line, re.IGNORECASE)
            if not match:
                raise AsmError(f"line {num}: expected '.text' or '.text sideset=N' (N = 0 to 2)")
            new = int(match.group(2) or 0)
            if sideset is not None and new != sideset:
                raise AsmError(f"line {num}: every .text needs the same sideset")
            sideset = new
            section = text
            text_line = num
        elif line.startswith("."):
            raise AsmError(f"line {num}: unknown directive '{line}'")
        elif section is None:
            raise AsmError(f"line {num}: needs to be under .csr or .text")
        else:
            section.append((num, line))

    return csr, text, sideset or 0, text_line


def assemble(source):
    """Returns (csr_writes, words). csr_writes is a list of (address, value)."""
    csr, text, sideset, text_line = read_sections(source)
    names = {}  # labels and lets
    instructions = []
    csr_writes = []
    words = []
    num = 0

    try:
        # pass 1: find the labels
        for num, line in text:
            if line.endswith(":"):
                add_name(names, line[:-1].strip(), len(instructions))
            else:
                instructions.append((num, line))
                if len(instructions) > MAX_WORDS:
                    raise AsmError(f"too many instructions, max is {MAX_WORDS}")
        if text and text[-1][1].endswith(":"):
            raise AsmError("label has no instruction after it")
        labels = dict(names)

        # pass 2: convert everything
        for num, line in csr:
            left, _, right = line.partition("=")
            left = left.strip()
            right = right.strip()
            if left == "" or right == "":
                raise AsmError("expected 'REGISTER = value'")
            if left.lower().split()[0] == "let":
                add_name(names, left[3:].strip(), get_value(right, names))
                continue
            addr = get_address(left)
            value = get_value(right, names)
            check_csr(addr, value, sideset)
            csr_writes.append((addr, value))

        for num, line in instructions:
            words.append(encode_line(line, labels, sideset))

        if instructions:
            num = text_line
            add_pin_ctrl(csr_writes, sideset)
    except AsmError as e:
        raise AsmError(f"line {num}: {e}")

    return csr_writes, words


def make_bin(csr_writes, words):
    # 4 bytes per packet: command, address, data high, data low
    # instructions go first because the chip ignores them once a core is running
    data = []
    for addr, word in enumerate(words):
        data += [CMD_IMEM_WR, addr, word >> 8, word & 0xFF]
    for addr, value in csr_writes:
        data += [CMD_CSR_WR, addr, value >> 8, value & 0xFF]
    return bytes(data)


def make_c_array(name, csr_writes, words):
    name = re.sub(r"\W", "_", name, flags=re.ASCII)
    if name[0].isdigit():
        name = "_" + name
    lines = ["#include <stdint.h>", "", f"static const uint16_t {name}_words[] = {{"]
    for addr, word in enumerate(words):
        lines.append(f"    0x{word:04X},  /* {addr} */")
    lines += ["};", "", "/* CSR writes in order: address, value */"]
    lines.append(f"static const uint16_t {name}_csrs[][2] = {{")
    for addr, value in csr_writes:
        lines.append(f"    {{0x{addr:02X}, 0x{value:04X}}},")
    lines.append("};")
    return "\n".join(lines) + "\n"


def main():
    args = sys.argv[1:]
    c_array = "--c-array" in args
    if c_array:
        args.remove("--c-array")
    if len(args) != 1 or args[0].startswith("-"):
        print("usage: python pem_asm.py program.pem [--c-array]")
        return 1

    path = args[0]
    base, ext = os.path.splitext(path)
    if ext.lower() in (".bin", ".h"):
        print(f"error: {path} would get overwritten by the output, rename it to .pem")
        return 1

    try:
        with open(path, encoding="utf-8-sig") as f:
            csr_writes, words = assemble(f.read())
        if c_array and not words:
            raise AsmError("no instructions to put in the C array")

        print("CSR writes:")
        for addr, value in csr_writes:
            print(f"  0x{addr:02X} = 0x{value:04X}")
        print(f"Instructions ({len(words)}/{MAX_WORDS}):")
        for addr, word in enumerate(words):
            print(f"  {addr:2}: 0x{word:04X}")

        with open(base + ".bin", "wb") as f:
            f.write(make_bin(csr_writes, words))
        print(f"saved {base}.bin")
        if c_array:
            with open(base + ".h", "w") as f:
                f.write(make_c_array(os.path.basename(base), csr_writes, words))
            print(f"saved {base}.h")
    except (AsmError, OSError, UnicodeDecodeError) as e:
        print(f"error: {e}")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
