# run with: python -m pytest firmware/assembler

import os
import shutil
import sys

import pytest

from pem_asm import AsmError, assemble, main, make_bin, make_c_array

HERE = os.path.dirname(__file__)
SQUARE_WAVE = os.path.join(HERE, "examples", "square_wave.pem")


def asm(text, sideset=0):
    # assemble just instructions, returns the words
    csr = f".csr\nCORE0.PIN_CTRL = pinctrl(0, {sideset}, 0)\n"
    return assemble(f"{csr}.text sideset={sideset}\n{text}")[1]


def test_square_wave():
    # expected values are from HPG 7.1
    with open(SQUARE_WAVE) as f:
        csr_writes, words = assemble(f.read())
    assert words == [0xB342, 0xA342]
    assert csr_writes == [(0x26, 0x0038), (0x2D, 0x0107), (0x23, 0x0420), (0x2C, 0x0000), (0x0E, 0x0027)]


# these two should match uart_tx_words and spi_adc_words in pem_programs.c (stm32 branch)

def test_uart_tx():
    assert asm("""
        pull block
        set x, 7
        set pins, 0 [7]     ; start bit
    bit:
        out pins, 1 [6]
        jmp x--, bit
        set pins, 1 [6]     ; stop bit
    """) == [0x80A0, 0xE027, 0xE700, 0x6601, 0x0043, 0xE601]


def test_spi_adc():
    assert asm("""
        set in_base, 3 side 0
        pull side 0
        set pins, 4 side 0 [15]
        set x, 15 side 0 [15]
        set pins, 0 side 0 [3]
    bit:
        out pins, 1 side 0
        in pins, 1 side 1 [1]
        jmp x--, bit side 0
    """, sideset=1) == [0xE0A3, 0x80A0, 0xEF04, 0xEF2F, 0xE300, 0x6001, 0x5101, 0x0045]


@pytest.mark.parametrize("line, word", [
    ("jmp always, end", 0x0001),
    ("jmp !x, end", 0x0021),
    ("jmp x--, end", 0x0041),
    ("jmp !y, end", 0x0061),
    ("jmp y--, end", 0x0081),
    ("jmp x!=y, end", 0x00A1),
    ("jmp pin, end", 0x00C1),
    ("jmp !osre, end", 0x00E1),
    ("wait 1 pin 3", 0x20A3),
    ("wait 0 pin 7", 0x2027),
    ("wait 1 irq 2", 0x20C2),
    ("wait 0 irq 2 rel", 0x2052),
    ("in pins, 4", 0x4004),
    ("in x, 1", 0x4021),
    ("in y, 7", 0x4047),
    ("in null, 8", 0x4060),
    ("in isr, 2", 0x40C2),
    ("in osr, 3", 0x40E3),
    ("out pins, 1", 0x6001),
    ("out x, 8", 0x6020),
    ("out y, 2", 0x6042),
    ("out null, 3", 0x6063),
    ("out pindirs, 4", 0x6084),
    ("out pc, 5", 0x60A5),
    ("out isr, 6", 0x60C6),
    ("push", 0x8020),
    ("push noblock", 0x8000),
    ("push iffull block", 0x8060),
    ("pull", 0x80A0),
    ("pull noblock", 0x8080),
    ("pull ifempty noblock", 0x80C0),
    ("mov pins, x", 0xA001),
    ("mov x, y", 0xA022),
    ("mov y, null", 0xA043),
    ("mov pc, x", 0xA081),
    ("mov isr, core_id", 0xA0A4),
    ("mov osr, isr", 0xA0C6),
    ("mov x, osr", 0xA027),
    ("mov x, pins", 0xA020),
    ("mov pins, !x", 0xA009),
    ("mov y, rev isr", 0xA056),
    ("nop", 0xA042),
    ("irq set 5", 0xC005),
    ("irq set 5 rel wait", 0xC065),
    ("irq clr 1", 0xC081),
    ("irq clr 1 rel", 0xC0A1),
    ("set pins, 0x1F", 0xE01F),
    ("set x, 7 [2]", 0xE227),
    ("set y, 0b101", 0xE045),
    ("set pindirs, 0x0F", 0xE08F),
    ("set in_base, 7", 0xE0A7),
    ("set out_base, 3", 0xE0E3),
])
def test_instructions(line, word):
    assert asm(line + "\nend:\nnop")[0] == word


def test_sideset_and_delay():
    assert asm("nop [31]") == [0xBF42]
    assert asm("nop side 1 [15]", sideset=1) == [0xBF42]
    assert asm("nop side 0 [15]", sideset=1) == [0xAF42]
    assert asm("nop side 2", sideset=2) == [0xB042]
    assert asm("nop side 3 [7]", sideset=2) == [0xBF42]


def test_csr():
    csr_writes, _ = assemble("""
    .csr
    let speed = div(1.5)
    CORE1.CLKDIV = speed
    CORE3.CLKDIV = div(4095.9375)
    CORE0.WRAP = wrap(first, second)
    CORE0.INIT_PC = second
    CORE3.PIN_DIR = 0b1111
    PHY_MAP[17] = map(3, 7)
    CORE0.PIN_CTRL = pinctrl(0, 0, 5)
    CORE1.PIN_CTRL = 0
    CORE3.PIN_CTRL = 0
    CORE_CTRL = 1
    [0x24] = 0xF
    .text
    first:
    nop
    second:
    nop
    """)
    assert csr_writes == [(0x36, 0x18), (0x56, 0xFFFF), (0x23, 0x420), (0x2C, 1), (0x5F, 0xF),
                          (0x19, 0x3F), (0x2D, 0x50), (0x3D, 0), (0x5D, 0), (0x01, 1), (0x24, 0xF)]


def test_max_program_size():
    assert len(asm("nop\n" * 32)) == 32
    with pytest.raises(AsmError):
        asm("nop\n" * 33)


# every bad line here is on line 2
@pytest.mark.parametrize("source", [
    ".text\nfoo x, 1",
    ".text\nset x",
    ".text\nset x, abc",
    ".text\nset x, 32",
    ".text\nset in_base, 8",
    ".text\nset isr, 1",
    ".text\nmov null, x",
    ".text\nmov x, pc",
    ".text\nin pindirs, 1",
    ".text\nin pins, 0",
    ".text\nout pins, 9",
    ".text\nout osr, 1",
    ".text\njmp always, nowhere",
    ".text\njmp maybe, a\na:\nnop",
    ".text\nwait 1 pin 8",
    ".text\nwait 1 pin 3 rel",
    ".text\nirq set 8",
    ".text\nirq clr 1 wait",
    ".text\npush ifempty",
    ".text\nnop 3",
    ".text\nnop [32]",
    ".text\nnop side 1",
    ".text\nend:",
    ".csr\nSPEED = 1",
    ".csr\nCORE0.CLKDIV",
    ".csr\nCORE4.X = 1",
    ".csr\nCORE0.PC = 1",
    ".csr\n[0x22] = 1",
    ".csr\nCAPABILITIES = 1",
    ".csr\nPHY_MAP[18] = 0",
    ".csr\nPHY_MAP[0] = map(4, 0)",
    ".csr\nCORE0.WRAP = wrap(0, 32)",
    ".csr\nCORE0.WRAP = 0x10000",
    ".csr\nCORE0.X = 256",
    ".csr\nCORE0.X = unknown",
    ".csr\nCORE0.CLKDIV = 15",
    ".csr\nCORE0.CLKDIV = div(1.03)",
    ".csr\nCORE0.CLKDIV = div(0.5)",
    ".csr\nCORE0.PIN_CTRL = pinctrl(0, 1, 0)\n.text\nnop",
    ".csr\nCORE0.PIN_CTRL = pinctrl(7, 2, 0)\n.text sideset=2\nnop side 0",
])
def test_errors(source):
    with pytest.raises(AsmError, match="^line 2: "):
        assemble(source)


def test_label_used_twice():
    with pytest.raises(AsmError, match="line 4"):
        assemble(".text\na:\nnop\na:\nnop")


def test_sideset_errors():
    with pytest.raises(AsmError, match="missing side"):
        asm("nop", sideset=1)
    with pytest.raises(AsmError, match="delay"):
        asm("nop side 0 [16]", sideset=1)
    with pytest.raises(AsmError, match="side must be"):
        asm("nop side 2", sideset=1)


def test_pin_ctrl_added():
    # core 0 already sets it, core 1 doesn't. has to come before core 1 is started
    csr_writes, _ = assemble("""
    .csr
    CORE0.PIN_CTRL = pinctrl(0, 0, 3)
    CORE_CTRL = 1
    CORE1.SM_CTRL = 2
    .text
    nop
    """)
    assert csr_writes == [(0x2D, 0x30), (0x01, 1), (0x3D, 0), (0x30, 2)]


def test_pin_ctrl_missing():
    # can't guess the side-set pins so these are errors
    with pytest.raises(AsmError, match="CORE1 needs a PIN_CTRL"):
        assemble(".csr\nCORE0.PIN_CTRL = pinctrl(0, 1, 0)\nCORE1.X = 1\n.text sideset=1\nnop side 0")
    with pytest.raises(AsmError, match="no core is set up"):
        assemble(".text\nnop")


def test_bin():
    csr_writes, words = assemble(".csr\nCORE0.CLKDIV = div(3.5)\n.text\nset x, 7\nnop [3]")
    assert make_bin(csr_writes, words) == bytes([
        0x11, 0x00, 0xE0, 0x27,
        0x11, 0x01, 0xA3, 0x42,
        0xC1, 0x2D, 0x00, 0x00,
        0xC1, 0x26, 0x00, 0x38,
    ])


def test_c_array():
    text = make_c_array("uart-tx", [(0x2D, 0), (0x26, 0x01B2)], [0x80A0, 0x0043])
    assert text == """#include <stdint.h>

static const uint16_t uart_tx_words[] = {
    0x80A0,  /* 0 */
    0x0043,  /* 1 */
};

/* CSR writes in order: address, value */
static const uint16_t uart_tx_csrs[][2] = {
    {0x2D, 0x0000},
    {0x26, 0x01B2},
};
"""


def run(monkeypatch, *args):
    monkeypatch.setattr(sys, "argv", ["pem_asm.py", *args])
    return main()


def test_saved_files(tmp_path, monkeypatch):
    path = str(tmp_path / "wave.pem")
    shutil.copy(SQUARE_WAVE, path)

    assert run(monkeypatch, path) == 0
    assert (tmp_path / "wave.bin").read_bytes().hex(" ", 4) == \
        "1100b342 1101a342 c1260038 c12d0107 c1230420 c12c0000 c10e0027"
    assert not (tmp_path / "wave.h").exists()

    assert run(monkeypatch, path, "--c-array") == 0
    header = (tmp_path / "wave.h").read_text()
    assert "wave_words" in header
    assert "wave_csrs" in header


def test_nothing_saved_on_error(tmp_path, monkeypatch):
    path = tmp_path / "bad.pem"
    path.write_text(".text\nset x, 99")
    assert run(monkeypatch, str(path)) == 1
    assert not (tmp_path / "bad.bin").exists()


def test_bad_arguments(tmp_path, monkeypatch):
    assert run(monkeypatch) == 1
    assert run(monkeypatch, "--carray") == 1
    # don't overwrite the input
    path = str(tmp_path / "wave.bin")
    shutil.copy(SQUARE_WAVE, path)
    assert run(monkeypatch, path) == 1
    with open(path) as f, open(SQUARE_WAVE) as original:
        assert f.read() == original.read()
