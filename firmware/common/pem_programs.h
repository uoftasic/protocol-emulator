/*
 * Protocol programs for the PEm cores, and the loader that places them. Plain C99.
 *
 * All cores share one 32-word instruction memory. A program is written for address 0 and
 * relocated when it is loaded, so several programs can be resident at once.
 * Instruction set: src/.../L4-PEm-core/pem_core.sv.
 */
#ifndef PEM_PROGRAMS_H
#define PEM_PROGRAMS_H

#include <stdbool.h>
#include <stdint.h>

#define PEM_IMEM_WORDS 32u
#define PEM_PROG_MAX_PINS 6u

typedef struct {
    const char *name;
    const uint16_t *words;
    uint8_t  len;
    uint8_t  wrap_to;       /* after the last word, continue here */
    uint8_t  shift_ctrl;    /* [3] autopush [2] autopull [1] IN right [0] OUT right */
    uint16_t clkdiv;        /* UQ12.4 */
    uint16_t pin_ctrl;      /* [9:8] side-set count, [6:4] JMP pin, [2:0] side-set base */
    uint8_t  pin_out, pin_dir;  /* levels before the program starts */
    uint8_t  num_pins;
    struct {
        uint8_t phy, vio;
    } pins[PEM_PROG_MAX_PINS];
} pem_program_t;

/* Writes one IMEM word or one CSR through the UART programmer. */
typedef void (*pem_write_fn)(uint8_t addr, uint16_t value);

/* Load a program at the given IMEM address and configure a core for it. All cores must be
 * halted. The core does not start: write PEM_CONT_RUN to its SM_CTRL for that.
 * Returns the address after the program, or 0 if it does not fit. */
uint8_t pem_program_load(const pem_program_t *p, uint8_t core, uint8_t at,
                         pem_write_fn write_imem, pem_write_fn write_csr);

/* UART 115200 8N1. Link bytes are the UART bytes. Another rate, up to 3.125 Mbaud, needs only
 * another .clkdiv. */
#define PEM_UART_CLKDIV(baud) ((uint16_t)((50000000u + (baud) / 2u) / (baud)))
extern const pem_program_t pem_prog_uart_tx;    /* PHY 13 */
extern const pem_program_t pem_prog_uart_rx;    /* PHY 14 */

/* SPI master, mode 0, MSB first, 3.1 MHz, 16 bits per frame, full duplex: two bytes out, two
 * bytes back. PHY 6 SCLK, 7 MOSI, 8 CONVST/CS_N, 12 MISO. The select pin is high for 2.6 us
 * before each frame, which is the conversion time of an LTC2308. */
extern const pem_program_t pem_prog_spi_adc;

/* SPI master, modes 0 to 3 (the index), MSB first, full duplex, 4.17 MHz divided by .clkdiv.
 * PHY 6 SCLK, 7 MOSI, 8 CS_N, 12 MISO. Link bytes of a frame: its length minus 1 (1 to 256
 * bytes), then the data. As many bytes come back. CS_N is low for the whole frame. */
extern const pem_program_t pem_prog_spi_master[4];

/* SPI slave, modes 0 to 3 (the index), MSB first, full duplex. PHY 3 SCLK, 4 MOSI, 9 MISO, 5 CS_N.
 * The link must supply the reply bytes in advance: an empty FIFO loses bit alignment.
 * pem_prog_spi_slave does not look at CS_N. pem_prog_spi_slave_cs (mode 0) ignores clocks with
 * CS_N high. Neither restarts a byte when CS_N rises in the middle of it, and MISO is always
 * driven. */
extern const pem_program_t pem_prog_spi_slave[4];
extern const pem_program_t pem_prog_spi_slave_cs;

/* I2C master, 95 kHz. PHY 10 SDA (open drain), 11 SCL (push-pull: no clock stretching).
 * The unit is one byte plus its acknowledge, with an optional START before and STOP after.
 * Each unit takes two link bytes and returns two: the byte on the bus, and the ACK bit. */
extern const pem_program_t pem_prog_i2c;
extern const pem_program_t pem_prog_i2c_400k;   /* 397 kHz, otherwise the same */
void pem_i2c_unit(uint8_t out[2], bool start, uint8_t data, bool drive_ack, bool stop);

/* I2C master, SDA and SCL open drain: slaves may stretch the clock. PHY 10 SDA, 11 SCL. 400 kHz
 * divided by .clkdiv (0x0040 for 100 kHz). One link byte per SCL pulse each way, so the MCU makes
 * the START, the bits and the STOP. The program has no part in that and takes only 7 words. */
extern const pem_program_t pem_prog_i2c_od;
#define PEM_I2C_OD_MAX 13u              /* link bytes of one unit */
typedef enum { PEM_I2C_NO_START, PEM_I2C_START, PEM_I2C_REPEATED_START } pem_i2c_start_t;
/* Link bytes for one byte plus acknowledge. PEM_I2C_START is for an idle bus. Returns their
 * number; as many come back. */
uint32_t pem_i2c_od_unit(uint8_t *out, pem_i2c_start_t start, uint8_t data, bool drive_ack, bool stop);
/* The byte on the bus and the ACK, from the bytes that came back. */
void pem_i2c_od_result(const uint8_t *in, pem_i2c_start_t start, uint8_t *data, bool *acked);

/* A core as output port: each link byte sets VIO0 to 7. Only VIO7 is mapped here, to PHY 17. */
extern const pem_program_t pem_prog_pins_out;

/* I2C slave at up to 400 kHz with clock stretching. PHY 10 SDA, PHY 11 SCL. It needs all 32
 * words, so no other program can run. Only transfers to its address are touched. For each byte
 * of these the chip sends one link record and holds SCL low until two bytes come back:
 *   address byte   1 byte:  the read/write bit
 *   data byte      2 bytes: the byte on the bus, 0
 * The record length tells them apart, so LINK_TX_CFG must have tx_batch >= 2 and tx_age >= 1
 * (the reset values do). A STOP is not reported. */
extern const pem_program_t pem_prog_i2c_slave;
/* address: 7 bits, 0x08 to 0x77 */
void pem_i2c_slave_load(uint8_t core, uint8_t address, pem_write_fn write_imem, pem_write_fn write_csr);

/* The device behind the slave. start() and write() return false for no ACK. A byte is fetched
 * while the byte before is still being acknowledged, so read() is called once more than the
 * master reads. unread() (may be NULL) takes that call back, at the next START. */
typedef struct {
    void *ctx;
    bool (*start)(void *ctx, bool read);
    bool (*write)(void *ctx, uint8_t byte);
    uint8_t (*read)(void *ctx);
    void (*unread)(void *ctx);
    bool reading;               /* set to false at the start */
} pem_i2c_slave_t;

/* Handle one link record of the slave. Send the two bytes in out to the same SM. */
void pem_i2c_slave_record(pem_i2c_slave_t *s, const uint8_t *data, uint8_t len, uint8_t out[2]);

/* RMII Ethernet at 10 Mbit/s, full duplex, and the management bus of the PHY: 28 words. The
 * chip clock must be the 50 MHz REF_CLK of the PHY. Link bytes are made and read by pem_eth.c. */
extern const pem_program_t pem_prog_rmii_tx;    /* PHY 6 TXD0, 7 TXD1, 8 TX_EN */
extern const pem_program_t pem_prog_rmii_rx;    /* PHY 0 RXD0, 1 RXD1, 2 CRS_DV */
extern const pem_program_t pem_prog_mdio;       /* PHY 9 MDC, 10 MDIO (needs a pull-up) */

/* The same over RGMII in its 10 Mbit/s mode: 4 bits per 2.5 MHz clock. 29 words, all four cores.
 * The chip makes TXC and takes RXC from the PHY, so the two need no common clock. Load and start
 * pem_prog_rgmii_txc before TX: it sets sync flag 0, which starts the frames in step with TXC.
 * Link bytes are the same as for RMII. */
extern const pem_program_t pem_prog_rgmii_tx;   /* PHY 6-9 TXD0-3, 11 TX_CTL */
extern const pem_program_t pem_prog_rgmii_rx;   /* PHY 0-3 RXD0-3, 4 RX_CTL, 5 RXC */
extern const pem_program_t pem_prog_rgmii_txc;  /* PHY 12 TXC */
extern const pem_program_t pem_prog_rgmii_mdio; /* PHY 13 MDC, 10 MDIO (needs a pull-up) */

#endif
