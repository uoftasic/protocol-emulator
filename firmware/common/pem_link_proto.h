/*
 * PEm link protocol layer, MCU side. Plain C99, no HAL and no hardware access.
 *
 * Specification: docs/pem-link_documentation.md (sections 4.4-4.7 and 8).
 * The constants must stay identical to test/test.py, the reference MCU model.
 *
 * Direction names follow the document: RX = MCU -> PEm (MISO), TX = PEm -> MCU (MOSI).
 */
#ifndef PEM_LINK_PROTO_H
#define PEM_LINK_PROTO_H

#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>

#ifdef __cplusplus
extern "C" {
#endif

/* ---- UART programmer (L2-programmer/L2_PROGRAMMER.md) ----
 * Every packet is CMD, ADDR, DATA_HI, DATA_LO and gets a 4-byte reply. */
#define PEM_CMD_PING        0xA5u   /* reply A5 addr 50 45 */
#define PEM_CMD_CSR_READ    0xC0u   /* reply C0 addr hi lo */
#define PEM_CMD_CSR_WRITE   0xC1u   /* reply is an echo */
#define PEM_CMD_IMEM_WRITE  0x11u   /* reply is an echo */
#define PEM_CMD_IMEM_READ   0x10u   /* NACKed: the engine has no IMEM read port */
#define PEM_CMD_NACK        0xEEu   /* reply EE addr 00 cmd */
#define PEM_CMD_UNKNOWN     0x7Fu   /* not a command: NACKed */

/* ---- CSR addresses and values ---- */
#define PEM_CSR_CAPABILITIES    0x00u
#define PEM_CAPABILITIES        0x0F13u
#define PEM_CSR_CORE_CTRL       0x01u   /* [0] soft reset strobe */
#define PEM_CSR_CORE_STATUS     0x02u
#define PEM_CORE_STATUS_HALTED  0x0001u
#define PEM_CORE_STATUS_ERROR   0x0004u /* sticky, write 1 to clear */
#define PEM_CSR_CORE_SM_CTRL(c) (0x20u + 0x10u * (c))
#define PEM_CONT_RUN            0x0002u
#define PEM_CORE_RESET          0x0004u
/* Offsets in a core's CSR bank, from SM_CTRL */
#define PEM_CORE_WRAP           0x3u
#define PEM_CORE_SHIFT_CTRL     0x4u
#define PEM_CORE_SHIFT_THRESH   0x5u
#define PEM_CORE_CLKDIV         0x6u
#define PEM_CORE_Y              0x8u
#define PEM_CORE_INIT_PC        0xCu
#define PEM_CORE_PIN_CTRL       0xDu
#define PEM_CORE_PIN_OUT        0xEu
#define PEM_CORE_PIN_DIR        0xFu
#define PEM_CSR_GMT_STATUS      0x07u   /* [0] busy, [4:1] errors */
#define PEM_CSR_PHY_MAP(p)      (0x08u + (p))
#define PEM_PHY_MAP_VALUE(core, vio) ((uint16_t)(0x20u | (core) << 3 | (vio)))
#define PEM_CSR_CORE0_WRAP      0x23u
#define PEM_WRAP_MASK           0x07FFu

#define PEM_CSR_LINK_CTRL       0x60u
#define PEM_CSR_LINK_TX_CFG     0x61u
#define PEM_CSR_LINK_HDR_ERR    0x62u
#define PEM_CSR_LINK_SM_RST     0x63u
#define PEM_CSR_LINK_SM_CFG(s)  (0x64u + (s))
#define PEM_CSR_LINK_SM_STATUS(s) (0x68u + (s))
#define PEM_CSR_LINK_RESERVED   0x6Du
#define PEM_LINK_CTRL_RESET     0x0020u
#define PEM_LINK_TX_CFG_RESET   0x0104u
#define PEM_LINK_SM_CFG_RESET   0x2004u

#define PEM_LINK_EN             0x0001u
#define PEM_LINK_CTRL_VALUE(sclk_sel, miso_dly, en) \
    ((uint16_t)((((miso_dly) & 3u) << 4) | (((sclk_sel) & 3u) << 2) | ((en) ? PEM_LINK_EN : 0u)))

/* ---- Link byte stream ---- */
#define PEM_NUM_SM          4u
#define PEM_FIFO_DEPTH      8u      /* also the in-flight limit per SM (section 8) */
#define PEM_IDLE            0x00u
#define PEM_HDR(sm, code)   ((uint8_t)(0x80u | ((sm) << 4) | (code)))
#define PEM_ACK_BASE        0xD0u
#define PEM_NACK_BASE       0xE0u
#define PEM_LEN_CODE_MAX    11u     /* 12-15 are reserved */
#define PEM_MAX_PAYLOAD     32u

/* Payload bytes for a length code, or 0 for a reserved code. */
uint8_t pem_len_from_code(uint8_t code);
/* Largest length code whose payload is <= n. n must be at least 1. */
uint8_t pem_code_for_len(uint32_t n);

/* ---- MISO ring: the buffer a circular DMA copies to the SPI slave ----
 *
 * Positions are free-running 32-bit byte counts; the buffer index is position % size.
 * Every byte that is not part of a record is 0x00 (idle). Consumed bytes are cleared, so
 * a record is sent once. */
typedef struct {
    volatile uint8_t *buf;
    uint32_t size;          /* power of two */
    uint32_t guard;         /* records start at least this far ahead of the DMA; doubled, up
                             * to a quarter of the ring, whenever a record was late */
    uint32_t rd;            /* bytes the DMA has taken, as of the last update */
    uint32_t wr;            /* end of the last record */
    uint32_t late;          /* records given up because the DMA caught up */
} pem_miso_ring_t;

/* Current DMA index (0..size-1), read from the hardware. */
typedef uint32_t (*pem_dma_index_fn)(void *ctx);

void pem_miso_ring_init(pem_miso_ring_t *r, volatile uint8_t *buf, uint32_t size, uint32_t guard);
/* Advance rd to the DMA index and clear what was consumed. Call more than once per lap. */
void pem_miso_ring_update(pem_miso_ring_t *r, uint32_t dma_index);

/* ---- MOSI parser ---- */
typedef enum { PEM_ITEM_ACK, PEM_ITEM_NACK, PEM_ITEM_TX } pem_item_kind_t;

typedef struct {
    pem_item_kind_t kind;
    uint8_t sm;
    uint8_t len;                    /* TX: payload bytes. ACK/NACK: 1 */
    uint8_t data[PEM_MAX_PAYLOAD];  /* TX: payload. ACK: C. NACK: E */
} pem_item_t;

typedef struct {
    pem_item_t item;
    uint8_t need;                   /* bytes still missing from the current item */
    uint32_t bad_bytes;             /* not idle, not a valid first byte: misalignment */
} pem_mosi_parser_t;

void pem_mosi_parser_init(pem_mosi_parser_t *p);
/* Feed one byte. Returns true when p->item holds a complete item. */
bool pem_mosi_parser_feed(pem_mosi_parser_t *p, uint8_t byte);

/* ---- Per-SM sender with credit, NACK resend and watchdog ----
 *
 * Positions are 32-bit stream positions; the wire carries them modulo 256. */
#define PEM_SM_BUF_SIZE     64u     /* power of two, at least PEM_FIFO_DEPTH */

typedef struct {
    uint8_t  buf[PEM_SM_BUF_SIZE];  /* bytes from acked to end */
    uint32_t acked;                 /* C: bytes the SM has pulled */
    uint32_t next;                  /* next byte to send */
    uint32_t sent;                  /* highest position ever sent, exclusive */
    uint32_t end;                   /* end of the queued data */
    uint32_t resume;                /* where a watchdog resend starts: last NACK's E */
    uint32_t progress_ms;           /* time of the last progress or resend */
    /* counters */
    uint32_t acks, nacks, resends, watchdogs;
    uint32_t bad_acks;              /* ACK/NACK for bytes never sent: the two sides are out of
                                     * step, and only sm_rst or a link restart recovers */
} pem_sm_tx_t;

typedef void (*pem_rx_data_fn)(void *ctx, uint8_t sm, const uint8_t *data, uint8_t len);

typedef struct {
    pem_miso_ring_t   ring;
    pem_mosi_parser_t parser;
    pem_sm_tx_t       sm[PEM_NUM_SM];
    uint8_t           rr;           /* round-robin start */
    uint32_t          watchdog_ms;
    pem_dma_index_fn  dma_index;    /* MISO DMA position */
    void             *dma_ctx;
    pem_rx_data_fn    on_data;      /* TX record payload received from the PEm */
    void             *data_ctx;
} pem_link_t;

/* Reset everything to the state right after link start (E = C = 0). */
void pem_link_init(pem_link_t *l, volatile uint8_t *miso_buf, uint32_t miso_size, uint32_t guard,
                   uint32_t watchdog_ms);

/* Queue bytes for an SM. Returns how many were accepted. */
size_t pem_link_write(pem_link_t *l, uint8_t sm, const uint8_t *data, size_t len);
/* Bytes queued or in flight that the SM has not pulled yet. */
uint32_t pem_link_pending(const pem_link_t *l, uint8_t sm);
/* Test aid: skip n stream positions, as if those bytes were lost on the wire. The chip
 * answers with a NACK and the bytes are resent. */
void pem_link_inject_gap(pem_link_t *l, uint8_t sm, uint32_t n);

/* Handle one received MOSI byte. */
void pem_link_rx_byte(pem_link_t *l, uint8_t byte, uint32_t now_ms);
/* Handle a block of received MOSI bytes. Same result as byte by byte, but faster. */
void pem_link_rx(pem_link_t *l, const volatile uint8_t *data, uint32_t len, uint32_t now_ms);
/* Clear consumed ring bytes, run the watchdog and place every record credit allows. */
void pem_link_service(pem_link_t *l, uint32_t now_ms);

/* Write one record into the ring: SEQ and payload first, header last. Returns false if there
 * is no room or the DMA came too close; nothing is sent in that case. */
bool pem_link_put_record(pem_link_t *l, uint8_t sm, uint8_t code, uint8_t seq,
                         const uint8_t *payload);

#ifdef __cplusplus
}
#endif

#endif
