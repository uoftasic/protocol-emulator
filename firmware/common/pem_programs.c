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
#define WAIT_FLAG(n, d)     OP(1, d, 0xC0 | (n))    /* wait for sync flag n, and clear it */
#define SET_FLAG(n, d)      OP(6, d, (n))

enum { ALWAYS = 0, X_ZERO = 1, X_DEC = 2, Y_ZERO = 3, Y_DEC = 4, X_NE_Y = 5, PIN = 6,
       OSR_LEFT = 7 };                                              /* JMP conditions */
enum { PINS = 0, X = 1, Y = 2, NUL = 3, PINDIRS = 4, IN_BASE = 5 }; /* operands */
#define ISR 5                                                       /* MOV destination */
#define OSR 6                                                       /* MOV destination */
#define TO_PC 4                                                     /* MOV destination */
#define TO_ISR 6                                                    /* OUT destination */
#define FROM_ISR 6                                                  /* MOV source */
#define NOT(src) (1 << 3 | (src))                                   /* MOV source, inverted */
#define PUSH_FULL(d)        OP(4, d, 0x60)                          /* only with 8 bits in the ISR */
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
    SET(X, 7, 4),           /*    1.5 bits to the middle of bit 0 */
    MOV(Y, Y, 5),           /* 2: the delay is before the sample, so that the next start edge is */
    IN(PINS, 1, 0),         /*    not missed when the bytes come back to back from a faster peer */
    JMP(X_DEC, 2, 0),
    WAIT_PIN(1, 0, 0),      /*    stop bit */
};

const pem_program_t pem_prog_uart_rx = {
    .name = "UART RX", .words = uart_rx_words, .len = 6, .shift_ctrl = 0xA,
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

/* ---- I2C master with clock stretching: VIO0 SDA, VIO1 SCL, both open drain through PINDIRS. ----
 * One link byte per SCL pulse: four times two bits, SCL low and SDA low. SCL must be released in
 * the second. One cycle is 40 ns at 400 kHz: SCL is low for 34 cycles, high for about 29. */
static const uint16_t i2c_od_words[] = {
    OUT(PINDIRS, 2, 24),        /* 0: SDA changes, SCL still low */
    OUT(PINDIRS, 2, 0),         /*    release SCL */
    WAIT_PIN(1, 1, 13),         /*    a slave may hold it */
    OUT(PINDIRS, 2, 12),        /*    START or STOP can change SDA here */
    IN(PINS, 1, 0),
    OUT(PINDIRS, 2, 7),         /*    SCL low */
    PUSH(0),
};

const pem_program_t pem_prog_i2c_od = {
    .name = "I2C master with stretching", .words = i2c_od_words, .len = 7, .shift_ctrl = 0x4,
    .clkdiv = 0x0010, .pin_out = 0, .pin_dir = 0,
    .num_pins = 2, .pins = {{10, 0}, {11, 1}},
};

uint32_t pem_i2c_od_unit(uint8_t *out, pem_i2c_start_t start, uint8_t data, bool drive_ack, bool stop)
{
    uint32_t n = 0;
    if (start != PEM_I2C_NO_START) {
        out[n++] = start == PEM_I2C_REPEATED_START ? 0x80 : 0x00;   /* both high */
        out[n++] = 0x57;                                            /* SDA low, then SCL low */
    }
    for (uint32_t bits = (uint32_t)data << 1 | !drive_ack, i = 0; i < 9; i++)
        out[n++] = bits >> (8 - i) & 1u ? 0x82 : 0xD7;
    if (stop) {
        out[n++] = 0xD5;                                            /* SDA low, SCL high */
        out[n++] = 0x00;                                            /* SDA high */
    }
    return n;
}

void pem_i2c_od_result(const uint8_t *in, pem_i2c_start_t start, uint8_t *data, bool *acked)
{
    uint32_t v = 0;
    in += start != PEM_I2C_NO_START ? 2 : 0;
    for (int i = 0; i < 9; i++)
        v = v << 1 | (in[i] & 1u);
    *data = (uint8_t)(v >> 1);
    *acked = !(v & 1u);
}

/* ---- Output pins VIO0 to 7, set by each link byte ---- */
static const uint16_t pins_out_words[] = {OUT(PINS, 8, 0)};

const pem_program_t pem_prog_pins_out = {
    .name = "output pins", .words = pins_out_words, .len = 1, .shift_ctrl = 0x4, .clkdiv = 0x0010,
    .pin_out = 0, .pin_dir = 0x80, .num_pins = 1, .pins = {{17, 7}},
};

/* ---- I2C slave: VIO0 SDA, VIO1 SCL, both open drain through PINDIRS. ----
 * Y is the 7-bit address. X tells what the bits on the bus are:
 *   X = 0        not for this slave: only look for a START
 *   X = Y        address byte
 *   X = 1        data byte
 * While SCL is high the core jumps to the address given by the two pins, over and over, so it
 * leaves the loop when SCL falls and also when SDA moves, which is a START or a STOP. Words 0 to
 * 3 are for SDA high at the start of the pulse, words 28 to 31, with inverted pins, for SDA low.
 * This is why the program has fixed addresses. After each byte for this slave SCL is held low
 * until the link has brought the answer. */
#define SDA_LOW     1       /* PINDIRS bits */
#define HOLD_SCL    2
static const uint16_t i2c_slave_words[] = {
    JMP(ALWAYS, 30, 0),         /* 0: SCL fell */
    JMP(ALWAYS, 30, 0),
    JMP(ALWAYS, 21, 0),         /* 2: SDA fell while SCL is high: START */
    MOV(TO_PC, PINS, 0),        /* 3: SCL and SDA high */
    JMP(OSR_LEFT, 19, 0),       /* 4: SCL is low, and this was a bit for us: next bit of the byte */
    JMP(X_NE_Y, 10, 0),
    MOV(OSR, FROM_ISR, 0),      /*    address byte: compare 7 bits */
    OUT(X, 7, 0),
    OUT(TO_ISR, 1, 0),          /*    keep the read/write bit */
    JMP(X_NE_Y, 25, 0),
    SET(PINDIRS, HOLD_SCL, 0),  /* 10: end of a byte for us */
    PUSH_FULL(0),               /*    a data byte is two link bytes, an address one */
    PUSH(0),
    SET(X, 1, 0),
    OUT(PINDIRS, 4, 6),         /*    ACK level with SCL still low, 280 ns */
    OUT(PINDIRS, 4, 0),         /*    release SCL */
    WAIT_PIN(1, 1, 0),
    JMP(PIN, 24, 0),            /*    not acknowledged, by either side */
    WAIT_PIN(0, 1, 0),
    OUT(PINDIRS, 1, 0),         /* 19: next data bit; 0 bits release SDA for a byte we receive */
    JMP(ALWAYS, 26, 0),
    MOV(X, Y, 0),               /* 21: START: 8 address bits follow */
    MOV(OSR, NUL, 0),
    JMP(ALWAYS, 3, 0),
    OUT(NUL, 8, 0),             /* 24: drop the byte that was ready to follow */
    SET(X, 0, 0),               /* 25: */
    WAIT_PIN(1, 1, 0),          /* 26: one bit */
    IN(PINS, 1, 0),
    JMP(PIN, 3, 0),             /* 28: also SDA rose while SCL is high: STOP */
    MOV(TO_PC, NOT(PINS), 0),   /* 29: SCL high, SDA low */
    JMP(X_ZERO, 26, 0),         /* 30: SCL fell */
    JMP(X_ZERO, 26, 0),         /*    then to 4 */
};

const pem_program_t pem_prog_i2c_slave = {
    .name = "I2C slave", .words = i2c_slave_words, .len = 32, .wrap_to = 4, .shift_ctrl = 0x4,
    .clkdiv = 0x0010, .pin_out = 0, .pin_dir = 0,
    .num_pins = 2, .pins = {{10, 0}, {11, 1}},
};

void pem_i2c_slave_load(uint8_t core, uint8_t address, pem_write_fn write_imem, pem_write_fn write_csr)
{
    pem_program_load(&pem_prog_i2c_slave, core, 0, write_imem, write_csr);
    write_csr((uint8_t)(PEM_CSR_CORE_SM_CTRL(core) + PEM_CORE_Y), address);
}

void pem_i2c_slave_record(pem_i2c_slave_t *s, const uint8_t *data, uint8_t len, uint8_t out[2])
{
    bool ack = true;
    if (len == 1) {                     /* address byte: the read/write bit */
        if (s->reading && s->unread)
            s->unread(s->ctx);
        s->reading = data[0] & 1u;
        ack = s->start(s->ctx, s->reading);
        s->reading &= ack;
    } else if (!s->reading) {
        ack = s->write(s->ctx, data[0]);
    } else {
        ack = false;                    /* the master acknowledges what it read */
    }
    out[0] = ack ? 0x31 : 0x20;
    out[1] = s->reading ? (uint8_t)~s->read(s->ctx) : 0;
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

const pem_program_t pem_prog_rgmii_mdio = {
    .name = "MDIO (RGMII)", .words = mdio_words, .len = 2, .shift_ctrl = 0xC,
    .clkdiv = 0x0080, .pin_ctrl = 0x0101, .pin_out = 0, .pin_dir = 0x2,
    .num_pins = 2, .pins = {{10, 0}, {13, 1}},
};

/* ---- RGMII at 10 Mbit/s ----
 * A nibble lasts one period of a 2.5 MHz clock: 20 clocks, 10 cycles. TX_CTL and RX_CTL are
 * enable and data valid on both edges, as long as there is no error to signal.
 *
 * TXC runs all the time. The flag comes one cycle after the falling edge; TX changes its pins
 * about two cycles later, in the middle of the low half, so they are stable at both edges. */
static const uint16_t rgmii_txc_words[] = {
    SET(PINS, 0, 0),
    SET_FLAG(0, 3),
    SET(PINS, 1, 4),
};

const pem_program_t pem_prog_rgmii_txc = {
    .name = "RGMII TXC", .words = rgmii_txc_words, .len = 3, .clkdiv = 0x0010, .pin_out = 0, .pin_dir = 1,
    .num_pins = 1, .pins = {{12, 0}},
};

/* TX: VIO0-3 TXD, VIO4 TX_CTL. Frames start with their byte count minus 1, as for RMII. Every
 * path between two OUT instructions to the pins takes 10 cycles. */
static const uint16_t rgmii_tx_words[] = {
    OUT(X, 8, 0),               /* 0: wait for a frame */
    SET(Y, 4, 0),
    WAIT_FLAG(0, 0),            /*    an old flag */
    WAIT_FLAG(0, 0),            /*    this period of TXC */
    SET(PINS, 0x15, 27),        /* 4: preamble: 5 * 29 + 5 cycles = 15 nibbles 5 */
    JMP(Y_DEC, 4, 0),
    OUT(Y, 8, 4),
    SET(PINS, 0x1D, 9),         /*    D ends the start frame delimiter */
    OUT(PINS, 4, 8),            /* 8: low nibble of a byte */
    JMP(X_DEC, 15, 0),
    OUT(PINS, 4, 8),            /*    X was 0 and is 255 now: high nibble */
    JMP(Y_DEC, 8, 0),
    SET(PINS, 0, 0),            /*    that was the last byte: TX_CTL low */
    JMP(X_DEC, 13, 0),          /* 13: 256 cycles, longer than the 9.6 us gap */
    JMP(ALWAYS, 0, 0),
    OUT(PINS, 4, 9),            /* 15: high nibble, then to 8 */
};

const pem_program_t pem_prog_rgmii_tx = {
    .name = "RGMII TX", .words = rgmii_tx_words, .len = 16, .wrap_to = 8, .shift_ctrl = 0x5,
    .clkdiv = 0x0010, .pin_out = 0, .pin_dir = 0x1F,
    .num_pins = 5, .pins = {{6, 0}, {7, 1}, {8, 2}, {9, 3}, {11, 4}},
};

/* RX: VIO0-3 RXD, VIO4 RX_CTL, VIO5 RXC. Nibbles are taken in the high half of RXC. RXD3 is first
 * high in the last nibble of the start frame delimiter, with or without a preamble. Without a
 * frame RXD carries the link state, so RX_CTL is waited for first. */
static const uint16_t rgmii_rx_words[] = {
    WAIT_PIN(1, 4, 1),          /* 0: */
    WAIT_PIN(1, 3, 1),          /*    start frame delimiter, RXC high */
    WAIT_PIN(0, 5, 0),          /* 2: */
    WAIT_PIN(1, 5, 0),
    IN(PINS, 4, 0),
    JMP(PIN, 2, 0),
    MOV(ISR, NUL, 0),           /*    end of frame: drop the nibble that was not one */
    JMP(ALWAYS, 0, 0),
};

const pem_program_t pem_prog_rgmii_rx = {
    .name = "RGMII RX", .words = rgmii_rx_words, .len = 8, .shift_ctrl = 0xA,
    .clkdiv = 0x0010, .pin_ctrl = 0x0040,
    .num_pins = 6, .pins = {{0, 0}, {1, 1}, {2, 2}, {3, 3}, {4, 4}, {5, 5}},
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
