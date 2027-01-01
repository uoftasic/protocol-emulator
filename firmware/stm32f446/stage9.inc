/* ---- Stage 9: a core as SPI master, with SPI4 of this MCU as the external slave. ----
 * Included by main.c. Uses the four wires of stage 8 the other way round: PHY 15 of the chip tells
 * the FPGA wrapper to drive them. Frames of 1 to 64 bytes, and every 16th of 193 to 256. A test pattern in both directions. */

enum { SM_MASTER = 0, REPLY_LEN = 1009 };       /* the slave repeats a pattern of REPLY_LEN bytes */

/* Put stream bytes into the MISO ring as records. Check for room first. */
static void ring_put(uint8_t sm, uint32_t *pos, const uint8_t *data, uint32_t len)
{
    if ((int32_t)(eth_tx.wr - eth_tx.rd) < (int32_t)ETH_GUARD)
        eth_tx.wr = eth_tx.rd + ETH_GUARD;
    while (len) {
        uint8_t code = pem_code_for_len(len), n = pem_len_from_code(code);
        for (uint32_t i = 0; i < n; i++)
            miso_ring[(eth_tx.wr + 2 + i) % MISO_RING_SIZE] = data[i];
        miso_ring[(eth_tx.wr + 1) % MISO_RING_SIZE] = (uint8_t)*pos;
        __sync_synchronize();
        miso_ring[eth_tx.wr % MISO_RING_SIZE] = PEM_HDR(sm, code);
        eth_tx.wr += n + 2u;
        *pos += n;
        data += n;
        len -= n;
    }
}

static uint32_t master_frame_len(uint32_t i)
{
    return (i % 16 == 15 ? 193u : 1u) + ((i + 1u) * 0x9E3779B1u >> 26);
}

static bool master_run(uint8_t mode, uint8_t div, uint32_t ms)
{
    static uint8_t reply[REPLY_LEN];
    for (uint32_t i = 0; i < REPLY_LEN; i++)
        reply[i] = pattern(3, i);

    spim_release();
    chip_reset();
    pem_program_t prog = pem_prog_spi_master[mode];
    prog.clkdiv = (uint16_t)(div << 4);
    pem_program_load(&prog, SM_MASTER, 0, write_imem, write_csr);
    /* PHY 15 high, from pin 7 of core 3, which stays halted */
    write_csr((uint8_t)(PEM_CSR_CORE_SM_CTRL(3) + PEM_CORE_PIN_OUT), 0x80);
    write_csr((uint8_t)(PEM_CSR_CORE_SM_CTRL(3) + PEM_CORE_PIN_DIR), 0x80);
    write_csr(PEM_CSR_PHY_MAP(15), PEM_PHY_MAP_VALUE(3, 7));
    write_csr(PEM_CSR_LINK_SM_CFG(SM_MASTER), 0);       /* mode 1, no ACKs, as in stage 7 */
    write_csr(PEM_CSR_LINK_TX_CFG, PEM_ETH_TX_CFG);
    int32_t core = read_csr(PEM_CSR_CORE_STATUS), gmt = read_csr(PEM_CSR_GMT_STATUS);
    spis_start(mode, reply, REPLY_LEN);                 /* SCLK is at its idle level now */

    static pem_mosi_parser_t parser;
    uint32_t pos = 0, sent = 0, frames = 0;             /* put into the ring */
    uint32_t seen = 0, wrong_out = 0, seen_frames = 0, wrong_frames = 0, end = 0;   /* at the slave */
    uint32_t got = 0, wrong_in = 0, gap = 0;            /* back over the link */
    memset((uint8_t *)miso_ring, PEM_IDLE, MISO_RING_SIZE);
    memset(&eth_tx, 0, sizeof eth_tx);
    pem_mosi_parser_init(&parser);
    spi_start();
    write_csr(PEM_CSR_LINK_CTRL, PEM_ETH_LINK_CTRL);
    write_csr((uint8_t)PEM_CSR_CORE_SM_CTRL(SM_MASTER), PEM_CONT_RUN);

    uint32_t rd = mosi_dma_index(), srd = 0, start = millis(), last = cycles(), last_got = start;
    while (millis() - start < ms || (got < sent && millis() - last_got < 10)) {
        uint32_t now = cycles();
        if (now - last > gap)
            gap = now - last;
        last = now;
        eth_tx_update();
        if (millis() - start < ms && (int32_t)(eth_tx.wr - eth_tx.rd) + 320 + (int32_t)ETH_GUARD <= (int32_t)MISO_RING_SIZE) {
            uint8_t frame[257];
            uint32_t len = master_frame_len(frames++);
            frame[0] = (uint8_t)(len - 1u);
            for (uint32_t i = 0; i < len; i++)
                frame[1 + i] = pattern(4, sent + i);
            ring_put(SM_MASTER, &pos, frame, len + 1u);
            sent += len;
        }
        for (uint32_t swr = spis_index(); srd != swr; srd = (srd + 1) % SPIS_RING_SIZE)
            wrong_out += spis_ring[srd] != pattern(4, seen++);
        for (uint32_t n = spis_frames(); seen_frames != n; seen_frames++) {
            end += master_frame_len(seen_frames);
            wrong_frames += spis_frame_end(seen_frames) != end % SPIS_RING_SIZE;
        }
        for (uint32_t wr = mosi_dma_index(); rd != wr; rd = (rd + 1) % MOSI_RING_SIZE) {
            uint8_t b = mosi_ring[rd];
            if ((parser.need == 0 && b == PEM_IDLE) || !pem_mosi_parser_feed(&parser, b) ||
                parser.item.kind != PEM_ITEM_TX)
                continue;
            for (uint32_t i = 0; i < parser.item.len; i++, got++)
                wrong_in += parser.item.data[i] != reply[got % REPLY_LEN];
            last_got = millis();
        }
    }
    delay_us(100);
    seen_frames = spis_frames();
    seen += (spis_index() - srd) % SPIS_RING_SIZE;
    int32_t hdr = read_csr(PEM_CSR_LINK_HDR_ERR);
    write_csr(PEM_CSR_LINK_CTRL, PEM_ETH_LINK_CTRL & ~PEM_LINK_EN);
    spi_stop();
    spim_release();
    chip_reset();                               /* the FPGA lets go of the wires */

    /* Neither ring may lap: 2048 bytes at 4.17 Mbit/s take 3.9 ms, 4096 at 12.5 Mbit/s 2.6 ms */
    bool overrun = gap >= SYSCLK_HZ / 1000u * 2u;
    bool ok = sent > 1000 && seen == sent && got == sent && seen_frames == frames && !wrong_out && !wrong_in &&
              !wrong_frames && !parser.bad_bytes && !overrun && hdr == 0 && gmt == 0 && core >= 0 &&
              !(core & PEM_CORE_STATUS_ERROR);
    uint32_t khz = CHIP_CLK_HZ / 12000u / div;
    print("  %s mode %d %lu.%02lu MHz: %7lu B in %6lu frames, wrong: %lu to slave, %lu from it, %lu frames\n",
          ok ? "PASS" : "FAIL", mode, (unsigned long)(khz / 1000), (unsigned long)(khz % 1000 / 10),
          (unsigned long)sent, (unsigned long)frames, (unsigned long)wrong_out, (unsigned long)wrong_in,
          (unsigned long)wrong_frames);
    if (!ok)
        print("       slave got %lu B in %lu frames, back %lu B, core %lX, gmt %lX, hdr %lX, bad %lu%s\n",
              (unsigned long)seen, (unsigned long)seen_frames, (unsigned long)got, (unsigned long)core,
              (unsigned long)gmt, (unsigned long)hdr, (unsigned long)parser.bad_bytes, overrun ? " OVERRUN" : "");
    return ok;
}

static void stage9(uint32_t ms)
{
    print("== Stage 9: SPI master, full duplex, %lu s per line\n", (unsigned long)(ms / 1000u));
    for (uint8_t mode = 0; mode < 4; mode++)
        for (uint8_t div = 1; div <= 2; div++)
            if (!master_run(mode, div, ms))
                checks_failed++;
}