/* ---- Stage 11: the UART programs at other baud rates. Included by main.c. ----
 * Both directions at once, random data back to back, against USART2 of this MCU with DMA. SM 3
 * drives PHY 17, which keeps this traffic away from the programmer on the same wire. */

enum { SM_PINS = 3, UART_BLOCK = 256 };

/* brr: baud rate divider of the MCU, 45 MHz / baud. It may differ from baud, to test the tolerance. */
static void baud_run(uint32_t baud, uint32_t brr, uint32_t ms)
{
    static uint8_t block[2][UART_BLOCK];
    chip_reset();
    pem_program_t tx = pem_prog_uart_tx, rxp = pem_prog_uart_rx;
    tx.clkdiv = rxp.clkdiv = PEM_UART_CLKDIV(baud);
    uint8_t at = pem_program_load(&tx, SM_UART_TX, 0, write_imem, write_csr);
    at = pem_program_load(&rxp, SM_UART_RX, at, write_imem, write_csr);
    at = pem_program_load(&pem_prog_pins_out, SM_PINS, at, write_imem, write_csr);
    int32_t core = read_csr(PEM_CSR_CORE_STATUS), gmt = read_csr(PEM_CSR_GMT_STATUS);
    memset(chan, 0, sizeof chan);
    link_start(0, 3);
    link.on_data = chan_data;
    write_csr((uint8_t)PEM_CSR_CORE_SM_CTRL(SM_UART_TX), PEM_CONT_RUN);
    write_csr((uint8_t)PEM_CSR_CORE_SM_CTRL(SM_UART_RX), PEM_CONT_RUN);
    write_csr((uint8_t)PEM_CSR_CORE_SM_CTRL(SM_PINS), PEM_CONT_RUN);
    uint8_t level = 0x80;
    pem_link_write(&link, SM_PINS, &level, 1);
    for (uint32_t start = millis(); millis() - start < 4;)  /* the RX program has heard the programmer */
        link_poll();
    chan[SM_UART_RX].rd = chan[SM_UART_RX].wr;
    chip_uart_fast(brr);

    uint32_t down_queued = 0, down_got = 0, down_err = 0, up_sent = 0, up_got = 0, up_err = 0, rd = 0;
    uint32_t start = millis(), last = start, next = 0;
    uint32_t bad_at = UINT32_MAX, bad_ms = 0;
    uint8_t bad_got = 0, bad_want = 0;
    bool filled = false;
    while (millis() - start < ms || ((down_got < down_queued || up_got < up_sent) && millis() - last < 100)) {
        if (millis() - start < ms) {
            if (pem_link_pending(&link, SM_UART_TX) < 32) {
                uint8_t v[16];
                for (uint32_t i = 0; i < sizeof v; i++)
                    v[i] = pattern(8, down_queued + i);
                down_queued += pem_link_write(&link, SM_UART_TX, v, sizeof v);
            }
            if (!filled)
                for (uint32_t i = 0; i < UART_BLOCK; i++)
                    block[next][i] = pattern(9, up_sent + i);
            filled = true;
            if (chip_uart_send(block[next], UART_BLOCK)) {
                up_sent += UART_BLOCK;
                next ^= 1u;
                filled = false;
            }
        }
        link_poll();
        for (uint32_t wr = chip_uart_index(); rd != wr; rd = (rd + 1) % UART_RING_SIZE, last = millis()) {
            uint8_t want = pattern(8, down_got);
            if (uart_ring[rd] != want && bad_at == UINT32_MAX) {
                bad_at = down_got;
                bad_got = uart_ring[rd];
                bad_want = want;
                bad_ms = millis() - start;
            }
            down_err += uart_ring[rd] != want;
            down_got++;
        }
        for (; chan[SM_UART_RX].rd != chan[SM_UART_RX].wr; last = millis())
            up_err += chan[SM_UART_RX].buf[chan[SM_UART_RX].rd++ % CHAN_SIZE] != pattern(9, up_got++);
    }
    chip_uart_normal();
    level = 0;                          /* the programmer listens again */
    pem_link_write(&link, SM_PINS, &level, 1);
    for (uint32_t t = millis(); millis() - t < 2;)
        link_poll();
    uint32_t trouble = link.parser.bad_bytes;
    for (int s = 0; s < (int)PEM_NUM_SM; s++)
        trouble += link.sm[s].nacks + link.sm[s].watchdogs + link.sm[s].bad_acks;
    int32_t hdr = read_csr(PEM_CSR_LINK_HDR_ERR);
    link_stop(0, 3);

    /* The wire carries baud / 10 bytes per second. At least 90 % of that must have gone up. */
    bool ok = down_got == down_queued && up_got == up_sent && !down_err && !up_err && !trouble && hdr == 0 &&
              gmt == 0 && core >= 0 && !(core & PEM_CORE_STATUS_ERROR) && down_got > 100 &&
              (uint64_t)up_got * 10000u >= (uint64_t)baud * ms * 9u / 10u;
    int32_t off = (int32_t)(450000000000ll / ((int64_t)baud * brr)) - 10000;
    print("  %s %7lu baud, MCU %+ld.%02ld %%: link to wire %7lu B, %lu wrong; wire to link %7lu B, %lu wrong\n",
          ok ? "PASS" : (checks_failed++, "FAIL"), (unsigned long)baud, (long)(off / 100),
          (long)((off < 0 ? -off : off) % 100), (unsigned long)down_got,
          (unsigned long)(down_err + down_queued - down_got), (unsigned long)up_got,
          (unsigned long)(up_err + up_sent - up_got));
    if (bad_at != UINT32_MAX)
        print("       first wrong byte to the wire: #%lu at %lu ms, got %02X want %02X (prev %02X next %02X)\n",
              (unsigned long)bad_at, (unsigned long)bad_ms, bad_got, bad_want,
              bad_at ? pattern(8, bad_at - 1) : 0, pattern(8, bad_at + 1));
    if (!ok)
        print("       queued %lu, sent %lu, link %lu, hdr %ld, core %lX, gmt %lX\n", (unsigned long)down_queued,
              (unsigned long)up_sent, (unsigned long)trouble, (long)hdr, (unsigned long)core, (unsigned long)gmt);
}

static void stage11(uint32_t ms)
{
    static const uint32_t bauds[] = {9600, 19200, 38400, 57600, 115200, 230400, 460800, 921600,
                                     1000000, 1500000, 2500000};
    print("== Stage 11: UART at other rates, both ways at once, %lu s per line\n", (unsigned long)(ms / 1000u));
    for (unsigned i = 0; i < sizeof bauds / sizeof bauds[0]; i++)
        baud_run(bauds[i], (45000000u + bauds[i] / 2) / bauds[i], ms);
    baud_run(115200, 380, ms);          /* the MCU is 2.8 % fast, then 2.8 % slow */
    baud_run(115200, 402, ms);
}