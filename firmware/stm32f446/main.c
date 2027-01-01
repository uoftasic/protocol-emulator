/*
 * Bring-up tests for the Protocol Emulator on the DE1-SoC, MCU side.
 *
 * Commands on the ST-LINK virtual COM port (115200 8N1), one character each:
 *   2  UART programmer and CSR checks
 *   3  link clock frequency and stop level
 *   4  echo data path, as test_link_echo_data_path in test/test.py
 *   5  gap / NACK recovery, then a sweep of SCLK divider x miso_dly with four SMs
 *   6  UART, SPI and I2C programs on the cores, against real devices
 *   7  Ethernet frames through the RMII programs, looped back in the FPGA; e: 30 s per line
 *   8  a core as SPI slave of this MCU (needs four extra wires); s: 6 s per line
 *   9  a core as SPI master of this MCU, on the same wires; m: 6 s per line
 *   i  a core as I2C slave of this MCU, on the I2C bus of the FPGA board; j: 6 s per line
 *   u  UART programs from 9600 baud to 2.5 Mbaud; v: 6 s per line
 *   n  the Ethernet port of the FPGA board: answers ARP, ping and UDP echo until a key (net_test.ps1)
 *   l  60 s soak at /4 with the best miso_dly of the last sweep (3 if there was none)
 *   b  what limits the echo rate: CPU speed and link settings
 *   k  pem_tx_skid: hold, SM reset, link stop, then full-speed pushes, 10 s per line
 *   g  IMEM written through pem_programmer and executed
 *   a  2 to 9, i and u
 *   r  reset the chip
 * Every check prints PASS or FAIL, and each command ends with a "DONE" line.
 */
#include <stdarg.h>
#include <stdio.h>
#include <string.h>

#include "board.h"
#include "pem_eth.h"
#include "pem_link_proto.h"
#include "pem_programs.h"

#define RING_GUARD      8u
#define WATCHDOG_MS     5u
#define UART_TIMEOUT_MS 20u     /* a packet and its reply take 0.7 ms */

static pem_link_t link;
static bool link_running;
static uint32_t mosi_rd;        /* next mosi_ring index to parse */
static uint32_t last_poll, max_poll_gap;    /* cycles; a gap over one lap loses data */
static int checks_failed;
static void (*background)(void);    /* extra work for link_poll(), must not wait */
static void (*idle_poll)(void);     /* called by link_poll() while the link layer is not running */
static uint8_t best_dly = 3;
static uint16_t tx_cfg = PEM_LINK_TX_CFG_RESET, sm_cfg = PEM_LINK_SM_CFG_RESET;  /* used by stress() */
static struct {
    uint32_t polls, mosi_bytes, mosi_used, elapsed_ms, total;
} stats;                        /* one stress() run */

/* ---- Console ---- */

static void print(const char *fmt, ...) __attribute__((format(printf, 1, 2)));
static void link_poll(void);

static void print(const char *fmt, ...)
{
    char line[160];
    va_list ap;
    va_start(ap, fmt);
    vsnprintf(line, sizeof line, fmt, ap);
    va_end(ap);
    /* Keep polling while the console is busy: a character takes as long as one from the chip */
    for (const char *p = line; *p; p++) {
        if (*p == '\n') {
            while (!console_ready())
                link_poll();
            console_putc('\r');
        }
        while (!console_ready())
            link_poll();
        console_putc(*p);
    }
}

static bool check(bool ok, const char *name, uint32_t got, uint32_t want)
{
    print("  %s %-34s got 0x%04lX want 0x%04lX\n", ok ? "PASS" : "FAIL", name,
          (unsigned long)got, (unsigned long)want);
    if (!ok)
        checks_failed++;
    return ok;
}

/* ---- UART programmer (pem_programmer). The link keeps being served while waiting. ----
 * Every packet is 4 bytes and gets a 4-byte reply. A missing or wrong reply is counted in
 * prog_errors and fails the command that is running. */

static uint32_t prog_packets, prog_errors;

static void chip_send(const uint8_t *data, int len)
{
    for (int i = 0; i < len; i++) {
        while (!chip_uart_tx_ready())
            link_poll();
        chip_uart_putc(data[i]);
    }
}

/* Receive n bytes, or fewer on a timeout. Returns the count. */
static int chip_recv(uint8_t *data, int n, uint32_t timeout_ms)
{
    for (int i = 0; i < n; i++) {
        uint32_t start = millis();
        int b;
        while ((b = chip_uart_getc()) < 0) {
            link_poll();
            if (millis() - start > timeout_ms)
                return i;
        }
        data[i] = (uint8_t)b;
    }
    return n;
}

/* One packet and its reply. Returns false on a timeout. */
static bool prog_xfer(uint8_t cmd, uint8_t addr, uint16_t data, uint8_t reply[4])
{
    const uint8_t pkt[] = {cmd, addr, (uint8_t)(data >> 8), (uint8_t)data};
    chip_send(pkt, sizeof pkt);
    prog_packets++;
    return chip_recv(reply, 4, UART_TIMEOUT_MS) == 4;
}

static void prog_error(const char *what, uint8_t cmd, uint8_t addr, const uint8_t r[4], int got)
{
    prog_errors++;
    checks_failed++;
    print("  FAIL programmer %s %02X %02X: reply (%d B) %02X %02X %02X %02X\n", what, cmd, addr, got,
          r[0], r[1], r[2], r[3]);
}

static void prog_write(uint8_t cmd, uint8_t addr, uint16_t value)
{
    uint8_t r[4] = {0};
    bool ok = prog_xfer(cmd, addr, value, r);
    if (!ok || r[0] != cmd || r[1] != addr || r[2] != (uint8_t)(value >> 8) || r[3] != (uint8_t)value)
        prog_error("write echo", cmd, addr, r, ok ? 4 : -1);
}

static void write_csr(uint8_t addr, uint16_t value) { prog_write(PEM_CMD_CSR_WRITE, addr, value); }
static void write_imem(uint8_t addr, uint16_t value) { prog_write(PEM_CMD_IMEM_WRITE, addr, value); }

/* Returns the value, or -1 on a timeout or a wrong reply. */
static int32_t read_csr(uint8_t addr)
{
    uint8_t r[4] = {0};
    while (chip_uart_getc() >= 0) {
    }
    bool ok = prog_xfer(PEM_CMD_CSR_READ, addr, 0, r);
    if (!ok || r[0] != PEM_CMD_CSR_READ || r[1] != addr) {
        prog_error("read", PEM_CMD_CSR_READ, addr, r, ok ? 4 : -1);
        return -1;
    }
    return (int32_t)(r[2] << 8 | r[3]);
}

/* A pin reset is the quickest way back to a known state (the programmer drops a partial
 * packet only after 20 ms). */
static void chip_reset(void)
{
    link_running = false;
    spi_stop();
    chip_reset_pin(true);
    delay_us(100);
    chip_reset_pin(false);
    delay_us(200);
    while (chip_uart_getc() >= 0) {
    }
}

/* ---- Link ---- */

static void link_poll(void)
{
    static bool busy;   /* callbacks may print, and print() polls */
    if (!link_running && idle_poll)
        idle_poll();
    if (!link_running || busy)
        return;
    busy = true;
    uint32_t now = cycles();
    if (now - last_poll > max_poll_gap)
        max_poll_gap = now - last_poll;
    last_poll = now;

    stats.polls++;
    uint32_t ms = millis();
    uint32_t wr = mosi_dma_index();
    while (mosi_rd != wr) {
        uint32_t n = (wr > mosi_rd ? wr : MOSI_RING_SIZE) - mosi_rd;
        pem_link_rx(&link, &mosi_ring[mosi_rd], n, ms);
        mosi_rd = (mosi_rd + n) % MOSI_RING_SIZE;
        stats.mosi_bytes += n;
    }
    if (background)
        background();
    pem_link_service(&link, ms);
    busy = false;
}

static void link_start(uint8_t sclk_sel, uint8_t miso_dly)
{
    pem_link_init(&link, miso_ring, MISO_RING_SIZE, RING_GUARD, WATCHDOG_MS);
    link.dma_index = miso_dma_index;
    mosi_rd = 0;
    spi_start();                /* first MISO byte is on the pin before link_en */
    last_poll = cycles();
    max_poll_gap = 0;
    link_running = true;
    write_csr(PEM_CSR_LINK_CTRL, PEM_LINK_CTRL_VALUE(sclk_sel, miso_dly, true));
}

static void link_stop(uint8_t sclk_sel, uint8_t miso_dly)
{
    write_csr(PEM_CSR_LINK_CTRL, PEM_LINK_CTRL_VALUE(sclk_sel, miso_dly, false));
    link_running = false;
    spi_stop();
}

static void load_echo(void)
{
    static const uint16_t program[] = {
        0x80A0,     /* PULL block */
        0xA0A7,     /* MOV ISR, OSR */
        0x8020,     /* PUSH block */
        0x0000,     /* JMP 0 */
    };
    for (uint8_t i = 0; i < 4; i++)
        write_imem(i, program[i]);
}

/* ---- Stage 2 ---- */

static bool reply_is(const uint8_t r[4], uint8_t a, uint8_t b, uint8_t c, uint8_t d)
{
    return r[0] == a && r[1] == b && r[2] == c && r[3] == d;
}

static void print_reply(const char *name, bool ok, const uint8_t r[4], int got)
{
    print("  %s %-34s reply (%d B) %02X %02X %02X %02X\n", ok ? "PASS" : "FAIL", name, got, r[0], r[1],
          r[2], r[3]);
    if (!ok)
        checks_failed++;
}

/* Write a, read back, write b, read back. mask: the bits the register keeps. */
static void rw_check(const char *name, uint8_t addr, uint16_t mask, uint16_t a, uint16_t b, uint32_t *bad)
{
    uint16_t v[2] = {a, b};
    for (int i = 0; i < 2; i++) {
        write_csr(addr, v[i]);
        int32_t got = read_csr(addr);
        if (got != (int32_t)(v[i] & mask)) {
            (*bad)++;
            print("  FAIL %s (0x%02X) wrote 0x%04X read 0x%04lX want 0x%04X\n", name, addr, v[i],
                  (unsigned long)got, v[i] & mask);
        }
    }
}

static void stage2(void)
{
    print("== Stage 2: UART programmer (pem_programmer) and CSRs\n");
    chip_reset();
    uint32_t errors0 = prog_errors;
    uint8_t r[4] = {0};

    int32_t v = read_csr(PEM_CSR_CAPABILITIES);
    if (v < 0) {
        print("  FAIL no reply from the chip on the UART\n");
        return;
    }
    check(v == PEM_CAPABILITIES, "CAPABILITIES (0x00)", (uint32_t)v, PEM_CAPABILITIES);

    /* Protocol: PING, NACKs, partial packet timeout, packets back to back */
    bool ok = prog_xfer(PEM_CMD_PING, 0x3C, 0x1234, r);
    print_reply("PING A5 3C -> A5 3C 50 45", ok && reply_is(r, 0xA5, 0x3C, 0x50, 0x45), r, ok ? 4 : -1);
    memset(r, 0, 4);
    ok = prog_xfer(PEM_CMD_UNKNOWN, 0x12, 0xABCD, r);
    print_reply("unknown 7F 12 -> EE 12 00 7F", ok && reply_is(r, 0xEE, 0x12, 0x00, 0x7F), r, ok ? 4 : -1);
    memset(r, 0, 4);
    ok = prog_xfer(PEM_CMD_IMEM_READ, 0x05, 0, r);
    print_reply("IMEM_RD 10 05 -> EE 05 00 10 (no port)", ok && reply_is(r, 0xEE, 0x05, 0x00, 0x10), r,
                ok ? 4 : -1);

    /* Two bytes, then silence: dropped after 20 ms; the next packet is parsed from its first byte */
    const uint8_t half[] = {PEM_CMD_CSR_WRITE, PEM_CSR_CORE0_WRAP};
    chip_send(half, sizeof half);
    int got = chip_recv(r, 4, 40);
    check(got == 0, "no reply to a 2-byte partial packet", (uint32_t)got, 0);
    memset(r, 0, 4);
    ok = prog_xfer(PEM_CMD_PING, 0x77, 0, r);
    print_reply("PING after the partial packet timed out", ok && reply_is(r, 0xA5, 0x77, 0x50, 0x45), r,
                ok ? 4 : -1);
    v = read_csr(PEM_CSR_CORE0_WRAP);
    check(v == 0, "the dropped write did not happen", (uint32_t)v, 0);

    /* 64 PINGs back to back, without waiting for replies: all 256 reply bytes in order */
    {
        enum { N = 64 };
        uint32_t sent = 0, rcvd = 0, wrong = 0;
        uint32_t start = millis();
        while ((sent < 4 * N || rcvd < 4 * N) && millis() - start < 200) {
            if (sent < 4 * N && chip_uart_tx_ready()) {
                uint32_t k = sent / 4, j = sent % 4;
                chip_uart_putc(j == 0 ? PEM_CMD_PING : j == 1 ? (uint8_t)k : 0);
                sent++;
            }
            int b = chip_uart_getc();
            if (b >= 0) {
                uint32_t k = rcvd / 4, j = rcvd % 4;
                uint8_t want = j == 0 ? 0xA5 : j == 1 ? (uint8_t)k : j == 2 ? 0x50 : 0x45;
                wrong += (uint8_t)b != want;
                rcvd++;
            }
        }
        check(rcvd == 4 * N && wrong == 0, "64 PINGs back to back: bytes, wrong", rcvd * 1000u + wrong,
              4 * N * 1000u);
    }

    write_csr(PEM_CSR_CORE0_WRAP, 0xF456);
    v = read_csr(PEM_CSR_CORE0_WRAP);
    check(v == (0xF456 & PEM_WRAP_MASK), "core 0 WRAP (0x23) after 0xF456", (uint32_t)v,
          0xF456 & PEM_WRAP_MASK);

    v = read_csr(PEM_CSR_CORE_STATUS);
    check((v & 0x5) == 0x1, "CORE_STATUS: halted, no error", (uint32_t)v & 0x5, 0x1);

    v = read_csr(PEM_CSR_LINK_CTRL);
    check(v == PEM_LINK_CTRL_RESET, "LINK_CTRL (0x60)", (uint32_t)v, PEM_LINK_CTRL_RESET);
    v = read_csr(PEM_CSR_LINK_TX_CFG);
    check(v == PEM_LINK_TX_CFG_RESET, "LINK_TX_CFG (0x61)", (uint32_t)v, PEM_LINK_TX_CFG_RESET);
    v = read_csr(PEM_CSR_LINK_SM_CFG(0));
    check(v == PEM_LINK_SM_CFG_RESET, "LINK_SM_CFG0 (0x64)", (uint32_t)v, PEM_LINK_SM_CFG_RESET);
    v = read_csr(PEM_CSR_LINK_SM_STATUS(0));
    check(v == 0, "LINK_SM_STATUS0 (0x68)", (uint32_t)v, 0);

    /* Write and read back the plain registers of every core bank and of the link */
    {
        uint32_t bad = 0, regs = 0;
        static const struct {
            const char *name;
            uint8_t off;
            uint16_t mask, a, b;
        } core_regs[] = {
            {"WRAP", 0x3, 0x07FF, 0x0555, 0x02AA},     {"SHIFT_CTRL", 0x4, 0x000F, 0x0005, 0x000A},
            {"SHIFT_THRESH", 0x5, 0x003F, 0x0015, 0x002A}, {"CLKDIV", 0x6, 0xFFFF, 0xA5A5, 0x5A5A},
            {"X", 0x7, 0x00FF, 0x0055, 0x00AA},        {"Y", 0x8, 0x00FF, 0x00AA, 0x0055},
            {"INIT_PC", 0xC, 0x001F, 0x0015, 0x000A},  {"PIN_OUT", 0xE, 0x00FF, 0x0055, 0x00AA},
            {"PIN_DIR", 0xF, 0x00FF, 0x00AA, 0x0055},
        };
        for (uint8_t c = 0; c < 4; c++)
            for (unsigned i = 0; i < sizeof core_regs / sizeof core_regs[0]; i++, regs++)
                rw_check(core_regs[i].name, (uint8_t)(PEM_CSR_CORE_SM_CTRL(c) + core_regs[i].off), core_regs[i].mask,
                         core_regs[i].a, core_regs[i].b, &bad);
        rw_check("LINK_CTRL (link_en 0)", PEM_CSR_LINK_CTRL, 0x003F, 0x002A, 0x001C, &bad);
        rw_check("LINK_TX_CFG", PEM_CSR_LINK_TX_CFG, 0x0FFF, 0x0A5A, 0x05A5, &bad);
        regs += 2;
        for (uint8_t s = 0; s < 4; s++, regs++)
            rw_check("LINK_SM_CFG", (uint8_t)PEM_CSR_LINK_SM_CFG(s), 0xFFFF, 0xA55A, 0x5AA5, &bad);
        v = read_csr(PEM_CSR_CORE_STATUS);
        check(bad == 0, "CSR write/read back, registers x 2 values", regs, regs);
        check(v >= 0 && (v & PEM_CORE_STATUS_ERROR) == 0, "no sticky error from those writes",
              (uint32_t)v & 0x4, 0);
    }

    write_csr(PEM_CSR_LINK_RESERVED, 0xFFFF);
    v = read_csr(PEM_CSR_CORE_STATUS);
    check(v >= 0 && (v & PEM_CORE_STATUS_ERROR) != 0, "sticky error after writing 0x6D", (uint32_t)v & 0x4, 0x4);
    v = read_csr(PEM_CSR_LINK_RESERVED);
    check(v == 0, "reserved 0x6D reads 0", (uint32_t)v, 0);
    write_csr(PEM_CSR_CORE_STATUS, PEM_CORE_STATUS_ERROR);
    v = read_csr(PEM_CSR_CORE_STATUS);
    check((v & PEM_CORE_STATUS_ERROR) == 0, "sticky error cleared by W1C", (uint32_t)v & 0x4, 0);

    print("  programmer: %lu packets so far, %lu reply errors in this stage\n", (unsigned long)prog_packets,
          (unsigned long)(prog_errors - errors0));
    chip_reset();
}

/* ---- Stage 3 ---- */

static bool within(uint32_t got, uint32_t want, uint32_t permille)
{
    uint32_t diff = got > want ? got - want : want - got;
    return (uint64_t)diff * 1000u <= (uint64_t)want * permille;
}

static void stage3(void)
{
    print("== Stage 3: link clocks\n");
    for (uint8_t sel = 0; sel < 4; sel++) {
        uint32_t want = CHIP_CLK_HZ >> (2 + sel);
        chip_reset();
        spi_start();
        sclk_count_start();
        write_csr(PEM_CSR_LINK_CTRL, PEM_LINK_CTRL_VALUE(sel, 3, true));

        /* SCLK_RX: edges counted by TIM2. SCLK_TX: bytes counted by the SPI3 DMA. The DMA
         * index wraps, so it is read often. */
        uint32_t edges0 = sclk_count(), start = cycles(), idx = mosi_dma_index(), bytes = 0;
        while (cycles() - start < SYSCLK_HZ / 20) {     /* 50 ms */
            uint32_t now = mosi_dma_index();
            bytes += (now - idx) % MOSI_RING_SIZE;
            idx = now;
        }
        uint32_t rx_hz = (sclk_count() - edges0) * 20u;
        uint32_t tx_hz = bytes * 8u * 20u;
        bool ok = within(rx_hz, want, 2) && within(tx_hz, want, 2);
        print("  %s /%-2u SCLK_RX %lu Hz, SCLK_TX %lu Hz, want %lu Hz\n", ok ? "PASS" : "FAIL",
              4u << sel, (unsigned long)rx_hz, (unsigned long)tx_hz, (unsigned long)want);
        if (!ok)
            checks_failed++;

        write_csr(PEM_CSR_LINK_CTRL, PEM_LINK_CTRL_VALUE(sel, 3, false));
        delay_us(100);
        uint32_t edges = sclk_count();
        uint32_t high = 0;
        for (int i = 0; i < 1000; i++) {
            high |= spi_pin_levels();
            delay_us(1);
        }
        check(sclk_count() == edges && high == 0, "stopped, SCLKs and MOSI low", high, 0);
        sclk_count_stop();
        spi_stop();
    }
}

/* ---- Stage 4 ---- */

static struct {
    uint8_t data[32];
    uint32_t len;
    uint32_t records;
    uint32_t other_sm;
} echo;

static void echo_data(void *ctx, uint8_t sm, const uint8_t *data, uint8_t len)
{
    (void)ctx;
    echo.records++;
    if (sm != 0)
        echo.other_sm++;
    for (uint8_t i = 0; i < len && sm == 0 && echo.len < sizeof echo.data; i++)
        echo.data[echo.len++] = data[i];
}

static void stage4(void)
{
    static const uint8_t payload[] = {0x5A, 0xC3, 0x81, 0x7E};
    print("== Stage 4: echo data path, /16, miso_dly 3\n");
    chip_reset();
    load_echo();
    write_csr(PEM_CSR_CORE_SM_CTRL(0), PEM_CONT_RUN);

    memset(&echo, 0, sizeof echo);
    link_start(2, 3);
    link.on_data = echo_data;
    pem_link_write(&link, 0, payload, sizeof payload);  /* goes out as 83 00 5A C3 81 7E */

    uint32_t start = millis();
    while (millis() - start < 20 && (echo.len < sizeof payload || link.sm[0].acked < sizeof payload))
        link_poll();
    /* A little longer, so that anything unexpected shows up too */
    start = millis();
    while (millis() - start < 5)
        link_poll();

    bool same = echo.len == sizeof payload && memcmp(echo.data, payload, sizeof payload) == 0;
    print("  %s echo payload in %lu TX record(s):", same ? "PASS" : "FAIL", (unsigned long)echo.records);
    for (uint32_t i = 0; i < echo.len; i++)
        print(" %02X", echo.data[i]);
    print("\n");
    if (!same)
        checks_failed++;
    check(link.sm[0].acked == 4, "ACK credit C for SM0", link.sm[0].acked, 4);
    check(link.sm[0].nacks == 0, "NACKs", link.sm[0].nacks, 0);
    check(link.parser.bad_bytes == 0, "unexpected MOSI bytes", link.parser.bad_bytes, 0);
    check(echo.other_sm == 0, "records for another SM", echo.other_sm, 0);

    int32_t v = read_csr(PEM_CSR_LINK_HDR_ERR);
    check(v == 0, "LINK_HDR_ERR (0x62)", (uint32_t)v, 0);
    v = read_csr(PEM_CSR_LINK_SM_STATUS(0));
    check(v == 0, "LINK_SM_STATUS0 (0x68)", (uint32_t)v, 0);
    v = read_csr(PEM_CSR_CORE_STATUS);
    check(v >= 0 && (v & PEM_CORE_STATUS_ERROR) == 0, "CORE_STATUS sticky error", (uint32_t)v & 0x4, 0);
    link_stop(2, 3);
}

/* ---- Stage 5 ---- */

/* Test pattern: a hash of the SM and the stream position, so it needs no storage and a lost,
 * repeated or swapped byte is seen. It covers every byte value, header-like ones included. */
static inline uint8_t pattern(uint32_t sm, uint32_t pos)
{
    return (uint8_t)(((pos + 1u) * 0x9E3779B1u + sm * 0x5851F42Du) >> 24);
}

static struct {
    uint32_t len[PEM_NUM_SM];
    uint32_t errors[PEM_NUM_SM];
} rx;

static void stress_data(void *ctx, uint8_t sm, const uint8_t *data, uint8_t len)
{
    (void)ctx;
    uint32_t pos = rx.len[sm];
    for (uint8_t i = 0; i < len; i++, pos++)
        if (data[i] != pattern(sm, pos))
            rx.errors[sm]++;
    rx.len[sm] = pos;
    stats.mosi_used += len + 1u;    /* ACKs and NACKs are added at the end of the run */
}

/* Echo on the SMs in sms for ms milliseconds, then drain. gap > 0 drops that many stream
 * bytes on SM 0 once per 256 bytes. Returns true if everything came back intact. */
static bool stress(uint8_t sclk_sel, uint8_t dly, uint32_t sms, uint32_t ms, uint32_t gap)
{
    chip_reset();
    load_echo();
    for (uint8_t s = 0; s < PEM_NUM_SM; s++)
        if (sms >> s & 1)
            write_csr((uint8_t)PEM_CSR_CORE_SM_CTRL(s), PEM_CONT_RUN);
    memset(&rx, 0, sizeof rx);
    write_csr(PEM_CSR_LINK_TX_CFG, tx_cfg);
    for (uint8_t s = 0; s < PEM_NUM_SM; s++)
        write_csr((uint8_t)PEM_CSR_LINK_SM_CFG(s), sm_cfg);
    link_start(sclk_sel, dly);
    memset(&stats, 0, sizeof stats);
    link.on_data = stress_data;

    uint32_t gaps = 0, next_gap = 100;
    uint32_t start = millis(), elapsed;
    bool desync = false, drained = false;
    while ((elapsed = millis() - start) < ms + 100 && !desync && !drained) {
        drained = elapsed >= ms;
        for (uint8_t s = 0; s < PEM_NUM_SM; s++) {
            if (!(sms >> s & 1))
                continue;
            pem_sm_tx_t *t = &link.sm[s];
            if (elapsed < ms && t->end - t->acked <= PEM_SM_BUF_SIZE - 16) {
                uint8_t chunk[16];
                for (uint32_t i = 0; i < sizeof chunk; i++)
                    chunk[i] = pattern(s, t->end + i);
                pem_link_write(&link, s, chunk, sizeof chunk);
            }
            if (gap && s == 0 && t->next >= next_gap && t->end - t->next > gap) {
                pem_link_inject_gap(&link, 0, gap);
                gaps++;
                next_gap = t->next + 256;
            }
            desync |= t->bad_acks != 0;
            if (t->acked != t->end || rx.len[s] != t->end)
                drained = false;
        }
        link_poll();
    }
    elapsed = millis() - start;
    uint32_t polls = stats.polls, mosi_bytes = stats.mosi_bytes, mosi_used = stats.mosi_used;

    uint32_t total = 0, errors = 0, nacks = 0, wd = 0;
    for (uint8_t s = 0; s < PEM_NUM_SM; s++) {
        total += rx.len[s];
        errors += rx.errors[s];
        nacks += link.sm[s].nacks;
        mosi_used += 2u * (link.sm[s].acks + link.sm[s].nacks);
        wd += link.sm[s].watchdogs;
    }
    uint32_t lap = (MOSI_RING_SIZE * 8u) * (4u << sclk_sel) / 10u * 36u;    /* cycles per lap */
    bool overrun = max_poll_gap >= lap;
    int32_t hdr = read_csr(PEM_CSR_LINK_HDR_ERR);
    int32_t core = read_csr(PEM_CSR_CORE_STATUS);
    bool wrapped = true;
    for (uint8_t s = 0; s < PEM_NUM_SM; s++)
        if (sms >> s & 1)
            wrapped &= rx.len[s] > 512;

    bool ok = drained && !desync && !overrun && errors == 0 && hdr == 0 && wd == 0 && wrapped &&
              nacks == gaps && link.parser.bad_bytes == 0 && core >= 0 && !(core & PEM_CORE_STATUS_ERROR);
    print("  %s /%-2u dly %u SMs %lX: %7lu B %4lu kB/s err %lu nack %lu/%lu hdr %ld wd %lu bad %lu%s%s%s\n",
          ok ? "PASS" : "FAIL", 4u << sclk_sel, dly, (unsigned long)sms, (unsigned long)total,
          (unsigned long)(total / (elapsed ? elapsed : 1)), (unsigned long)errors,
          (unsigned long)nacks, (unsigned long)gaps, (long)hdr, (unsigned long)wd,
          (unsigned long)link.parser.bad_bytes, desync ? " DESYNC" : "", drained ? "" : " NOT-DRAINED",
          overrun ? " POLL-OVERRUN" : "");
    link_stop(sclk_sel, dly);
    stats.polls = polls;
    stats.mosi_bytes = mosi_bytes;
    stats.mosi_used = mosi_used;
    stats.elapsed_ms = elapsed;
    stats.total = total;
    return ok;
}

static void stage5(void)
{
    print("== Stage 5a: one SM, SEQ wrap, then injected gaps at /16 and /4\n");
    if (!stress(2, 3, 0x1, 1000, 0))
        checks_failed++;
    if (!stress(2, 3, 0x1, 1000, 3))
        checks_failed++;
    if (!stress(0, 3, 0xF, 1000, 3))    /* gaps on SM 0, with the other SMs busy */
        checks_failed++;

    /* The sweep maps the working range: a FAIL here is a result, not a failed check */
    print("== Stage 5b: sweep, four SMs, 1 s each\n");
    uint8_t good_dly = 0;
    for (int sel = 3; sel >= 0; sel--)
        for (uint8_t dly = 1; dly <= 3; dly++)
            if (stress((uint8_t)sel, dly, 0xF, 1000, 0) && sel == 0)
                good_dly = dly;
    if (good_dly) {
        best_dly = good_dly;
        print("  /4 works, largest miso_dly %u\n", good_dly);
    }
}

static void soak(void)
{
    print("== Soak: /4, miso_dly %u, four SMs, 60 s\n", best_dly);
    if (!stress(0, best_dly, 0xF, 60000, 0))
        checks_failed++;
}

#include "stage6.inc"
#include "stage7.inc"
#include "stage8.inc"
#include "stage9.inc"
#include "stage10.inc"
#include "stage11.inc"
#include "stage12.inc"
#include "stage13.inc"

/* What limits the echo rate? The same load with the CPU at full and half speed, and with
 * larger MOSI records and fewer ACKs. */
static void bench(void)
{
    static const struct {
        const char *name;
        uint16_t tx, sm;
        bool half;
    } cases[] = {
        {"defaults", 0x0104, 0x2004, false},
        {"defaults, CPU at half speed", 0x0104, 0x2004, true},
        {"tx_batch 8", 0x0108, 0x2004, false},
        {"tx_batch 8, ack_every 8", 0x0108, 0x2008, false},
    };
    print("== Throughput: four SMs, miso_dly 3, 1 s each\n");
    for (int sel = 2; sel >= 0; sel--)
        for (unsigned i = 0; i < sizeof cases / sizeof cases[0]; i++) {
            tx_cfg = cases[i].tx;
            sm_cfg = cases[i].sm;
            board_cpu_half(cases[i].half);
            bool ok = stress((uint8_t)sel, 3, 0xF, 1000, 0);
            board_cpu_half(false);
            if (!ok)
                checks_failed++;
            uint32_t used = (uint32_t)(100ull * stats.mosi_used / (stats.mosi_bytes ? stats.mosi_bytes : 1));
            uint32_t loop_ns = (uint32_t)(1000000ull * stats.elapsed_ms / (stats.polls ? stats.polls : 1));
            uint32_t byte_ns = 160u * (4u << sel);
            print("       %s: MOSI %lu%% used, MCU loop %lu.%lu us = %lu byte times\n", cases[i].name,
                  (unsigned long)used, (unsigned long)(loop_ns / 1000), (unsigned long)(loop_ns / 100 % 10),
                  (unsigned long)(loop_ns / byte_ns));
        }
    tx_cfg = PEM_LINK_TX_CFG_RESET;
    sm_cfg = PEM_LINK_SM_CFG_RESET;
}

int main(void)
{
    board_init();
    leds(false, true, false);
    chip_reset();
    print("\nPEm bring-up firmware. Commands: 2 3 4 5 6 7 8 9 i u n b l e s m j v k g a r\n");

    for (;;) {
        int c = console_getc();
        if (c < 0)
            continue;
        checks_failed = 0;
        leds(false, true, false);
        switch (c) {
        case '2': stage2(); break;
        case '3': stage3(); break;
        case '4': stage4(); break;
        case '5': stage5(); break;
        case 'l': soak(); break;
        case 'b': bench(); break;
        case '6': stage6(); break;
        case '7': stage7(2000); break;
        case 'e': stage7(30000); break;
        case '8': stage8(1000); break;
        case 's': stage8(6000); break;
        case '9': stage9(1000); break;
        case 'm': stage9(6000); break;
        case 'i': stage10(1000); break;
        case 'j': stage10(6000); break;
        case 'u': stage11(1000); break;
        case 'v': stage11(6000); break;
        case 'n': stage12(); break;
        case 'k': stage13(10000); break;
        case 'g': stage_imem(); break;
        case 'x': stage8_low(); break;
        case 'y': stage8_cs(); break;
        case 'a': stage2(); stage3(); stage4(); stage5(); stage6(); stage7(2000); stage8(1000); stage9(1000);
            stage10(1000); stage11(1000); break;
        case 'r': chip_reset(); print("chip reset\n"); break;
        default: continue;
        }
        leds(checks_failed == 0, false, checks_failed != 0);
        print("DONE %c: %d check(s) failed\n", c, checks_failed);
    }
}
