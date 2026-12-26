#include "pem_link_proto.h"

#include <string.h>

/* The header write must reach memory after the payload it announces. */
#if defined(__arm__)
#define PEM_BARRIER() __asm volatile("dmb" ::: "memory")
#else
#define PEM_BARRIER() __asm volatile("" ::: "memory")
#endif

/* ---- Length codes (section 4.4) ---- */

static const uint8_t len_by_code[PEM_LEN_CODE_MAX + 1] = {1, 2, 3, 4, 5, 6, 7, 8, 12, 16, 24, 32};

uint8_t pem_len_from_code(uint8_t code)
{
    return code <= PEM_LEN_CODE_MAX ? len_by_code[code] : 0;
}

uint8_t pem_code_for_len(uint32_t n)
{
    uint8_t code = PEM_LEN_CODE_MAX;
    while (code > 0 && len_by_code[code] > n)
        code--;
    return code;
}

/* ---- MISO ring ---- */

void pem_miso_ring_init(pem_miso_ring_t *r, volatile uint8_t *buf, uint32_t size, uint32_t guard)
{
    r->buf = buf;
    r->size = size;
    r->guard = guard;
    r->rd = 0;
    r->wr = 0;
    r->late = 0;
    for (uint32_t i = 0; i < size; i++)
        buf[i] = PEM_IDLE;
}

void pem_miso_ring_update(pem_miso_ring_t *r, uint32_t dma_index)
{
    uint32_t mask = r->size - 1;
    uint32_t moved = (dma_index - r->rd) & mask;
    uint32_t at = r->rd & mask;
    uint32_t first = moved < r->size - at ? moved : r->size - at;
    /* The DMA has passed these bytes, so plain memset is safe; the barrier orders it */
    memset((uint8_t *)r->buf + at, PEM_IDLE, first);
    memset((uint8_t *)r->buf, PEM_IDLE, moved - first);
    PEM_BARRIER();
    r->rd += moved;
}

/* ---- MOSI parser (section 4.6) ---- */

void pem_mosi_parser_init(pem_mosi_parser_t *p)
{
    memset(p, 0, sizeof *p);
}

bool pem_mosi_parser_feed(pem_mosi_parser_t *p, uint8_t byte)
{
    if (p->need > 0) {
        p->item.data[p->item.len - p->need] = byte;
        return --p->need == 0;
    }
    if (byte == PEM_IDLE)
        return false;

    uint8_t high = byte & 0xF0u;
    if ((high == PEM_ACK_BASE || high == PEM_NACK_BASE) && (byte & 0x0Cu) == 0) {
        p->item.kind = high == PEM_ACK_BASE ? PEM_ITEM_ACK : PEM_ITEM_NACK;
        p->item.sm = byte & 0x03u;
        p->item.len = 1;
    } else if ((byte & 0xC0u) == 0x80u && pem_len_from_code(byte & 0x0Fu) != 0) {
        p->item.kind = PEM_ITEM_TX;
        p->item.sm = (byte >> 4) & 0x03u;
        p->item.len = pem_len_from_code(byte & 0x0Fu);
    } else {
        p->bad_bytes++;
        return false;
    }
    p->need = p->item.len;
    return false;
}

/* ---- Link ---- */

static void ring_refresh(pem_link_t *l)
{
    if (l->dma_index)
        pem_miso_ring_update(&l->ring, l->dma_index(l->dma_ctx));
}

void pem_link_init(pem_link_t *l, volatile uint8_t *miso_buf, uint32_t miso_size, uint32_t guard,
                   uint32_t watchdog_ms)
{
    memset(l, 0, sizeof *l);
    pem_miso_ring_init(&l->ring, miso_buf, miso_size, guard);
    pem_mosi_parser_init(&l->parser);
    l->watchdog_ms = watchdog_ms;
}

size_t pem_link_write(pem_link_t *l, uint8_t sm, const uint8_t *data, size_t len)
{
    pem_sm_tx_t *s = &l->sm[sm];
    size_t n = 0;
    while (n < len && s->end - s->acked < PEM_SM_BUF_SIZE) {
        s->buf[s->end % PEM_SM_BUF_SIZE] = data[n++];
        s->end++;
    }
    return n;
}

uint32_t pem_link_pending(const pem_link_t *l, uint8_t sm)
{
    return l->sm[sm].end - l->sm[sm].acked;
}

void pem_link_inject_gap(pem_link_t *l, uint8_t sm, uint32_t n)
{
    pem_sm_tx_t *s = &l->sm[sm];
    if (n > s->end - s->next)
        n = s->end - s->next;
    s->next += n;
    if ((int32_t)(s->next - s->sent) > 0)
        s->sent = s->next;
}

static void handle_ack(pem_sm_tx_t *s, uint8_t c, uint32_t now_ms)
{
    uint32_t delta = (uint8_t)(c - (uint8_t)s->acked);
    s->acks++;
    if (delta > s->sent - s->acked) {   /* claims bytes that were never sent */
        s->bad_acks++;
        return;
    }
    if (delta == 0)
        return;
    s->acked += delta;
    /* A resend from a stale position may be behind what the SM has already pulled. */
    if ((int32_t)(s->next - s->acked) < 0)
        s->next = s->acked;
    if ((int32_t)(s->resume - s->acked) < 0)
        s->resume = s->acked;
    s->progress_ms = now_ms;
}

static void handle_nack(pem_sm_tx_t *s, uint8_t e, uint32_t now_ms)
{
    /* E counts bytes written to the FIFO and C bytes pulled from it, so E is 0..8 ahead of C;
     * the last ACK may be older, but never by more than what was sent. */
    uint32_t delta = (uint8_t)(e - (uint8_t)s->acked);
    s->nacks++;
    if (delta > s->sent - s->acked) {
        s->bad_acks++;
        return;
    }
    s->resume = s->acked + delta;
    s->next = s->resume;
    s->resends++;
    s->progress_ms = now_ms;
}

static void handle_item(pem_link_t *l, uint32_t now_ms)
{
    const pem_item_t *item = &l->parser.item;
    switch (item->kind) {
    case PEM_ITEM_ACK:
        handle_ack(&l->sm[item->sm], item->data[0], now_ms);
        break;
    case PEM_ITEM_NACK:
        handle_nack(&l->sm[item->sm], item->data[0], now_ms);
        break;
    case PEM_ITEM_TX:
        if (l->on_data)
            l->on_data(l->data_ctx, item->sm, item->data, item->len);
        break;
    }
}

void pem_link_rx_byte(pem_link_t *l, uint8_t byte, uint32_t now_ms)
{
    if (pem_mosi_parser_feed(&l->parser, byte))
        handle_item(l, now_ms);
}

void pem_link_rx(pem_link_t *l, const volatile uint8_t *data, uint32_t len, uint32_t now_ms)
{
    pem_mosi_parser_t *p = &l->parser;
    while (len > 0) {
        if (p->need == 0) {
            if (*data != PEM_IDLE)
                pem_mosi_parser_feed(p, *data);     /* first byte of an item: never completes it */
            data++;
            len--;
            continue;
        }
        uint32_t n = p->need < len ? p->need : len;
        uint8_t *to = p->item.data + p->item.len - p->need;
        for (uint32_t i = 0; i < n; i++)
            to[i] = data[i];
        data += n;
        len -= n;
        p->need = (uint8_t)(p->need - n);
        if (p->need == 0)
            handle_item(l, now_ms);
    }
}

bool pem_link_put_record(pem_link_t *l, uint8_t sm, uint8_t code, uint8_t seq,
                         const uint8_t *payload)
{
    pem_miso_ring_t *r = &l->ring;
    uint32_t mask = r->size - 1;
    uint32_t len = pem_len_from_code(code);
    uint32_t start;

    ring_refresh(l);
    start = r->wr;
    if ((int32_t)(start - (r->rd + r->guard)) < 0)
        start = r->rd + r->guard;
    /* Keep one guard free at the far end, so the record cannot reach unread bytes. */
    if (start + 2 + len + r->guard > r->rd + r->size)
        return false;

    r->buf[(start + 1) & mask] = seq;
    for (uint32_t i = 0; i < len; i++)
        r->buf[(start + 2 + i) & mask] = payload[i];
    PEM_BARRIER();

    /* If the DMA is already close to the header, take the record back: a header behind the
     * DMA would go out one lap later, in front of cleared bytes. */
    ring_refresh(l);
    if ((int32_t)(start - (r->rd + r->guard / 2)) < 0) {
        for (uint32_t i = 1; i < 2 + len; i++)
            r->buf[(start + i) & mask] = PEM_IDLE;
        r->late++;
        /* This CPU needs more lead. Without it every retry could be late too. */
        if (r->guard < r->size / 4)
            r->guard *= 2;
        return false;
    }
    r->buf[start & mask] = PEM_HDR(sm, code);
    PEM_BARRIER();
    r->wr = start + 2 + len;
    return true;
}

void pem_link_service(pem_link_t *l, uint32_t now_ms)
{
    ring_refresh(l);

    for (uint32_t n = 0; n < PEM_NUM_SM; n++) {
        uint8_t sm = (uint8_t)((l->rr + n) % PEM_NUM_SM);
        pem_sm_tx_t *s = &l->sm[sm];

        /* Recovery watchdog (section 8): no progress with bytes outstanding */
        if (s->sent == s->acked) {
            s->progress_ms = now_ms;
        } else if (now_ms - s->progress_ms >= l->watchdog_ms) {
            s->next = s->resume;
            s->watchdogs++;
            s->progress_ms = now_ms;
        }

        uint32_t in_flight = s->next - s->acked;
        uint32_t avail = s->end - s->next;
        uint32_t credit = in_flight < PEM_FIFO_DEPTH ? PEM_FIFO_DEPTH - in_flight : 0;
        uint32_t want = avail < credit ? avail : credit;
        if (want == 0)
            continue;

        uint8_t code = pem_code_for_len(want);
        uint8_t len = pem_len_from_code(code);
        uint8_t payload[PEM_MAX_PAYLOAD];
        for (uint8_t i = 0; i < len; i++)
            payload[i] = s->buf[(s->next + i) % PEM_SM_BUF_SIZE];
        if (!pem_link_put_record(l, sm, code, (uint8_t)s->next, payload))
            break;
        s->next += len;
        if ((int32_t)(s->next - s->sent) > 0)
            s->sent = s->next;
    }
    l->rr = (uint8_t)((l->rr + 1) % PEM_NUM_SM);
}
