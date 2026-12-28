#include "pem_eth.h"

#include <string.h>

/* Four bytes per step. The tables are built on first use, in RAM: flash is slower. */
uint32_t pem_eth_crc32(const uint8_t *data, size_t len)
{
    static uint32_t table[4][256];
    if (table[0][1] == 0) {
        for (uint32_t i = 0; i < 256; i++) {
            uint32_t c = i;
            for (int k = 0; k < 8; k++)
                c = c >> 1 ^ (c & 1u ? 0xEDB88320u : 0u);
            table[0][i] = c;
        }
        for (uint32_t i = 0; i < 256; i++)
            for (int k = 1; k < 4; k++)
                table[k][i] = table[k - 1][i] >> 8 ^ table[0][table[k - 1][i] & 0xFFu];
    }
    uint32_t crc = 0xFFFFFFFFu;
    for (; len >= 4; len -= 4, data += 4) {
        uint32_t w;
        memcpy(&w, data, 4);    /* little-endian */
        crc ^= w;
        crc = table[3][crc & 0xFFu] ^ table[2][crc >> 8 & 0xFFu] ^ table[1][crc >> 16 & 0xFFu] ^
              table[0][crc >> 24];
    }
    for (; len; len--)
        crc = crc >> 8 ^ table[0][(crc ^ *data++) & 0xFFu];
    return ~crc;
}

/* Two head bytes, then body, then tail, in records of up to 32 bytes for SM sm */
static size_t put_records(uint8_t *out, uint8_t sm, uint8_t *seq, const uint8_t head[2],
                          const uint8_t *body, size_t body_len, const uint8_t *tail, size_t tail_len)
{
    size_t total = 2 + body_len + tail_len, n = 0, left = 0;
    for (size_t pos = 0; pos < total; pos++, left--) {
        if (left == 0) {
            uint8_t code = pem_code_for_len((uint32_t)(total - pos));
            left = pem_len_from_code(code);
            out[n++] = PEM_HDR(sm, code);
            out[n++] = (uint8_t)(*seq + pos);
        }
        out[n++] = pos < 2 ? head[pos] : pos - 2 < body_len ? body[pos - 2] : tail[pos - 2 - body_len];
    }
    *seq = (uint8_t)(*seq + total);
    return n;
}

size_t pem_eth_build_tx(uint8_t *out, uint8_t sm, uint8_t *seq, const uint8_t *frame, size_t len)
{
    if (len > PEM_ETH_MAX_FRAME)
        return 0;
    uint8_t tail[PEM_ETH_MIN_FRAME + 4u];   /* a short frame with its padding, or just the FCS */
    size_t body = len, tail_len = 0;
    uint32_t crc;
    if (len < PEM_ETH_MIN_FRAME) {
        memcpy(tail, frame, len);
        memset(tail + len, 0, PEM_ETH_MIN_FRAME - len);
        body = 0;
        tail_len = PEM_ETH_MIN_FRAME;
        crc = pem_eth_crc32(tail, tail_len);
    } else {
        crc = pem_eth_crc32(frame, len);
    }
    for (int i = 0; i < 4; i++)
        tail[tail_len++] = (uint8_t)(crc >> 8 * i);

    /* The program reads the byte count minus 1 first, low byte first */
    size_t count = body + tail_len;
    uint8_t head[2] = {(uint8_t)(count - 1), (uint8_t)((count - 1) >> 8)};
    return put_records(out, sm, seq, head, frame, body, tail, tail_len);
}

size_t pem_eth_build_header(uint8_t *out, uint8_t sm, uint8_t *seq, const uint8_t header[PEM_ETH_HDR_LEN])
{
    uint8_t head[2] = {0, PEM_ETH_PRE_LOAD >> 8};
    return put_records(out, sm, seq, head, header, PEM_ETH_HDR_LEN, NULL, 0);
}

size_t pem_eth_build_payload(uint8_t *out, uint8_t sm, uint8_t *seq, const uint8_t *payload, size_t len,
                             bool with_header)
{
    if (len > (with_header ? PEM_ETH_MAX_PAYLOAD : PEM_ETH_MAX_FRAME))
        return 0;
    uint16_t prefix = (uint16_t)(len | (with_header ? PEM_ETH_PRE_HDR : 0u));
    uint8_t head[2] = {(uint8_t)prefix, (uint8_t)(prefix >> 8)};
    return put_records(out, sm, seq, head, payload, len, NULL, 0);
}

void pem_eth_rx_init(pem_eth_rx_t *rx, uint8_t sm)
{
    memset(rx, 0, sizeof *rx);
    pem_mosi_parser_init(&rx->parser);
    rx->sm = sm;
}

pem_eth_event_t pem_eth_rx_byte(pem_eth_rx_t *rx, uint8_t byte)
{
    if (rx->parser.need == 0 && byte == PEM_IDLE) {
        if (rx->idle < PEM_ETH_GAP && ++rx->idle == PEM_ETH_GAP && rx->got > 0) {
            uint16_t got = rx->got;
            rx->got = 0;
            /* The CRC over a frame with its FCS is a constant. A 10BASE-T receiver may add a few
             * dribble bits after the frame, which arrive as one more byte. */
            if (got > sizeof rx->frame)
                return PEM_ETH_BAD;
            if (pem_eth_crc32(rx->frame, got) != 0x2144DF1Cu && pem_eth_crc32(rx->frame, --got) != 0x2144DF1Cu)
                return PEM_ETH_BAD;
            if (got < PEM_ETH_MIN_FRAME + 4u)
                return PEM_ETH_BAD;
            rx->len = (uint16_t)(got - 4u);
            return PEM_ETH_FRAME;
        }
        return PEM_ETH_NONE;
    }
    if (!pem_mosi_parser_feed(&rx->parser, byte))
        return PEM_ETH_NONE;
    const pem_item_t *item = &rx->parser.item;
    if (item->kind != PEM_ITEM_TX || item->sm != rx->sm)
        return PEM_ETH_ITEM;
    for (uint8_t i = 0; i < item->len; i++) {
        if (rx->got < sizeof rx->frame)
            rx->frame[rx->got] = item->data[i];
        if (rx->got < UINT16_MAX)
            rx->got++;
    }
    rx->idle = 0;
    return PEM_ETH_NONE;
}

pem_eth_event_t pem_eth_rx(pem_eth_rx_t *rx, const volatile uint8_t *data, uint32_t len, uint32_t *used)
{
    uint32_t pos = 0;
    pem_eth_event_t event = PEM_ETH_NONE;
    pem_mosi_parser_t *p = &rx->parser;
    while (pos < len && event == PEM_ETH_NONE) {
        /* A whole payload of this SM that fits is copied at once */
        if (p->need > 0 && p->need == p->item.len && p->need <= len - pos && p->item.kind == PEM_ITEM_TX &&
            p->item.sm == rx->sm && rx->got + p->need <= sizeof rx->frame) {
            for (uint8_t *to = rx->frame + rx->got, *end = to + p->need; to < end;)
                *to++ = data[pos++];
            rx->got = (uint16_t)(rx->got + p->need);
            rx->idle = 0;
            p->need = 0;
        } else {
            event = pem_eth_rx_byte(rx, data[pos++]);
        }
    }
    *used = pos;
    return event;
}

/* The MDIO program pulls the line low for a 1 bit, so everything is inverted */
void pem_mdio_build(uint8_t out[8], bool write, uint8_t phy, uint8_t reg, uint16_t value)
{
    /* start 01, opcode, PHY, register, turnaround 10 (released for a read) */
    uint16_t head = (uint16_t)(0x4000u | (write ? 0x1002u : 0x2003u) | (phy & 31u) << 7 | (reg & 31u) << 2);
    if (!write)
        value = 0xFFFFu;
    memset(out, 0, 4);          /* preamble: 32 ones */
    out[4] = (uint8_t)~(head >> 8);
    out[5] = (uint8_t)~head;
    out[6] = (uint8_t)~(value >> 8);
    out[7] = (uint8_t)~value;
}

int32_t pem_mdio_result(const uint8_t in[8])
{
    return in[5] & 1u ? -1 : in[6] << 8 | in[7];
}
