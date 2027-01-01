/* ---- Stage 13: pem_tx_skid and IMEM through pem_programmer. Included by main.c. ----
 *
 * k  the core-to-link skid buffer: level and hold with the link off, link stop and LINK_SM_RST
 *    with a full buffer, then long runs of a core that pushes as fast as it can (10 s per line)
 * g  IMEM: every word written through the programmer and executed, and a write while a core runs
 *
 * The counter program pushes X and counts X down, so each core sends 00 FF FE ... 01 00 FF ...
 * A lost, repeated or swapped byte breaks the sequence. */

static const uint16_t count_words[] = {
    0xA0A1,     /* MOV ISR, X */
    0x8020,     /* PUSH block */
    0x0040,     /* JMP X--, 0 */
    0x0000,     /* JMP 0 */
};
static const pem_program_t count_prog = {
    .name = "counter", .words = count_words, .len = 4, .shift_ctrl = 0, .clkdiv = 0x0010,
};

static struct {
    uint32_t n, errors;
    uint8_t first, last;
    uint8_t buf[32];
} seq[PEM_NUM_SM];

static void seq_data(void *ctx, uint8_t sm, const uint8_t *data, uint8_t len)
{
    (void)ctx;
    for (uint8_t i = 0; i < len; i++) {
        uint8_t b = data[i];
        if (seq[sm].n == 0)
            seq[sm].first = b;
        else if (b != (uint8_t)(seq[sm].last - 1u))
            seq[sm].errors++;
        if (seq[sm].n < sizeof seq[sm].buf)
            seq[sm].buf[seq[sm].n] = b;
        seq[sm].last = b;
        seq[sm].n++;
    }
}

/* link_start() with the data callback in place before link_en, so no early byte is lost */
static void link_start_cb(uint8_t sclk_sel, uint8_t miso_dly, void (*cb)(void *, uint8_t, const uint8_t *, uint8_t))
{
    pem_link_init(&link, miso_ring, MISO_RING_SIZE, RING_GUARD, WATCHDOG_MS);
    link.dma_index = miso_dma_index;
    link.on_data = cb;
    mosi_rd = 0;
    spi_start();
    last_poll = cycles();
    max_poll_gap = 0;
    link_running = true;
    write_csr(PEM_CSR_LINK_CTRL, PEM_LINK_CTRL_VALUE(sclk_sel, miso_dly, true));
}

static void poll_ms(uint32_t ms)
{
    for (uint32_t t = millis(); millis() - t < ms;)
        link_poll();
}

static void wait_ms(uint32_t ms)
{
    for (uint32_t t = millis(); millis() - t < ms;) {
    }
}

static void print_seq(const char *what, uint8_t sm)
{
    uint32_t n = seq[sm].n < 12 ? seq[sm].n : 12;
    print("       %s: %lu B, first %02X, errors %lu:", what, (unsigned long)seq[sm].n, seq[sm].first,
          (unsigned long)seq[sm].errors);
    for (uint32_t i = 0; i < n; i++)
        print(" %02X", seq[sm].buf[i]);
    print("\n");
}

static uint8_t tx_level(int32_t status) { return (uint8_t)((uint32_t)status >> 12 & 0xF); }

static void load_counter(uint8_t cores)
{
    chip_reset();
    for (uint8_t c = 0; c < PEM_NUM_SM; c++)
        if (cores >> c & 1) {
            pem_program_load(&count_prog, c, 0, write_imem, write_csr);
            write_csr((uint8_t)(PEM_CSR_CORE_SM_CTRL(c) + 0x7), 0);    /* X = 0 */
        }
    memset(seq, 0, sizeof seq);
}

static void skid_hold(void)
{
    print("== Stage 13a: link off, core 0 pushes until it stalls\n");
    load_counter(0x1);
    write_csr(PEM_CSR_CORE_SM_CTRL(0), PEM_CONT_RUN);
    wait_ms(2);
    write_csr(PEM_CSR_CORE_SM_CTRL(0), 0);                          /* halt, the PUSH stays retained */
    int32_t st = read_csr(PEM_CSR_LINK_SM_STATUS(0));
    int32_t isr = read_csr((uint8_t)(PEM_CSR_CORE_SM_CTRL(0) + 0x9));
    int32_t core = read_csr((uint8_t)(PEM_CSR_CORE_SM_CTRL(0) + 0x1));
    check(st >= 0 && tx_level(st) == 8, "LINK_SM_STATUS0 TX level (FIFO only)", (uint32_t)tx_level(st), 8);
    check(isr == 0xF6, "ISR of the stalled PUSH: 10 bytes taken", (uint32_t)isr, 0xF6);
    print("       core 0 SM_STATUS 0x%04lX\n", (unsigned long)core);
    link_start_cb(2, 3, seq_data);
    poll_ms(20);
    print_seq("after link_en", 0);
    check(seq[0].n == 10 && seq[0].first == 0x00 && seq[0].errors == 0, "all 10 held bytes, in order",
          seq[0].n, 10);
    link_stop(2, 3);
}

static void skid_sm_rst(void)
{
    print("== Stage 13b: LINK_SM_RST with a full FIFO and skid buffer (link off)\n");
    load_counter(0x1);
    write_csr(PEM_CSR_CORE_SM_CTRL(0), PEM_CONT_RUN);
    wait_ms(2);
    write_csr(PEM_CSR_CORE_SM_CTRL(0), 0);
    write_csr(PEM_CSR_LINK_SM_RST, 0x1);
    write_csr(PEM_CSR_LINK_SM_RST, 0x0);
    int32_t st = read_csr(PEM_CSR_LINK_SM_STATUS(0));
    check(st >= 0 && tx_level(st) == 0, "TX level after LINK_SM_RST", (uint32_t)tx_level(st), 0);
    write_csr(PEM_CSR_CORE_SM_CTRL(0), PEM_CONT_RUN);             /* the retained PUSH (F6) goes first */
    wait_ms(2);
    write_csr(PEM_CSR_CORE_SM_CTRL(0), 0);
    link_start_cb(2, 3, seq_data);
    poll_ms(20);
    print_seq("after link_en", 0);
    /* Skid cleared too: F6..ED. Skid kept: F8 F7, then F6.. */
    check(seq[0].n == 10 && seq[0].first == 0xF6 && seq[0].errors == 0,
          "SM_RST empties FIFO and skid: next is F6", seq[0].first, 0xF6);
    link_stop(2, 3);
}

/* A record in flight at the stop is cut: its bytes already on MOSI were popped from the FIFO
 * but the MCU drops the incomplete record. k = those bytes, from the MCU parser. Documented
 * behaviour: the flush drops the 8 FIFO bytes, the 2 skid bytes survive, so gap = 8 + k
 * (10 + k if the skid were cleared too). */
static bool skid_stop_once(int run)
{
    load_counter(0x1);
    write_csr(PEM_CSR_LINK_TX_CFG, 0x0011);
    link_start_cb(3, 3, seq_data);
    write_csr(PEM_CSR_CORE_SM_CTRL(0), PEM_CONT_RUN);
    poll_ms(20u + 7u * (uint32_t)run);
    write_csr(PEM_CSR_LINK_CTRL, PEM_LINK_CTRL_VALUE(3, 3, false)); /* stop, then the flush */
    poll_ms(2);
    uint32_t n1 = seq[0].n, e1 = seq[0].errors;
    uint8_t last = seq[0].last;
    uint8_t cut = link.parser.need ? (uint8_t)(link.parser.item.len - link.parser.need) : 0;
    uint8_t cut_len = link.parser.need ? link.parser.item.len : 0;
    write_csr(PEM_CSR_CORE_SM_CTRL(0), 0);
    int32_t st = read_csr(PEM_CSR_LINK_SM_STATUS(0));
    link_running = false;
    spi_stop();

    memset(seq, 0, sizeof seq);
    link_start_cb(3, 3, seq_data);
    poll_ms(20);
    uint8_t gap = (uint8_t)(last - seq[0].first - 1u);
    bool ok = n1 > 100 && e1 == 0 && st >= 0 && tx_level(st) == 8 && seq[0].n == 10 && seq[0].errors == 0 &&
              gap == 8u + cut;
    print("  %s run %d: %5lu B in order before; last %02X, first after %02X, gap %2u = 8 + cut %u (record of %u);"
          " level %u; %lu B after\n", ok ? "PASS" : "FAIL", run, (unsigned long)n1, last, seq[0].first, gap, cut,
          cut_len, (unsigned)tx_level(st), (unsigned long)seq[0].n);
    if (!ok)
        checks_failed++;
    link_stop(3, 3);
    write_csr(PEM_CSR_LINK_TX_CFG, PEM_LINK_TX_CFG_RESET);
    return ok;
}

static void skid_stop(void)
{
    print("== Stage 13c: link stop while FIFO and skid buffer are full (/32)\n");
    for (int run = 0; run < 8; run++)
        skid_stop_once(run);
}

/* All cores in cores push as fast as they can for ms; every byte is checked */
static void skid_long(uint8_t sclk_sel, uint8_t cores, uint32_t ms)
{
    load_counter(cores);
    link_start_cb(sclk_sel, best_dly, seq_data);
    for (uint8_t c = 0; c < PEM_NUM_SM; c++)
        if (cores >> c & 1)
            write_csr((uint8_t)PEM_CSR_CORE_SM_CTRL(c), PEM_CONT_RUN);
    uint32_t start = millis();
    poll_ms(ms);
    for (uint8_t c = 0; c < PEM_NUM_SM; c++)
        if (cores >> c & 1)
            write_csr((uint8_t)PEM_CSR_CORE_SM_CTRL(c), 0);
    poll_ms(5);
    uint32_t elapsed = millis() - start;
    uint32_t lap = (MOSI_RING_SIZE * 8u) * (4u << sclk_sel) / 10u * 36u;
    bool overrun = max_poll_gap >= lap;
    int32_t hdr = read_csr(PEM_CSR_LINK_HDR_ERR);
    int32_t diag = read_csr(0x6C);
    uint32_t total = 0, errors = 0;
    bool all = true;
    for (uint8_t c = 0; c < PEM_NUM_SM; c++)
        if (cores >> c & 1) {
            total += seq[c].n;
            errors += seq[c].errors;
            all &= seq[c].n > 10000;
        }
    bool ok = errors == 0 && all && !overrun && link.parser.bad_bytes == 0 && hdr == 0;
    print("  %s /%-2u dly %u cores %X: %8lu B %4lu kB/s, sequence errors %lu, bad %lu, hdr %ld, diag %lX%s\n",
          ok ? "PASS" : "FAIL", 4u << sclk_sel, best_dly, cores, (unsigned long)total,
          (unsigned long)(total / (elapsed ? elapsed : 1)), (unsigned long)errors,
          (unsigned long)link.parser.bad_bytes, (long)hdr, (unsigned long)diag, overrun ? " POLL-OVERRUN" : "");
    if (!ok)
        checks_failed++;
    link_stop(sclk_sel, best_dly);
}

static void stage13(uint32_t ms)
{
    skid_hold();
    skid_sm_rst();
    skid_stop();
    print("== Stage 13d: cores push at full speed, every byte checked, %lu s per line\n",
          (unsigned long)(ms / 1000u));
    skid_long(2, 0x1, ms);
    skid_long(2, 0xF, ms);
    skid_long(1, 0x1, ms);
    skid_long(1, 0xF, ms);
    skid_long(0, 0x1, ms);
    skid_long(0, 0xF, ms);
}

/* ---- IMEM ---- */

/* groups of SET X, v / MOV ISR, X / PUSH from at, then JMP to itself. Returns the last address. */
static uint8_t imem_groups(uint8_t at, uint8_t groups, uint8_t salt, uint8_t *values)
{
    uint8_t a = at;
    for (uint8_t k = 0; k < groups; k++) {
        uint8_t v = (uint8_t)((k * 7u + salt) & 31u);
        values[k] = v;
        write_imem(a++, (uint16_t)(0xE020u | v));  /* SET X, v */
        write_imem(a++, 0xA0A1);                   /* MOV ISR, X */
        write_imem(a++, 0x8020);                   /* PUSH block */
    }
    write_imem(a, a);                              /* JMP a */
    return a;
}

static bool imem_run(uint8_t at, uint8_t last, const uint8_t *values, uint8_t n, const char *name)
{
    uint8_t bank = (uint8_t)PEM_CSR_CORE_SM_CTRL(0);
    write_csr((uint8_t)(bank + PEM_CORE_WRAP), (uint16_t)(0x400u | last << 5 | at));
    write_csr((uint8_t)(bank + PEM_CORE_INIT_PC), at);
    write_csr(bank, PEM_CORE_RESET);
    memset(seq, 0, sizeof seq);
    link_start_cb(2, 3, seq_data);
    write_csr(bank, PEM_CONT_RUN);
    poll_ms(10);
    bool ok = seq[0].n == n;
    for (uint8_t i = 0; i < n && ok; i++)
        ok = seq[0].buf[i] == values[i];
    print("  %s %-40s %lu B:", ok ? "PASS" : "FAIL", name, (unsigned long)seq[0].n);
    for (uint32_t i = 0; i < seq[0].n && i < 12; i++)
        print(" %02X", seq[0].buf[i]);
    print("\n");
    if (!ok)
        checks_failed++;
    link_stop(2, 3);
    return ok;
}

static void stage_imem(void)
{
    uint8_t values[10];
    print("== Stage 13g: IMEM through the programmer\n");
    chip_reset();
    uint8_t last = imem_groups(0, 10, 3, values);             /* words 0-30 */
    write_imem(31, 0xFFFF);
    imem_run(0, last, values, 10, "words 0-30 written and run");

    /* The core is running (JMP to itself): this write must be dropped */
    write_imem(0, 0xE020u | 0x1Fu);
    write_csr(PEM_CSR_CORE_SM_CTRL(0), 0);
    int32_t core = read_csr(PEM_CSR_CORE_STATUS);
    imem_run(0, last, values, 10, "write to word 0 while running: dropped");
    print("       CORE_STATUS after the dropped write 0x%04lX\n", (unsigned long)core);

    chip_reset();
    last = imem_groups(4, 9, 11, values);                     /* words 4-31 */
    imem_run(4, last, values, 9, "words 4-31 written and run");
    chip_reset();
}
