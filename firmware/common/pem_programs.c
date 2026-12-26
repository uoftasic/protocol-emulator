#include "pem_programs.h"

#include "pem_link_proto.h"

/* ---- Instruction encodings (pem_core.sv). d is the delay, or side-set and delay. ----
 * An instruction takes 2 * (1 + delay) divided clocks, called "cycles" of 2 below. */
#define OP(op, d, low)      ((uint16_t)((op) << 13 | (d) << 8 | (low)))
#define JMP(cond, to, d)    OP(0, d, (cond) << 5 | (to))
#define WAIT_PIN(level, n, d) OP(1, d, (level) << 7 | 1 << 5 | (n))
#define IN(src, n, d)       OP(2, d, (src) << 5 | ((n) & 7))
#define OUT(dst, n, d)      OP(3, d, (dst) << 5 | ((n) & 7))
#define PUSH(d)             OP(4, d, 0x20)
#define PULL(d)             OP(4, d, 0xA0)
#define SET(dst, v, d)      OP(7, d, (dst) << 5 | (v))

enum { ALWAYS = 0, X_ZERO = 1, X_DEC = 2, Y_ZERO = 3 };             /* JMP conditions */
enum { PINS = 0, X = 1, Y = 2, NUL = 3, PINDIRS = 4, IN_BASE = 5 }; /* operands */
#define SIDE1(level, delay) ((level) << 4 | (delay))                /* one side-set pin */

/* ---- UART: 8 cycles of 16 divided clocks per bit, so 434 / 16 = 27.125 clocks ---- */
#define UART_CLKDIV 0x01B2u

static const uint16_t uart_tx_words[] = {
    PULL(0),                /* 0: wait for a byte, line idle high */
    SET(X, 7, 0),
    SET(PINS, 0, 7),        /*    start bit */
    OUT(PINS, 1, 6),        /* 3: data bit, LSB first */
    JMP(X_DEC, 3, 0),
    SET(PINS, 1, 6),        /*    stop bit; with the first two words at least 9 cycles */
};

const pem_program_t pem_prog_uart_tx = {
    .name = "UART TX", .words = uart_tx_words, .len = 6, .shift_ctrl = 0x1,
    .clkdiv = UART_CLKDIV, .pin_out = 1, .pin_dir = 1,
    .num_pins = 1, .pins = {{13, 0}},
};

static const uint16_t uart_rx_words[] = {
    WAIT_PIN(0, 0, 0),      /* 0: start edge */
    SET(X, 7, 10),          /*    1.5 bits to the middle of bit 0 */
    IN(PINS, 1, 6),         /* 2: */
    JMP(X_DEC, 2, 0),
    WAIT_PIN(1, 0, 0),      /*    stop bit */
    PUSH(0),
};

const pem_program_t pem_prog_uart_rx = {
    .name = "UART RX", .words = uart_rx_words, .len = 6, .shift_ctrl = 0x2,
    .clkdiv = UART_CLKDIV,
    .num_pins = 1, .pins = {{14, 0}},
};

/* ---- SPI master for the ADC: VIO0 MOSI, VIO1 SCLK (side-set), VIO2 CONVST/CS_N, VIO3 MISO
 * One cycle is 4 clocks (80 ns). SCLK is low for 2 and high for 2. MOSI changes one cycle
 * after the falling edge, so a device may sample on either edge (the AD7928 uses the falling
 * one). ---- */
static const uint16_t spi_adc_words[] = {
    SET(IN_BASE, 3, SIDE1(0, 0)),
    PULL(SIDE1(0, 0)),              /* 1: wait for the first byte of a frame */
    SET(PINS, 4, SIDE1(0, 15)),     /*    select high: convert, 32 cycles */
    SET(X, 15, SIDE1(0, 15)),
    SET(PINS, 0, SIDE1(0, 3)),      /*    select low: the first bit appears on MISO */
    OUT(PINS, 1, SIDE1(0, 0)),      /* 5: next MOSI bit */
    IN(PINS, 1, SIDE1(1, 1)),       /*    SCLK high, sample MISO */
    JMP(X_DEC, 5, SIDE1(0, 0)),     /*    SCLK low */
};

const pem_program_t pem_prog_spi_adc = {
    .name = "SPI master (ADC)", .words = spi_adc_words, .len = 8, .wrap_to = 1,
    .shift_ctrl = 0xC, .clkdiv = 0x0020, .pin_ctrl = 0x0101, .pin_out = 0, .pin_dir = 0x7,
    .num_pins = 4, .pins = {{7, 0}, {6, 1}, {8, 2}, {12, 3}},
};

/* ---- I2C master: VIO0 SDA, VIO1 SCL. One cycle is 25 clocks (500 ns). ----
 * The SDA latch stays 0 and its direction bit pulls the line low, so the link carries
 * inverted data. Bits of a unit, MSB first: start, 8 inverted data bits, drive-ACK, stop, 5
 * unused. SCL is held low between units. */
static const uint16_t i2c_words[] = {
    OUT(X, 1, 0),               /* 0: START wanted? */
    JMP(X_ZERO, 6, 0),
    SET(PINDIRS, 2, 3),         /*    release SDA */
    SET(PINS, 2, 9),            /*    SCL high: set-up time of a repeated START */
    SET(PINDIRS, 3, 9),         /*    SDA low: START */
    SET(PINS, 0, 3),            /*    SCL low */
    SET(X, 8, 0),               /* 6: 8 data bits and the ACK */
    OUT(PINDIRS, 1, 7),         /* 7: */
    SET(PINS, 2, 6),            /*    SCL high for 8 cycles, 4 us */
    IN(PINS, 1, 0),
    SET(PINS, 0, 3),            /*    SCL low for 13 cycles, 6.5 us */
    JMP(X_DEC, 7, 0),
    PUSH(0),                    /*    the ACK bit; the data byte was pushed automatically */
    OUT(Y, 1, 0),               /*    STOP wanted? */
    JMP(Y_ZERO, 18, 0),
    SET(PINDIRS, 3, 7),         /*    SDA low */
    SET(PINS, 2, 9),            /*    SCL high */
    SET(PINDIRS, 2, 15),        /*    SDA high: STOP, then bus free time */
    OUT(NUL, 5, 0),             /* 18: */
};

const pem_program_t pem_prog_i2c = {
    .name = "I2C master", .words = i2c_words, .len = 19, .shift_ctrl = 0xC,
    .clkdiv = 0x00C8, .pin_out = 0x2, .pin_dir = 0x2,
    .num_pins = 2, .pins = {{10, 0}, {11, 1}},
};

void pem_i2c_unit(uint8_t out[2], bool start, uint8_t data, bool drive_ack, bool stop)
{
    uint16_t v = (uint16_t)((start ? 0x8000u : 0u) | (uint32_t)(uint8_t)~data << 7 |
                            (drive_ack ? 0x40u : 0u) | (stop ? 0x20u : 0u));
    out[0] = (uint8_t)(v >> 8);
    out[1] = (uint8_t)v;
}

/* ---- Loader ---- */

uint8_t pem_program_load(const pem_program_t *p, uint8_t core, uint8_t at,
                         pem_write_fn write_imem, pem_write_fn write_csr)
{
    if (at + p->len > PEM_IMEM_WORDS)
        return 0;
    for (uint8_t i = 0; i < p->len; i++) {
        uint16_t w = p->words[i];
        if (w >> 13 == 0)       /* JMP: relocate the target */
            w = (uint16_t)(w + at);
        write_imem((uint8_t)(at + i), w);
    }

    uint8_t bank = (uint8_t)PEM_CSR_CORE_SM_CTRL(core);
    write_csr((uint8_t)(bank + PEM_CORE_WRAP),
              (uint16_t)(0x400u | (at + p->len - 1u) << 5 | (at + p->wrap_to)));
    write_csr((uint8_t)(bank + PEM_CORE_SHIFT_CTRL), p->shift_ctrl);
    write_csr((uint8_t)(bank + PEM_CORE_SHIFT_THRESH), 0);  /* 8 bits */
    write_csr((uint8_t)(bank + PEM_CORE_CLKDIV), p->clkdiv);
    write_csr((uint8_t)(bank + PEM_CORE_PIN_CTRL), p->pin_ctrl);
    write_csr((uint8_t)(bank + PEM_CORE_INIT_PC), at);
    write_csr(bank, PEM_CORE_RESET);                        /* PC = INIT_PC */
    write_csr((uint8_t)(bank + PEM_CORE_PIN_OUT), p->pin_out);
    write_csr((uint8_t)(bank + PEM_CORE_PIN_DIR), p->pin_dir);
    /* The pins are connected last, when the core already drives their idle levels */
    for (uint8_t i = 0; i < p->num_pins; i++)
        write_csr((uint8_t)(PEM_CSR_PHY_MAP(p->pins[i].phy)), PEM_PHY_MAP_VALUE(core, p->pins[i].vio));
    return (uint8_t)(at + p->len);
}
