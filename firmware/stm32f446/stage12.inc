/* ---- Stage 12: a real 10BASE-T port. Included by main.c. ----
 *
 * The Ethernet PHY of the FPGA board (KSZ9021RN) on the RGMII programs. The FPGA gets at its pins only
 * after fpga/de1soc/hps/hps_pins.tcl. The board then answers ARP, ping and UDP echo at net_host until
 * a character arrives on the console; net_test.ps1 is the other side. With chip_builds the
 * frame builder of the chip adds header, padding and FCS to the answers (command N): the MCU sends only
 * the payload, and the header again when it changes. */

#include "pem_net.h"

enum { SM_MDIO = 2, SM_TXC = 3, PHY_ADDR = 1 };

static const pem_net_host_t net_host = {{0x02, 0x50, 0x45, 0x4D, 0x00, 0x01}, {169, 254, 77, 2}};
static struct {
    uint32_t rd, last, gap;
    uint32_t good, bad, other, replies, dropped, bytes;
    uint8_t  mdio[8], mdio_got, mdio_seq;
} net;

static void net_poll(void)
{
    static bool busy;
    if (busy)
        return;
    busy = true;
    uint32_t t = cycles();
    if (t - net.last > net.gap)
        net.gap = t - net.last;
    net.last = t;
    uint32_t wr = mosi_dma_index();
    while (net.rd != wr) {
        uint32_t used;
        pem_eth_event_t ev = pem_eth_rx(&eth_rx, &mosi_ring[net.rd],
                                        (wr > net.rd ? wr : MOSI_RING_SIZE) - net.rd, &used);
        net.rd = (net.rd + used) % MOSI_RING_SIZE;
        if (ev == PEM_ETH_FRAME) {
            net.good++;
            size_t n = pem_net_reply(&net_host, eth_rx.frame, eth_rx.len);
            if (n == 0) {
                net.other++;
            } else if (eth_room()) {
                eth_send(eth_rx.frame, (uint32_t)n);
                net.replies++;
                net.bytes += (uint32_t)n;
            } else {
                net.dropped++;
            }
        } else if (ev == PEM_ETH_BAD) {
            net.bad++;
        } else if (ev == PEM_ETH_ITEM && eth_rx.parser.item.sm == SM_MDIO) {
            for (uint8_t i = 0; i < eth_rx.parser.item.len && net.mdio_got < sizeof net.mdio; i++)
                net.mdio[net.mdio_got++] = eth_rx.parser.item.data[i];
        }
    }
    eth_tx_update();
    busy = false;
}

/* One MDIO access. Returns the register for a read, 0 for a write, -1 if there is no answer */
static int32_t net_mdio(bool write, uint8_t reg, uint16_t value)
{
    uint8_t rec[10] = {PEM_HDR(SM_MDIO, 7), net.mdio_seq};
    pem_mdio_build(rec + 2, write, PHY_ADDR, reg, value);
    net.mdio_seq = (uint8_t)(net.mdio_seq + 8);
    net.mdio_got = 0;
    uint32_t start = millis();
    while (!eth_room())
        net_poll();
    eth_put(rec, sizeof rec);
    while (net.mdio_got < 8) {
        net_poll();
        if (millis() - start > 20)
            return -1;
    }
    return write ? 0 : pem_mdio_result(net.mdio);
}

/* Serve the port until a key is pressed */
static void net_serve(void)
{
    bool up = false, started = false;
    uint32_t next = millis(), changes = 0;
    print("  waiting for a link, any key ends it\n");
    while (console_getc() < 0) {
        net_poll();
        if ((int32_t)(millis() - next) < 0)
            continue;
        next = millis() + 200;
        int32_t bmsr = net_mdio(false, 1, 0);
        bool now = bmsr >= 0 && (bmsr & 0x24) == 0x24;      /* negotiated, link up */
        if (now == up)
            continue;
        up = now;
        changes++;
        if (up && !started) {
            write_csr((uint8_t)PEM_CSR_CORE_SM_CTRL(SM_RMII_RX), PEM_CONT_RUN);
            started = true;
        }
        if (up) {
            int32_t partner = net_mdio(false, 5, 0), control = net_mdio(false, 31, 0);
            print("  link up: partner %04lX, PHY control %04lX\n", (unsigned long)partner, (unsigned long)control);
        } else {
            print("  link down\n");
        }
    }
    int32_t hdr = read_csr(PEM_CSR_LINK_HDR_ERR);
    uint32_t link_bad = 0;
    for (uint8_t s = 0; s < PEM_NUM_SM; s++)
        link_bad |= (uint32_t)read_csr((uint8_t)PEM_CSR_LINK_SM_STATUS(s));
    bool overrun = net.gap >= MOSI_RING_SIZE * 8u * 4u / 10u * 36u;
    bool ok = up && net.replies > 0 && !net.bad && !net.dropped && !eth_tx.late && !overrun && hdr == 0 &&
              link_bad == 0 && eth_rx.parser.bad_bytes == 0;
    if (!ok)
        checks_failed++;
    print("  %s %lu frames in, %lu answered (%lu kB), %lu not for us, %lu bad FCS, %lu dropped, %lu link change(s)\n",
          ok ? "PASS" : "FAIL", (unsigned long)net.good, (unsigned long)net.replies, (unsigned long)(net.bytes / 1000u),
          (unsigned long)net.other, (unsigned long)net.bad, (unsigned long)net.dropped, (unsigned long)changes);
    if (eth_tx.chip_builds)
        print("       header stored on the chip %lu time(s), the other frames sent as payload only\n",
              (unsigned long)eth_tx.hdr_loads);
    if (!ok)
        print("       late %lu, overrun %d, hdr %ld, link %lX, bad bytes %lu\n", (unsigned long)eth_tx.late, overrun,
              (long)hdr, (unsigned long)link_bad, (unsigned long)eth_rx.parser.bad_bytes);
}

static void stage12(bool chip_builds)
{
    print("== Stage 12: 10BASE-T through the PHY of the FPGA board, RGMII%s\n",
          chip_builds ? ", frames built on the chip" : "");
    spim_release();
    chip_reset();
    uint8_t at = pem_program_load(&pem_prog_rgmii_txc, SM_TXC, 0, write_imem, write_csr);
    at = pem_program_load(&pem_prog_rgmii_tx, SM_RMII_TX, at, write_imem, write_csr);
    at = pem_program_load(&pem_prog_rgmii_rx, SM_RMII_RX, at, write_imem, write_csr);
    at = pem_program_load(&pem_prog_rgmii_mdio, SM_MDIO, at, write_imem, write_csr);
    /* PHY 15 and 16 high, from pins 7 and 6 of the RX core, connect the PHY in the FPGA wrapper */
    write_csr((uint8_t)(PEM_CSR_CORE_SM_CTRL(SM_RMII_RX) + PEM_CORE_PIN_OUT), 0xC0);
    write_csr((uint8_t)(PEM_CSR_CORE_SM_CTRL(SM_RMII_RX) + PEM_CORE_PIN_DIR), 0xC0);
    write_csr(PEM_CSR_PHY_MAP(15), PEM_PHY_MAP_VALUE(SM_RMII_RX, 7));
    write_csr(PEM_CSR_PHY_MAP(16), PEM_PHY_MAP_VALUE(SM_RMII_RX, 6));
    for (uint8_t s = 0; s < PEM_NUM_SM; s++)
        write_csr((uint8_t)PEM_CSR_LINK_SM_CFG(s), 0);      /* no ACKs */
    write_csr(PEM_CSR_LINK_TX_CFG, PEM_ETH_TX_CFG);
    write_csr((uint8_t)PEM_CSR_CORE_SM_CTRL(SM_TXC), PEM_CONT_RUN);
    write_csr((uint8_t)PEM_CSR_CORE_SM_CTRL(SM_RMII_TX), PEM_CONT_RUN);
    write_csr((uint8_t)PEM_CSR_CORE_SM_CTRL(SM_MDIO), PEM_CONT_RUN);
    int32_t core = read_csr(PEM_CSR_CORE_STATUS), gmt = read_csr(PEM_CSR_GMT_STATUS);
    if (!check(at != 0 && core >= 0 && !(core & PEM_CORE_STATUS_ERROR) && gmt == 0, "programs loaded, pins mapped",
               (uint32_t)gmt, 0))
        return;

    memset((uint8_t *)miso_ring, PEM_IDLE, MISO_RING_SIZE);
    memset(&eth_tx, 0, sizeof eth_tx);
    memset(&net, 0, sizeof net);
    eth_tx.wr = ETH_GUARD;
    eth_tx.chip_builds = chip_builds;
    write_csr(PEM_ETH_CFG_ADDR, chip_builds ? PEM_ETH_CFG(SM_RMII_TX) : 0);
    pem_eth_rx_init(&eth_rx, SM_RMII_RX);
    spi_start();
    write_csr(PEM_CSR_LINK_CTRL, PEM_ETH_LINK_CTRL);
    net.last = cycles();
    idle_poll = net_poll;       /* print() and write_csr() keep the port served */

    int32_t id1 = net_mdio(false, 2, 0), id2 = net_mdio(false, 3, 0);
    bool found = check(id1 == 0x0022, "PHY ID, register 2", (uint32_t)id1, 0x0022);
    found &= check(id2 >= 0 && (id2 & 0xFFF0) == 0x1610, "PHY ID, register 3", (uint32_t)id2, 0x1611);
    if (found) {
        /* Offer only 10BASE-T full duplex: the RX program cannot follow a faster RXC */
        net_mdio(true, 9, 0x0000);
        net_mdio(true, 4, 0x0041);
        net_mdio(true, 0, 0x1200);
        int32_t offer = net_mdio(false, 4, 0);
        if (check(offer == 0x0041, "only 10BASE-T full duplex offered", (uint32_t)offer, 0x0041))
            net_serve();
    } else {
        print("  Has fpga/de1soc/hps/hps_pins.tcl been run since the FPGA board was powered up?\n");
    }
    idle_poll = NULL;
    write_csr(PEM_CSR_LINK_CTRL, PEM_ETH_LINK_CTRL & ~PEM_LINK_EN);
    write_csr(PEM_ETH_CFG_ADDR, 0);
    eth_tx.chip_builds = false;
    spi_stop();
    chip_reset();
}
