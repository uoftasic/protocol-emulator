/* ---- Stage 7: 10 Mbit/s Ethernet frames over the RMII programs. Included by main.c. ----
 *
 * There is no RMII PHY: the FPGA wrapper loops TXD and TX_EN back to RXD and CRS_DV
 * (SW[2:0] down). Every frame goes MCU -> link -> RMII TX -> RMII RX -> link -> MCU, in both
 * directions at once and back to back, which is the full load of a full-duplex port. */

enum { SM_RMII_TX = 0, SM_RMII_RX = 1 };

#define ETH_GUARD 256u          /* MISO bytes the DMA may send while a frame is copied */

static pem_eth_rx_t eth_rx;
static uint8_t eth_pattern[PEM_ETH_MAX_FRAME + 64u];
static struct {
    uint32_t wr, rd;            /* free-running positions in the MISO ring */
    uint8_t  seq;
    uint32_t late;              /* the DMA passed the start of a frame before it was complete */
    uint32_t starved;           /* the ring ran empty between two frames */
    bool     chip_builds;       /* the frame builder of the chip adds header, padding and FCS (ETH_CFG) */
    uint8_t  hdr[PEM_ETH_HDR_LEN];  /* the header stored on the chip */
    uint32_t hdr_loads;
} eth_tx;

static void eth_tx_update(void)
{
    uint32_t n = (miso_dma_index(NULL) - eth_tx.rd) % MISO_RING_SIZE;
    while (n) {                 /* sent once: the rest of the ring is idle bytes */
        uint32_t at = eth_tx.rd % MISO_RING_SIZE, m = MISO_RING_SIZE - at;
        if (m > n)
            m = n;
        memset((uint8_t *)&miso_ring[at], PEM_IDLE, m);
        eth_tx.rd += m;
        n -= m;
    }
}

static bool eth_room(void)
{
    eth_tx_update();
    return (int32_t)(eth_tx.wr - eth_tx.rd) + (int32_t)(PEM_ETH_MAX_STREAM + ETH_GUARD) <= (int32_t)MISO_RING_SIZE;
}

/* Link bytes into the MISO ring. Only after eth_room() */
static void eth_put(const uint8_t *stream, uint32_t n)
{
    eth_tx_update();
    if ((int32_t)(eth_tx.wr - eth_tx.rd) < (int32_t)ETH_GUARD) {
        eth_tx.starved++;
        eth_tx.wr = eth_tx.rd + ETH_GUARD;
    }
    uint32_t at = eth_tx.wr % MISO_RING_SIZE, first = MISO_RING_SIZE - at;
    if (first > n)
        first = n;
    memcpy((uint8_t *)&miso_ring[at] + 1, stream + 1, first - 1);
    memcpy((uint8_t *)miso_ring, stream + first, n - first);
    __sync_synchronize();
    miso_ring[at] = stream[0];  /* the first header goes in last */
    __sync_synchronize();
    eth_tx_update();
    if ((int32_t)(eth_tx.wr - eth_tx.rd) <= 0)
        eth_tx.late++;
    eth_tx.wr += n;
}

/* Only after eth_room() */
static void eth_send(const uint8_t *frame, uint32_t len)
{
    static uint8_t stream[PEM_ETH_MAX_STREAM];
    size_t n = 0;
    if (!eth_tx.chip_builds) {
        n = pem_eth_build_tx(stream, SM_RMII_TX, &eth_tx.seq, frame, len);
    } else {
        if (eth_tx.hdr_loads == 0 || memcmp(eth_tx.hdr, frame, PEM_ETH_HDR_LEN) != 0) {
            memcpy(eth_tx.hdr, frame, PEM_ETH_HDR_LEN);
            eth_tx.hdr_loads++;
            n = pem_eth_build_header(stream, SM_RMII_TX, &eth_tx.seq, eth_tx.hdr);
        }
        n += pem_eth_build_payload(stream + n, SM_RMII_TX, &eth_tx.seq, frame + PEM_ETH_HDR_LEN,
                                   len - PEM_ETH_HDR_LEN, true);
    }
    eth_put(stream, (uint32_t)n);
}

/* size 0: 60 to 1514 bytes, mixed */
static uint32_t eth_frame_len(uint32_t size, uint32_t i)
{
    return size ? size : PEM_ETH_MIN_FRAME + ((i + 1u) * 0x9E3779B1u >> 16) % (PEM_ETH_MAX_FRAME - PEM_ETH_MIN_FRAME + 1u);
}

/* half: run the CPU at 90 MHz, to see how much of it is left at 180 */
static void eth_run(uint32_t size, uint32_t ms, bool half)
{
    chip_reset();
    board_cpu_half(half);
    uint8_t at = pem_program_load(&pem_prog_rmii_tx, SM_RMII_TX, 0, write_imem, write_csr);
    at = pem_program_load(&pem_prog_rmii_rx, SM_RMII_RX, at, write_imem, write_csr);
    write_csr(PEM_CSR_LINK_SM_CFG(SM_RMII_TX), 0);      /* no ACKs */
    write_csr(PEM_CSR_LINK_SM_CFG(SM_RMII_RX), 0);
    write_csr(PEM_CSR_LINK_TX_CFG, PEM_ETH_TX_CFG);
    write_csr((uint8_t)PEM_CSR_CORE_SM_CTRL(SM_RMII_RX), PEM_CONT_RUN);
    write_csr((uint8_t)PEM_CSR_CORE_SM_CTRL(SM_RMII_TX), PEM_CONT_RUN);
    int32_t core = read_csr(PEM_CSR_CORE_STATUS), gmt = read_csr(PEM_CSR_GMT_STATUS);

    memset((uint8_t *)miso_ring, PEM_IDLE, MISO_RING_SIZE);
    memset(&eth_tx, 0, sizeof eth_tx);
    eth_tx.wr = ETH_GUARD;
    pem_eth_rx_init(&eth_rx, SM_RMII_RX);
    spi_start();
    uint32_t rd = 0;
    write_csr(PEM_CSR_LINK_CTRL, PEM_ETH_LINK_CTRL);

    uint32_t sent = 0, good = 0, wrong = 0, bad = 0, next = 0, gap = 0;
    uint64_t wire_bytes = 0;
    static uint8_t frame[PEM_ETH_MAX_FRAME] = {0xFF, 0xFF, 0xFF, 0xFF, 0xFF, 0xFF, 2, 0, 0, 0, 0, 1, 0x88, 0xB5};
    uint32_t start = millis(), last = cycles(), last_rx = start, elapsed = 0;
    while (millis() - start < ms || (next < sent && millis() - last_rx < 10)) {
        uint32_t t0 = cycles();
        if (t0 - last > gap)
            gap = t0 - last;
        last = t0;
        uint32_t wr = mosi_dma_index();
        while (rd != wr) {
            uint32_t used;
            pem_eth_event_t ev = pem_eth_rx(&eth_rx, &mosi_ring[rd], (wr > rd ? wr : MOSI_RING_SIZE) - rd, &used);
            rd = (rd + used) % MOSI_RING_SIZE;
            if (ev == PEM_ETH_FRAME) {
                uint32_t i;
                memcpy(&i, eth_rx.frame + 14, 4);
                uint32_t len = eth_frame_len(size, i);
                if (i == next && eth_rx.len == len && memcmp(eth_rx.frame, frame, 14) == 0 &&
                    memcmp(eth_rx.frame + 18, eth_pattern + i % 64, len - 18) == 0) {
                    good++;
                    wire_bytes += len + 4 + 8 + 12;     /* with FCS, preamble and gap */
                } else {
                    wrong++;
                }
                next = i + 1;
                last_rx = millis();
                elapsed = last_rx - start;
            } else if (ev != PEM_ETH_NONE) {
                bad++;
            }
        }
        if (eth_room() && millis() - start < ms) {
            uint32_t len = eth_frame_len(size, sent);
            memcpy(frame + 14, &sent, 4);
            memcpy(frame + 18, eth_pattern + sent % 64, len - 18);
            eth_send(frame, len);
            sent++;
        }
    }
    int32_t hdr = read_csr(PEM_CSR_LINK_HDR_ERR);
    uint32_t link_bad = (uint32_t)read_csr(PEM_CSR_LINK_SM_STATUS(SM_RMII_TX)) |
                        (uint32_t)read_csr(PEM_CSR_LINK_SM_STATUS(SM_RMII_RX));
    write_csr(PEM_CSR_LINK_CTRL, PEM_ETH_LINK_CTRL & ~PEM_LINK_EN);
    spi_stop();
    board_cpu_half(false);

    bool overrun = gap >= MOSI_RING_SIZE * 8u * 4u / 10u * (half ? 18u : 36u);
    bool ok = core >= 0 && !(core & PEM_CORE_STATUS_ERROR) && gmt == 0 && good == sent && good > 100 &&
              !wrong && !bad && !eth_tx.late && !overrun && hdr == 0 && link_bad == 0 && eth_rx.parser.bad_bytes == 0;
    if (!ok)
        checks_failed++;
    char name[16] = "60-1514 B";
    if (size)
        snprintf(name, sizeof name, "%lu B", (unsigned long)size);
    print("  %s %-9s %6lu sent, %6lu good, %lu wrong, %lu bad FCS, line %lu%% used, starved %lu%s\n",
          ok ? "PASS" : "FAIL", name, (unsigned long)sent, (unsigned long)good, (unsigned long)wrong,
          (unsigned long)bad, (unsigned long)(wire_bytes * 8u / 100u / (elapsed ? elapsed : 1)),
          (unsigned long)eth_tx.starved, half ? ", CPU at 90 MHz" : "");
    if (!ok)
        print("       late %lu, overrun %d, hdr %ld, link %lX, core %lX, gmt %lX, bad bytes %lu\n",
              (unsigned long)eth_tx.late, overrun, (long)hdr, (unsigned long)link_bad, (unsigned long)core,
              (unsigned long)gmt, (unsigned long)eth_rx.parser.bad_bytes);
}

static void stage7(uint32_t ms)
{
    print("== Stage 7: RMII loopback at 10 Mbit/s, full duplex, %lu s per line\n", (unsigned long)(ms / 1000u));
    for (uint32_t i = 0; i < sizeof eth_pattern; i++)
        eth_pattern[i] = pattern(5, i);
    for (int half = 0; half < 2; half++) {
        eth_run(PEM_ETH_MAX_FRAME, ms, half);
        eth_run(PEM_ETH_MIN_FRAME, ms, half);
        eth_run(0, ms, half);
    }
}
