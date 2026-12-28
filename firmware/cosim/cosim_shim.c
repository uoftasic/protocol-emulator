/* Flat C interface to pem_link_proto for ctypes: one link, one MISO ring, a test pattern. */
#include <string.h>

#include "pem_link_proto.h"
#include "pem_programs.h"
#include "pem_eth.h"

#define RING 256u

static pem_link_t link_;
static volatile uint8_t ring[RING];
static uint32_t dma, rx_len[PEM_NUM_SM], rx_err[PEM_NUM_SM];
static uint8_t rx_data[PEM_NUM_SM][4096];

/* Programmer writes: [24] CSR (else IMEM), [23:16] address, [15:0] value */
static uint32_t writes[128];
static uint32_t num_writes;

static uint8_t pattern(uint32_t sm, uint32_t pos)
{
    return (uint8_t)(((pos + 1u) * 0x9E3779B1u + sm * 0x5851F42Du) >> 24);
}

static uint32_t dma_index(void *ctx)
{
    (void)ctx;
    return dma % RING;
}

/* 256 registers: the first byte written is the pointer. Writing 0xEE to register 0xFF is refused. */
static struct { uint8_t regs[256], ptr; bool first; uint32_t starts, writes, reads; } dev;
static bool dev_start(void *ctx, bool read) { (void)ctx; dev.starts++; dev.first = !read; return true; }
static bool dev_write(void *ctx, uint8_t b)
{
    (void)ctx;
    if (!dev.first && dev.ptr == 0xFF && b == 0xEE)
        return false;
    dev.writes++;
    if (dev.first)
        dev.ptr = b;
    else
        dev.regs[dev.ptr++] = b;
    dev.first = false;
    return true;
}
static uint8_t dev_read(void *ctx) { (void)ctx; dev.reads++; return dev.regs[dev.ptr++]; }
static void dev_unread(void *ctx) { (void)ctx; dev.reads--; dev.ptr--; }
static pem_i2c_slave_t i2cs = {.start = dev_start, .write = dev_write, .read = dev_read, .unread = dev_unread};
static int i2cs_sm = -1;
static uint8_t i2cs_out[2];
static uint32_t i2cs_ready, i2cs_bad;

static void on_data(void *ctx, uint8_t sm, const uint8_t *data, uint8_t len)
{
    (void)ctx;
    if (sm == i2cs_sm) {
        i2cs_bad += len > 2 || i2cs_ready || (len == 1 ? data[0] > 1 : data[1] != 0);
        pem_i2c_slave_record(&i2cs, data, len, i2cs_out);
        i2cs_ready = 1;
        return;
    }
    for (uint8_t i = 0; i < len; i++, rx_len[sm]++) {
        rx_err[sm] += data[i] != pattern(sm, rx_len[sm]);
        rx_data[sm][rx_len[sm] % sizeof rx_data[sm]] = data[i];
    }
}

void cs_init(void)
{
    pem_link_init(&link_, ring, RING, 8, 5);
    link_.dma_index = dma_index;
    link_.on_data = on_data;
    dma = 0;
    memset(rx_len, 0, sizeof rx_len);
    memset(rx_err, 0, sizeof rx_err);
}

/* The DMA moves the next ring byte to the SPI data register. */
uint8_t cs_dma_next(void) { return ring[dma++ % RING]; }
void cs_rx_byte(uint8_t b, uint32_t ms) { pem_link_rx_byte(&link_, b, ms); }
void cs_service(uint32_t ms) { pem_link_service(&link_, ms); }

/* Queue pattern bytes up to stream position total. */
void cs_fill(uint8_t sm, uint32_t total)
{
    while (link_.sm[sm].end < total) {
        uint8_t b = pattern(sm, link_.sm[sm].end);
        if (!pem_link_write(&link_, sm, &b, 1))
            break;
    }
}

/* Skip n bytes; returns 1 if there is data behind the gap, which is what triggers the NACK. */
int cs_gap(uint8_t sm, uint32_t n)
{
    if (link_.sm[sm].end - link_.sm[sm].next <= n)
        return 0;
    pem_link_inject_gap(&link_, sm, n);
    return 1;
}

uint32_t cs_next(uint8_t sm) { return link_.sm[sm].next; }
uint32_t cs_acked(uint8_t sm) { return link_.sm[sm].acked; }
uint32_t cs_rx_len(uint8_t sm) { return rx_len[sm]; }
uint32_t cs_rx_err(uint8_t sm) { return rx_err[sm]; }
uint32_t cs_nacks(uint8_t sm) { return link_.sm[sm].nacks; }
uint32_t cs_watchdogs(uint8_t sm) { return link_.sm[sm].watchdogs; }
uint32_t cs_bad(void)
{
    uint32_t n = link_.parser.bad_bytes;
    for (int i = 0; i < (int)PEM_NUM_SM; i++)
        n += link_.sm[i].bad_acks;
    return n;
}

/* ---- Protocol programs ---- */

static void write_imem(uint8_t addr, uint16_t value)
{
    writes[num_writes++] = (uint32_t)addr << 16 | value;
}

static void write_csr(uint8_t addr, uint16_t value)
{
    writes[num_writes++] = 1u << 24 | (uint32_t)addr << 16 | value;
}

/* prog: 0 UART TX, 1 UART RX, 2 SPI, 3 I2C, 4 RMII TX, 5 RMII RX, 6 MDIO,
 * 7 to 10 SPI slave mode 0 to 3, 11 SPI slave with CS_N,
 * 12 to 15 SPI master mode 0 to 3, 16 I2C at 400 kHz, 17 I2C with stretching, 18 output pins,
 * 19 RGMII TX, 20 RGMII RX, 21 MDIO for RGMII, 22 RGMII TXC.
 * clkdiv 0 keeps the one of the program. Returns the next free address, 0 if full. */
uint32_t cs_load_div(int prog, uint8_t core, uint8_t at, uint16_t clkdiv)
{
    static const pem_program_t *const progs[] = {&pem_prog_uart_tx, &pem_prog_uart_rx,
                                                 &pem_prog_spi_adc, &pem_prog_i2c,
                                                 &pem_prog_rmii_tx, &pem_prog_rmii_rx,
                                                 &pem_prog_mdio, &pem_prog_spi_slave[0],
                                                 &pem_prog_spi_slave[1], &pem_prog_spi_slave[2],
                                                 &pem_prog_spi_slave[3], &pem_prog_spi_slave_cs,
                                                 &pem_prog_spi_master[0], &pem_prog_spi_master[1],
                                                 &pem_prog_spi_master[2], &pem_prog_spi_master[3],
                                                 &pem_prog_i2c_400k, &pem_prog_i2c_od,
                                                 &pem_prog_pins_out, &pem_prog_rgmii_tx,
                                                 &pem_prog_rgmii_rx, &pem_prog_rgmii_mdio,
                                                 &pem_prog_rgmii_txc};
    pem_program_t p = *progs[prog];
    if (clkdiv)
        p.clkdiv = clkdiv;
    return pem_program_load(&p, core, at, write_imem, write_csr);
}
uint32_t cs_load(int prog, uint8_t core, uint8_t at) { return cs_load_div(prog, core, at, 0); }
uint32_t cs_uart_clkdiv(uint32_t baud) { return PEM_UART_CLKDIV(baud); }

uint32_t cs_i2c_od_unit(uint8_t *out, int start, uint8_t data, int drive_ack, int stop)
{
    return pem_i2c_od_unit(out, (pem_i2c_start_t)start, data, drive_ack, stop);
}
/* byte << 8 | not acknowledged */
uint32_t cs_i2c_od_result(const uint8_t *in, int start)
{
    uint8_t v;
    bool ack;
    pem_i2c_od_result(in, (pem_i2c_start_t)start, &v, &ack);
    return (uint32_t)v << 8 | !ack;
}

uint32_t cs_num_writes(void) { return num_writes; }
uint32_t cs_write(uint32_t i) { return writes[i]; }

uint32_t cs_i2c_unit(int start, uint8_t data, int drive_ack, int stop)
{
    uint8_t b[2];
    pem_i2c_unit(b, start, data, drive_ack, stop);
    return (uint32_t)b[0] << 8 | b[1];
}

/* I2C slave on SM and core sm. cs_i2cs_take: 0x10000 | answer, once per record */
void cs_i2cs_load(uint8_t sm, uint8_t address)
{
    memset(&dev, 0, sizeof dev);
    i2cs_sm = sm;
    num_writes = 0;
    pem_i2c_slave_load(sm, address, write_imem, write_csr);
}
uint32_t cs_i2cs_take(void)
{
    uint32_t v = i2cs_ready << 16 | (uint32_t)i2cs_out[0] << 8 | i2cs_out[1];
    i2cs_ready = 0;
    return v;
}
uint32_t cs_i2cs_reg(uint8_t a) { return dev.regs[a]; }
uint32_t cs_i2cs_count(int what) { return what == 0 ? dev.starts : what == 1 ? dev.writes : what == 2 ? dev.reads : i2cs_bad; }

int cs_send(uint8_t sm, uint8_t byte) { return (int)pem_link_write(&link_, sm, &byte, 1); }
uint32_t cs_rx_byte_at(uint8_t sm, uint32_t i) { return rx_data[sm][i % sizeof rx_data[sm]]; }

/* ---- Ethernet ---- */

static pem_eth_rx_t eth;

void cs_eth_init(uint8_t sm) { num_writes = 0; pem_eth_rx_init(&eth, sm); }
int cs_eth_rx(uint8_t b) { return (int)pem_eth_rx_byte(&eth, b); }
int cs_eth_rx_block(const uint8_t *data, uint32_t len, uint32_t *used)
{
    return (int)pem_eth_rx(&eth, data, len, used);
}
uint32_t cs_eth_len(void) { return eth.len; }
const uint8_t *cs_eth_frame(void) { return eth.frame; }
uint32_t cs_eth_bad_bytes(void) { return eth.parser.bad_bytes; }
/* Item of another SM: SM number << 8 | length */
uint32_t cs_eth_item(void) { return (uint32_t)eth.parser.item.sm << 8 | eth.parser.item.len; }
const uint8_t *cs_eth_item_data(void) { return eth.parser.item.data; }
