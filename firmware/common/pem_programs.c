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
#define MOV(dst, src, d)    OP(5, d, (dst) << 5 | (src))
#define SET(dst, v, d)      OP(7, d, (dst) << 5 | (v))

enum { ALWAYS = 0, X_ZERO = 1, X_DEC = 2, Y_ZERO = 3, Y_DEC = 4, PIN = 6 };             /* JMP conditions */
enum { PINS = 0, X = 1, Y = 2, NUL = 3, PINDIRS = 4, IN_BASE = 5 }; /* operands */
#define ISR 5                                                       /* MOV destination */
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

/* ---- SPI master, modes 0 to 3, MSB first: VIO0 MOSI, VIO1 SCLK (side-set), VIO2 CS_N, VIO3 MISO ----
 * One cycle is 2 divided clocks. SCLK has a period of 6 cycles, 12 clocks. MISO is sampled 2
 * clocks before the instruction, in the input flip-flops: 4 clocks into the active half (CPHA 0)
 * or at the edge back to idle (CPHA 1). */
#define NOP(d)              MOV(Y, Y, d)
#define SPI_MASTER(cpol, bit0, bit1) { \
    SET(IN_BASE, 3, SIDE1(cpol, 0)), \
    OUT(Y, 8, SIDE1(cpol, 0)),          /* 1: wait for a frame: its length minus 1 */ \
    SET(PINS, 0, SIDE1(cpol, 2)),       /*    CS_N low */ \
    SET(X, 7, SIDE1(cpol, 0)),          /* 3: next byte */ \
    bit0, bit1,                         /* 4: MOSI and the two edges */ \
    IN(PINS, 1, SIDE1(cpol, 0)), \
    JMP(X_DEC, 4, SIDE1(cpol, 0)), \
    JMP(Y_DEC, 3, SIDE1(cpol, 0)), \
    SET(PINS, 4, SIDE1(cpol, 7)) }      /*    CS_N high for at least 9 cycles */
#define SPI_MASTER_CPHA0(cpol) SPI_MASTER(cpol, OUT(PINS, 1, SIDE1(cpol, 0)), NOP(SIDE1(!(cpol), 2)))
#define SPI_MASTER_CPHA1(cpol) SPI_MASTER(cpol, OUT(PINS, 1, SIDE1(!(cpol), 2)), NOP(SIDE1(cpol, 0)))

static const uint16_t spi_master_words[4][10] = {
    SPI_MASTER_CPHA0(0), SPI_MASTER_CPHA1(0), SPI_MASTER_CPHA0(1), SPI_MASTER_CPHA1(1),
};

#define SPI_MASTER_PROG(mode) { \
    .name = "SPI master, mode " #mode, .words = spi_master_words[mode], .len = 10, .wrap_to = 1, \
    .shift_ctrl = 0xC, .clkdiv = 0x0010, .pin_ctrl = 0x0101, .pin_out = 0x4 | ((mode) & 2), .pin_dir = 0x7, \
    .num_pins = 4, .pins = {{7, 0}, {6, 1}, {8, 2}, {12, 3}} }

const pem_program_t pem_prog_spi_master[4] = {SPI_MASTER_PROG(0), SPI_MASTER_PROG(1), SPI_MASTER_PROG(2),
                                              SPI_MASTER_PROG(3)};

/* ---- SPI slave, 8-bit bytes, MSB first: VIO0 MISO, VIO1 MOSI, VIO2 SCLK, VIO3 CS_N ----
 * Inputs pass two flip-flops, so MISO changes 4 to 5 clocks after the SCLK edge. The first bit
 * is on MISO before CS_N falls. The loop takes 8 clocks per bit, 10 with the CS_N check. */
#define SPI_SLAVE_PINS .num_pins = 3, .pins = {{9, 0}, {4, 1}, {3, 2}}
#define SPI_SLAVE_CPHA0(cpol) { SET(IN_BASE, 1, 0), \
    OUT(PINS, 1, 0), WAIT_PIN(!(cpol), 2, 0), IN(PINS, 1, 0), WAIT_PIN(cpol, 2, 0) }
#define SPI_SLAVE_CPHA1(cpol) { SET(IN_BASE, 1, 0), \
    WAIT_PIN(!(cpol), 2, 0), OUT(PINS, 1, 0), WAIT_PIN(cpol, 2, 0), IN(PINS, 1, 0) }

static const uint16_t spi_slave_words[4][5] = {
    SPI_SLAVE_CPHA0(0), SPI_SLAVE_CPHA1(0), SPI_SLAVE_CPHA0(1), SPI_SLAVE_CPHA1(1),
};

#define SPI_SLAVE(mode) { \
    .name = "SPI slave, mode " #mode, .words = spi_slave_words[mode], .len = 5, .wrap_to = 1, \
    .shift_ctrl = 0xC, .clkdiv = 0x0010, .pin_out = 0, .pin_dir = 0x1, SPI_SLAVE_PINS }

const pem_program_t pem_prog_spi_slave[4] = {SPI_SLAVE(0), SPI_SLAVE(1), SPI_SLAVE(2), SPI_SLAVE(3)};

/* Mode 0. A clock pulse with CS_N high is for another device and is skipped. */
static const uint16_t spi_slave_cs_words[] = {
    SET(IN_BASE, 1, 0),
    JMP(ALWAYS, 4, 0),
    WAIT_PIN(0, 2, 0),          /* 2: skip this pulse, keep the bit on MISO */
    JMP(ALWAYS, 5, 0),
    OUT(PINS, 1, 0),            /* 4: */
    WAIT_PIN(1, 2, 0),          /* 5: */
    JMP(PIN, 2, 0),
    IN(PINS, 1, 0),
    WAIT_PIN(0, 2, 0),
};

const pem_program_t pem_prog_spi_slave_cs = {
    .name = "SPI slave, mode 0, CS_N", .words = spi_slave_cs_words, .len = 9, .wrap_to = 4,
    .shift_ctrl = 0xC, .clkdiv = 0x0010, .pin_ctrl = 0x0030, .pin_out = 0, .pin_dir = 0x1,
    .num_pins = 4, .pins = {{9, 0}, {4, 1}, {3, 2}, {5, 3}},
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

/* Fast mode. One cycle is 6 clocks (120 ns): SCL is high for 0.96 us and low for 1.56 us. */
const pem_program_t pem_prog_i2c_400k = {
    .name = "I2C master, 400 kHz", .words = i2c_words, .len = 19, .shift_ctrl = 0xC,
    .clkdiv = 0x0030, .pin_out = 0x2, .pin_dir = 0x2,
    .num_pins = 2, .pins = {{10, 0}, {11, 1}},
};

void pem_i2c_unit(uint8_t out[2], bool start, uint8_t data, bool drive_ack, bool stop)
{
    uint16_t v = (uint16_t)((start ? 0x8000u : 0u) | (uint32_t)(uint8_t)~data << 7 |
                            (drive_ack ? 0x40u : 0u) | (stop ? 0x20u : 0u));
    out[0] = (uint8_t)(v >> 8);
    out[1] = (uint8_t)v;
}

/* ---- RMII at 10 Mbit/s ----
 * A di-bit lasts 10 clocks, which is 5 cycles of 2 clocks, and the clock is REF_CLK itself.
 * Every path between two OUT or two IN instructions takes exactly 5 cycles.
 *
 * TX: VIO0 TXD0, VIO1 TXD1, VIO2 TX_EN. The first two bytes of a frame are its byte count
 * minus 1: X is the low byte, Y the high byte. */
static const uint16_t rmii_tx_words[] = {
    OUT(X, 8, 0),               /* 0: wait for a frame */
    SET(Y, 6, 0),
    SET(PINS, 5, 20),           /* 2: TX_EN, preamble 01: 7 * 22 + 1 cycles = 31 di-bits */
    JMP(Y_DEC, 2, 0),
    OUT(Y, 8, 0),
    SET(PINS, 7, 4),            /*    11 ends the start frame delimiter */
    OUT(PINS, 2, 3),            /* 6: first di-bit of a byte */
    JMP(X_DEC, 15, 0),
    OUT(PINS, 2, 3),            /*    X was 0 and is 255 now: second di-bit */
    JMP(Y_DEC, 16, 0),
    OUT(PINS, 2, 4),            /*    last byte */
    OUT(PINS, 2, 4),
    SET(PINS, 0, 0),            /*    TX_EN low */
    JMP(X_DEC, 13, 0),          /* 13: 256 cycles, longer than the 9.6 us gap */
    JMP(ALWAYS, 0, 0),
    OUT(PINS, 2, 4),            /* 15: second */
    OUT(PINS, 2, 4),            /* 16: third */
    OUT(PINS, 2, 4),            /*    fourth, then to 6 */
};

const pem_program_t pem_prog_rmii_tx = {
    .name = "RMII TX", .words = rmii_tx_words, .len = 18, .wrap_to = 6, .shift_ctrl = 0x5,
    .clkdiv = 0x0010, .pin_out = 0, .pin_dir = 0x7,
    .num_pins = 3, .pins = {{6, 0}, {7, 1}, {8, 2}},
};

/* RX: VIO0 RXD0, VIO1 RXD1, VIO2 CRS_DV. RXD1 is first high in the last di-bit of the start
 * frame delimiter, with or without a preamble. Samples are 4 clocks into a di-bit. CRS_DV may
 * toggle at the end of a frame, but is low in the second di-bit of a nibble only after it. */
static const uint16_t rmii_rx_words[] = {
    WAIT_PIN(1, 1, 6),          /* 0: 14 clocks to the first sample */
    IN(PINS, 2, 4),             /* 1: */
    IN(PINS, 2, 0),
    JMP(PIN, 6, 3),
    MOV(ISR, NUL, 0),           /*    end of frame: drop the half byte */
    JMP(ALWAYS, 0, 0),
    IN(PINS, 2, 4),             /* 6: */
    IN(PINS, 2, 4),             /*    then to 1 */
};

const pem_program_t pem_prog_rmii_rx = {
    .name = "RMII RX", .words = rmii_rx_words, .len = 8, .wrap_to = 1, .shift_ctrl = 0xA,
    .clkdiv = 0x0010, .pin_ctrl = 0x0020,
    .num_pins = 3, .pins = {{0, 0}, {1, 1}, {2, 2}},
};

/* MDIO: VIO0 MDIO, open drain like SDA above, with inverted link data; VIO1 MDC (side-set).
 * MDIO changes on the falling edge of MDC and is sampled just before the rising one. 312 kHz,
 * because at 2.5 MHz the replies would take link time that RMII RX needs. */
static const uint16_t mdio_words[] = {
    OUT(PINDIRS, 1, SIDE1(0, 4)),
    IN(PINS, 1, SIDE1(1, 4)),
};

const pem_program_t pem_prog_mdio = {
    .name = "MDIO", .words = mdio_words, .len = 2, .shift_ctrl = 0xC,
    .clkdiv = 0x0080, .pin_ctrl = 0x0101, .pin_out = 0, .pin_dir = 0x2,
    .num_pins = 2, .pins = {{10, 0}, {9, 1}},
};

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
