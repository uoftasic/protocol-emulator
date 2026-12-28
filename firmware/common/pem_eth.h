/*
 * 10 Mbit/s Ethernet over RMII, MCU side: frames <-> link bytes, and MDIO. Plain C99.
 *
 * The cores do the bit timing (pem_prog_rmii_tx, pem_prog_rmii_rx, pem_prog_mdio); this file
 * does the frame check sequence, padding and framing. It needs the link in mode 1 at SCLK /4
 * with ACKs off (PEM_ETH_LINK_CTRL, PEM_ETH_TX_CFG, ack_every = 0).
 */
#ifndef PEM_ETH_H
#define PEM_ETH_H

#include "pem_link_proto.h"

/* Frame sizes without the 4-byte frame check sequence */
#define PEM_ETH_MIN_FRAME   60u
#define PEM_ETH_MAX_FRAME   1514u
/* Largest result of pem_eth_build_tx: 1520 bytes in records of up to 32 */
#define PEM_ETH_MAX_STREAM  1640u

#define PEM_ETH_LINK_CTRL   0x0033u     /* link_en, mode 1, SCLK /4, miso_dly 3 */
#define PEM_ETH_TX_CFG      0x0044u     /* tx_batch 4, tx_age 4 */

uint32_t pem_eth_crc32(const uint8_t *data, size_t len);

/* Build the MISO bytes that make the TX program send one frame (destination address to
 * payload). Short frames are padded; the FCS is added. *seq is the stream position of the SM
 * and is advanced. Returns the number of bytes, or 0 if the frame is too long.
 * Copy all of it into the MISO ring, the first byte last: a gap would corrupt the frame. */
size_t pem_eth_build_tx(uint8_t *out, uint8_t sm, uint8_t *seq, const uint8_t *frame, size_t len);

/* ---- Frames built on the chip ----
 * With the frame builder on (ETH_CFG, CSR 0x6D) the chip adds the byte count, the stored header,
 * the padding and the FCS itself; the TX programs are the same. The MCU sends a 2-byte prefix
 * and the payload. Copy each result into the MISO ring as above, the first byte last. */
#define PEM_ETH_CFG_ADDR    0x6Du
#define PEM_ETH_CFG(sm)     ((uint16_t)(1u | (sm) << 1))    /* builder on, on this SM */
#define PEM_ETH_HDR_LEN     14u
#define PEM_ETH_MAX_PAYLOAD 1500u                           /* with the stored header */
#define PEM_ETH_PRE_HDR     0x8000u                         /* prefix flags */
#define PEM_ETH_PRE_LOAD    0x4000u

/* Store destination, source and EtherType on the chip, for the frames sent with header. */
size_t pem_eth_build_header(uint8_t *out, uint8_t sm, uint8_t *seq, const uint8_t header[PEM_ETH_HDR_LEN]);
/* One frame. With with_header, the payload goes behind the stored header (len up to 1500);
 * without, it is the whole frame from the destination address on (len up to 1514). Returns
 * the number of bytes, or 0 if the frame is too long. */
size_t pem_eth_build_payload(uint8_t *out, uint8_t sm, uint8_t *seq, const uint8_t *payload, size_t len,
                             bool with_header);

/* ---- Receive ----
 * The RX program sends only frame bytes. The end of a frame is seen as a run of idle MOSI
 * bytes, which cannot occur inside a frame. */
#define PEM_ETH_GAP         6u

typedef enum {
    PEM_ETH_NONE,
    PEM_ETH_FRAME,      /* frame[0..len-1] is a good frame, valid until the next call */
    PEM_ETH_BAD,        /* a frame was dropped: FCS or length */
    PEM_ETH_ITEM        /* parser.item holds an item of another SM */
} pem_eth_event_t;

typedef struct {
    pem_mosi_parser_t parser;
    uint8_t  sm;
    uint8_t  idle;
    uint16_t got;           /* bytes received, may exceed the buffer */
    uint16_t len;
    uint8_t  frame[PEM_ETH_MAX_FRAME + 4u + 1u];    /* FCS, and one byte of dribble */
} pem_eth_rx_t;

void pem_eth_rx_init(pem_eth_rx_t *rx, uint8_t sm);
pem_eth_event_t pem_eth_rx_byte(pem_eth_rx_t *rx, uint8_t byte);
/* The same for a block, and faster. Stops after the first event; *used is the number of bytes
 * taken, so call it again with the rest. */
pem_eth_event_t pem_eth_rx(pem_eth_rx_t *rx, const volatile uint8_t *data, uint32_t len, uint32_t *used);

/* ---- MDIO ----
 * One access is 8 link bytes out and 8 back, and takes 205 us. For a read, value is ignored.
 * Wait for the reply before the next access: its bytes would block the link, and with it TX. */
void pem_mdio_build(uint8_t out[8], bool write, uint8_t phy, uint8_t reg, uint16_t value);
/* Value from the 8 bytes a read returned, or -1 if no PHY answered. */
int32_t pem_mdio_result(const uint8_t in[8]);

#endif
