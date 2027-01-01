/* ---- Stage 8: a core as SPI slave, with SPI4 of this MCU as the external master. ----
 * Included by main.c. Needs the four extra wires in fpga/de1soc/README.md and SW[5:3] down.
 *
 * The master and the chip run from different crystals. Both directions carry a test pattern at
 * the same time, in frames of 1 to 32 bytes. */

enum { SM_SLAVE = 0, SLAVE_CS = 4 };    /* SLAVE_CS: the program that checks CS_N, mode 0 */

/* Follow each master output through the chip back to MISO, with the other two at the opposite
 * level, so a swapped wire is found too. */
static bool slave_wires(void)
{
    static const uint8_t vio[3] = {2, 1, 3};
    bool ok = true;
    for (int w = 0; w < 3; w++) {
        const uint16_t words[] = {(uint16_t)(0xE0A0u | vio[w]), 0xA000};    /* SET IN_BASE; MOV PINS, PINS */
        const pem_program_t follow = {
            .name = "follow", .words = words, .len = 2, .wrap_to = 1, .clkdiv = 0x0010, .pin_dir = 1,
            .num_pins = 4, .pins = {{9, 0}, {4, 1}, {3, 2}, {5, 3}},
        };
        chip_reset();
        pem_program_load(&follow, SM_SLAVE, 0, write_imem, write_csr);
        write_csr((uint8_t)PEM_CSR_CORE_SM_CTRL(SM_SLAVE), PEM_CONT_RUN);
        uint32_t wrong = 0;
        for (uint32_t i = 0; i < 100; i++) {
            spim_wires(i & 1 ? 1u << w : 7u ^ 1u << w);
            delay_us(5);
            wrong += spim_miso() != (i & 1);
        }
        ok &= check(wrong == 0, w == 0 ? "wires SCLK and MISO, wrong levels" : w == 1 ? "wires MOSI and MISO, wrong levels"
                                       : "wires CS_N and MISO, wrong levels", wrong, 0);
    }
    spim_wires(4);
    return ok;
}

/* Keep the reply records ahead of the DMA */
static void slave_feed(uint32_t *pos)
{
    enum { PAYLOAD = 16 };
    eth_tx_update();
    while ((int32_t)(eth_tx.wr - eth_tx.rd) + (int32_t)(PAYLOAD + 2 + ETH_GUARD) <= (int32_t)MISO_RING_SIZE) {
        for (uint32_t i = 0; i < PAYLOAD; i++)
            miso_ring[(eth_tx.wr + 2 + i) % MISO_RING_SIZE] = pattern(1, *pos + i);
        miso_ring[(eth_tx.wr + 1) % MISO_RING_SIZE] = (uint8_t)*pos;
        miso_ring[eth_tx.wr % MISO_RING_SIZE] = PEM_HDR(SM_SLAVE, pem_code_for_len(PAYLOAD));
        eth_tx.wr += PAYLOAD + 2;
        *pos += PAYLOAD;
    }
}

/* Returns true if every byte arrived in both directions. */
static bool slave_run(int prog, uint32_t mhz, uint8_t br, uint32_t ms)
{
    bool cs = prog == SLAVE_CS;
    board_sysclk(mhz);
    chip_reset();
    spim_start(cs ? 0 : (uint8_t)prog, br);     /* SCLK idles at its level before the core starts */
    pem_program_load(cs ? &pem_prog_spi_slave_cs : &pem_prog_spi_slave[prog], SM_SLAVE, 0, write_imem, write_csr);
    write_csr(PEM_CSR_LINK_SM_CFG(SM_SLAVE), 0);        /* mode 1, no ACKs, as in stage 7 */
    write_csr(PEM_CSR_LINK_TX_CFG, PEM_ETH_TX_CFG);
    write_csr((uint8_t)PEM_CSR_CORE_SM_CTRL(SM_SLAVE), PEM_CONT_RUN);
    int32_t core = read_csr(PEM_CSR_CORE_STATUS), gmt = read_csr(PEM_CSR_GMT_STATUS);

    static uint8_t tx[32], in[32];
    static pem_mosi_parser_t parser;
    uint32_t fed = 0, rd = 0, sent = 0, got = 0, wrong_out = 0, wrong_in = 0, frame = 0, len = 0, gap = 0;
    memset((uint8_t *)miso_ring, PEM_IDLE, MISO_RING_SIZE);
    memset(&eth_tx, 0, sizeof eth_tx);
    eth_tx.wr = ETH_GUARD;
    pem_mosi_parser_init(&parser);
    spi_start();
    slave_feed(&fed);                           /* needs the DMA position of this run */
    write_csr(PEM_CSR_LINK_CTRL, PEM_ETH_LINK_CTRL);
    delay_us(1000);                             /* the first replies reach the core */

    enum { IDLE, FRAME, OTHER } state = IDLE;
    uint32_t start = millis(), last = cycles();
    rd = mosi_dma_index();
    while (state != IDLE || millis() - start < ms + 2) {
        uint32_t now = cycles();
        if (now - last > gap)
            gap = now - last;
        last = now;
        slave_feed(&fed);
        for (uint32_t wr = mosi_dma_index(); rd != wr; rd = (rd + 1) % MOSI_RING_SIZE) {
            uint8_t b = mosi_ring[rd];
            if ((parser.need == 0 && b == PEM_IDLE) || !pem_mosi_parser_feed(&parser, b) ||
                parser.item.kind != PEM_ITEM_TX)
                continue;
            for (uint32_t i = 0; i < parser.item.len; i++, got++)
                wrong_in += parser.item.data[i] != pattern(0, got);
        }
        if (state == IDLE && millis() - start < ms) {
            len = 1 + ((frame++ + 1u) * 0x9E3779B1u >> 27);
            for (uint32_t i = 0; i < len; i++)
                tx[i] = pattern(0, sent + i);
            spim_select(true);
            spim_transfer(tx, in, len);
            state = FRAME;
        } else if (state == FRAME && !spim_busy()) {
            spim_select(false);
            for (uint32_t i = 0; i < len; i++)
                wrong_out += in[i] != pattern(1, sent + i);
            sent += len;
            state = IDLE;
            if (cs) {                           /* clocks for another device: must be ignored */
                spim_transfer(tx, in, 1 + frame % 3);
                state = OTHER;
            }
        } else if (state == OTHER && !spim_busy()) {
            state = IDLE;
        }
    }
    int32_t hdr = read_csr(PEM_CSR_LINK_HDR_ERR);
    write_csr(PEM_CSR_LINK_CTRL, PEM_ETH_LINK_CTRL & ~PEM_LINK_EN);
    spi_stop();
    board_sysclk(SYSCLK_HZ / 1000000u);

    bool overrun = gap >= MOSI_RING_SIZE * 8u * 4u / 50u * mhz;
    bool ok = sent > 1000 && got == sent && !wrong_out && !wrong_in && !parser.bad_bytes && !overrun && hdr == 0 &&
              gmt == 0 && core >= 0 && !(core & PEM_CORE_STATUS_ERROR);
    uint32_t khz = mhz * 1000u >> (br + 2);
    print("  %s mode %d%s %lu.%02lu MHz: %7lu B each way, wrong %lu to master, %lu from it, lost %ld%s\n",
          ok ? "PASS" : "FAIL", cs ? 0 : prog, cs ? " CS_N" : "     ", (unsigned long)(khz / 1000),
          (unsigned long)(khz % 1000 / 10), (unsigned long)sent, (unsigned long)wrong_out, (unsigned long)wrong_in,
          (long)(sent - got), overrun ? " POLL-OVERRUN" : "");
    if (core < 0 || (core & PEM_CORE_STATUS_ERROR) || gmt || hdr || parser.bad_bytes)
        print("       core %lX, gmt %lX, hdr %lX, bad bytes %lu\n", (unsigned long)core, (unsigned long)gmt,
              (unsigned long)hdr, (unsigned long)parser.bad_bytes);
    return ok;
}

/* Where the SPI slave stops working now, below the 4.00 MHz of stage 8b: every mode, 1 s */
static void stage8_low(void)
{
    static const uint8_t mhz[] = {96, 104, 108, 112, 116, 120, 124, 128};
    if (!slave_wires()) {   /* also sets up the CS_N pin of the MCU */
        spim_release();
        return;
    }
    print("== Stage 8d: SPI slave, lower rates, every mode, 1 s per line\n");
    for (unsigned i = 0; i < sizeof mhz; i++)
        for (int prog = 0; prog <= SLAVE_CS; prog++)
            slave_run(prog, mhz[i], 3, 1000);
    spim_release();
    board_sysclk(180);
}

/* The CS_N program at several MCU clocks and dividers: is a failure tied to the SCLK rate or
 * to the MCU clock? */
static void stage8_cs(void)
{
    static const struct { uint8_t mhz, br; } r[] = {{180, 4}, {160, 4}, {140, 4}, {128, 4}, {120, 4},
                                                  {96, 4}, {96, 5}, {180, 5}, {134, 3}, {128, 3}, {124, 3}};
    if (!slave_wires()) {   /* also sets up the CS_N pin of the MCU */
        spim_release();
        return;
    }
    print("== Stage 8e: SPI slave with CS_N, MCU clock x divider, 1 s per line\n");
    for (unsigned i = 0; i < sizeof r / sizeof r[0]; i++) {
        print("       MCU %u MHz, divider %u:\n", r[i].mhz, 4u << r[i].br);
        slave_run(SLAVE_CS, r[i].mhz, r[i].br, 1000);
    }
    spim_release();
    board_sysclk(180);
}

static void stage8(uint32_t ms)
{
    print("== Stage 8a: SPI slave, wires\n");
    if (!slave_wires()) {
        spim_release();
        return;
    }
    print("== Stage 8b: SPI slave, full duplex, %lu s per line\n", (unsigned long)(ms / 1000u));
    for (int prog = 0; prog <= SLAVE_CS; prog++) {
        if (!slave_run(prog, 180, 4, ms))       /* 2.81 MHz */
            checks_failed++;
        if (!slave_run(prog, 128, 3, ms))       /* 4.00 MHz */
            checks_failed++;
    }
    /* A FAIL here is a result, not a failed check */
    static const uint8_t mhz[] = {134, 140, 146, 152, 160, 180};
    print("== Stage 8c: SPI slave, how fast\n");
    for (unsigned i = 0; i < sizeof mhz; i++) {
        slave_run(0, mhz[i], 3, 1000);
        slave_run(SLAVE_CS, mhz[i], 3, 1000);
    }
    spim_release();
}