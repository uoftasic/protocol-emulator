/*
 * PC unit test for pem_link_proto.c.
 *
 *   gcc -std=gnu99 -Wall -Wextra -O2 -o build/test_proto pem_link_proto.c test_pem_link_proto.c
 *
 * A byte-level model of the PEm side (docs/pem-link_documentation.md sections 4.5-4.7,
 * mode 0) runs an echo program on every SM. The library talks to it through a simulated
 * circular DMA ring, as on the STM32. The model is written from the document, not from the
 * library, so the two check each other.
 */
#include "pem_link_proto.h"

#include <stdio.h>
#include <stdlib.h>
#include <string.h>

static int failures;
#define CHECK(cond, ...)                                              \
    do {                                                              \
        if (!(cond)) {                                                \
            printf("FAIL %s:%d: ", __func__, __LINE__);               \
            printf(__VA_ARGS__);                                      \
            printf("\n");                                             \
            failures++;                                               \
        }                                                             \
    } while (0)

/* ---- PEm model ---- */

enum { WAIT_HDR, WAIT_SEQ, PAYLOAD };

typedef struct {
    uint8_t fifo[8];
    int level;
    uint8_t e, c, last_ack;
    bool nack_sent, nack_pend;
    uint32_t ack_timer;
    uint8_t out[8];     /* TX FIFO */
    int out_level;
} model_sm_t;

typedef struct {
    model_sm_t sm[4];
    int state, cur, left;
    bool accept;
    uint32_t hdr_err, nacks;
    uint8_t mosi[64];   /* rest of the item being sent */
    int mosi_len, mosi_pos;
    int rr;
    int stall_pct;      /* chance that an SM does not pull in a byte time */
} model_t;

static void model_miso(model_t *m, uint8_t b)
{
    model_sm_t *s = &m->sm[m->cur];
    switch (m->state) {
    case WAIT_HDR:
        if ((b & 0xC0) == 0x80 && (b & 0x0F) <= 11) {
            static const int len[12] = {1, 2, 3, 4, 5, 6, 7, 8, 12, 16, 24, 32};
            m->cur = (b >> 4) & 3;
            m->left = len[b & 0x0F];
            m->state = WAIT_SEQ;
        } else if (b != 0) {
            m->hdr_err++;
        }
        break;
    case WAIT_SEQ: {
        uint8_t diff = (uint8_t)(b - s->e);
        m->accept = diff == 0;
        if (diff >= 1 && diff <= 127 && !s->nack_sent)
            s->nack_sent = s->nack_pend = true;
        m->state = PAYLOAD;
        break;
    }
    case PAYLOAD:
        if (m->accept) {
            if (s->level == 8) {
                m->accept = false;
                if (!s->nack_sent)
                    s->nack_sent = s->nack_pend = true;
            } else {
                s->fifo[s->level++] = b;
                s->e++;
                s->nack_sent = false;
            }
        }
        if (--m->left == 0)
            m->state = WAIT_HDR;
        break;
    }
}

/* Echo program: PULL blocks on an empty FIFO, PUSH blocks on a full one. */
static void model_cores(model_t *m)
{
    for (int i = 0; i < 4; i++) {
        model_sm_t *s = &m->sm[i];
        while (s->level > 0 && s->out_level < 8 && rand() % 100 >= m->stall_pct) {
            s->out[s->out_level++] = s->fifo[0];
            memmove(s->fifo, s->fifo + 1, (size_t)--s->level);
            s->c++;
        }
    }
}

static uint8_t model_mosi(model_t *m)
{
    for (int i = 0; i < 4; i++)
        m->sm[i].ack_timer++;
    if (m->mosi_pos < m->mosi_len)
        return m->mosi[m->mosi_pos++];

    m->mosi_len = m->mosi_pos = 0;
    for (int i = 0; i < 4; i++) {
        model_sm_t *s = &m->sm[i];
        if (s->nack_pend) {
            s->nack_pend = false;
            m->nacks++;
            m->mosi[m->mosi_len++] = (uint8_t)(0xE0 + i);
            m->mosi[m->mosi_len++] = s->e;
            return m->mosi[m->mosi_pos++];
        }
    }
    for (int i = 0; i < 4; i++) {
        model_sm_t *s = &m->sm[i];
        uint8_t d = (uint8_t)(s->c - s->last_ack);
        if (d >= 4 || (d > 0 && s->ack_timer >= 32)) {
            s->last_ack = s->c;
            s->ack_timer = 0;
            m->mosi[m->mosi_len++] = (uint8_t)(0xD0 + i);
            m->mosi[m->mosi_len++] = s->c;
            return m->mosi[m->mosi_pos++];
        }
    }
    for (int n = 0; n < 4; n++) {
        int i = (m->rr + n) % 4;
        model_sm_t *s = &m->sm[i];
        if (s->out_level > 0) {
            m->mosi[m->mosi_len++] = (uint8_t)(0x80 | (i << 4) | (s->out_level - 1));
            memcpy(m->mosi + m->mosi_len, s->out, (size_t)s->out_level);
            m->mosi_len += s->out_level;
            s->out_level = 0;
            m->rr = (i + 1) % 4;
            return m->mosi[m->mosi_pos++];
        }
    }
    return 0x00;
}

/* ---- Bench: ring, DMA pointer and loss injection ---- */

#define RING 256u

typedef struct {
    pem_link_t link;
    model_t model;
    volatile uint8_t ring[RING];
    uint32_t dma;           /* free-running */
    uint8_t *got[4];
    size_t got_len[4], got_max;
    int corrupt_ppm;        /* chance that a MISO byte arrives as 0x00 */
    uint32_t race;          /* DMA bytes that pass between two index reads */
    uint8_t rx[64];         /* MOSI bytes waiting for pem_link_rx() */
    uint32_t rx_len, block; /* block size, 0 = byte by byte */
} bench_t;

static uint32_t bench_dma_index(void *ctx)
{
    bench_t *b = ctx;
    /* With race set, the DMA runs on while a record is being written. */
    for (uint32_t i = 0; i < b->race; i++)
        model_miso(&b->model, b->ring[b->dma++ % RING]);
    return b->dma % RING;
}

static void bench_on_data(void *ctx, uint8_t sm, const uint8_t *data, uint8_t len)
{
    bench_t *b = ctx;
    for (int i = 0; i < len; i++)
        if (b->got_len[sm] < b->got_max)
            b->got[sm][b->got_len[sm]++] = data[i];
}

static bench_t *bench_new(size_t max)
{
    bench_t *b = calloc(1, sizeof *b);
    pem_link_init(&b->link, b->ring, RING, 8, 20);
    b->link.dma_index = bench_dma_index;
    b->link.dma_ctx = b;
    b->link.on_data = bench_on_data;
    b->link.data_ctx = b;
    b->got_max = max;
    for (int i = 0; i < 4; i++)
        b->got[i] = malloc(max + 1);
    return b;
}

static void bench_free(bench_t *b)
{
    for (int i = 0; i < 4; i++)
        free(b->got[i]);
    free(b);
}

/* One SPI byte in each direction. 1000 bytes count as 1 ms. */
static void bench_byte(bench_t *b, uint32_t t)
{
    uint8_t in = b->ring[b->dma % RING];
    b->dma++;
    if (b->corrupt_ppm && rand() % 1000000 < b->corrupt_ppm)
        in = 0x00;
    uint8_t out = model_mosi(&b->model);
    model_miso(&b->model, in);
    model_cores(&b->model);
    if (b->block == 0) {
        pem_link_rx_byte(&b->link, out, t / 1000);
        return;
    }
    b->rx[b->rx_len++] = out;
    if (b->rx_len == b->block) {
        pem_link_rx(&b->link, b->rx, b->rx_len, t / 1000);
        b->rx_len = 0;
    }
}

/* Send len bytes on every SM in sms and wait for the echo. */
static void run_echo(bench_t *b, unsigned sms, size_t len, int service_every, uint32_t max_bytes)
{
    uint8_t *src[4];
    size_t queued[4] = {0};
    for (int i = 0; i < 4; i++) {
        src[i] = malloc(len + 1);
        for (size_t k = 0; k < len; k++)
            src[i][k] = (uint8_t)rand();
    }
    bool done = false;
    uint32_t t;
    for (t = 0; t < max_bytes && !done; t++) {
        bench_byte(b, t);
        if (t % (uint32_t)service_every == 0) {
            done = true;
            for (int i = 0; i < 4; i++) {
                if (!(sms >> i & 1))
                    continue;
                queued[i] += pem_link_write(&b->link, (uint8_t)i, src[i] + queued[i], len - queued[i]);
                if (b->got_len[i] < len || pem_link_pending(&b->link, (uint8_t)i) > 0)
                    done = false;
            }
            pem_link_service(&b->link, t / 1000);
            for (int i = 0; i < 4; i++) {
                pem_sm_tx_t *s = &b->link.sm[i];
                CHECK(s->next - s->acked <= PEM_FIFO_DEPTH, "SM%d in flight %u", i,
                      (unsigned)(s->next - s->acked));
            }
        }
    }
    CHECK(done, "echo did not finish in %u byte times", (unsigned)max_bytes);
    for (int i = 0; i < 4; i++) {
        if (sms >> i & 1)
            CHECK(b->got_len[i] == len && memcmp(b->got[i], src[i], len) == 0,
                  "SM%d echo wrong (%u of %u bytes)", i, (unsigned)b->got_len[i], (unsigned)len);
        free(src[i]);
    }
}

/* ---- Tests ---- */

static void test_length_codes(void)
{
    static const uint8_t want[] = {1, 2, 3, 4, 5, 6, 7, 8, 12, 16, 24, 32};
    for (uint8_t c = 0; c < 12; c++)
        CHECK(pem_len_from_code(c) == want[c], "code %u", c);
    for (uint8_t c = 12; c < 16; c++)
        CHECK(pem_len_from_code(c) == 0, "code %u is reserved", c);
    CHECK(pem_code_for_len(1) == 0 && pem_code_for_len(8) == 7 && pem_code_for_len(11) == 7 &&
              pem_code_for_len(12) == 8 && pem_code_for_len(31) == 10 && pem_code_for_len(99) == 11,
          "code for length");
}

/* The record of test_link_echo_data_path must come out byte for byte. */
static void test_reference_record(void)
{
    static const uint8_t payload[] = {0x5A, 0xC3, 0x81, 0x7E};
    static const uint8_t want[] = {0x83, 0x00, 0x5A, 0xC3, 0x81, 0x7E};
    volatile uint8_t ring[64];
    pem_link_t l;
    pem_link_init(&l, ring, 64, 8, 20);
    pem_link_write(&l, 0, payload, 4);
    pem_link_service(&l, 0);
    for (int i = 0; i < 64; i++) {
        uint8_t w = i >= 8 && i < 14 ? want[i - 8] : 0x00;
        CHECK(ring[i] == w, "ring[%d] = %02x, want %02x", i, ring[i], w);
    }
}

static void test_mosi_parser(void)
{
    static const uint8_t in[] = {0x00, 0xD0, 0x04, 0x83, 0x5A, 0xC3, 0x81, 0x7E, 0x00,
                                 0xE2, 0x80, 0xD3, 0x00, 0xB0, 0xE0, 0xC5, 0x8C};
    static const struct { pem_item_kind_t k; uint8_t sm, len, first; } want[] = {
        {PEM_ITEM_ACK, 0, 1, 0x04}, {PEM_ITEM_TX, 0, 4, 0x5A}, {PEM_ITEM_NACK, 2, 1, 0x80},
        {PEM_ITEM_ACK, 3, 1, 0x00}, {PEM_ITEM_TX, 3, 1, 0xE0}};
    pem_mosi_parser_t p;
    pem_mosi_parser_init(&p);
    size_t n = 0;
    for (size_t i = 0; i < sizeof in; i++) {
        if (!pem_mosi_parser_feed(&p, in[i]))
            continue;
        CHECK(n < 5 && p.item.kind == want[n].k && p.item.sm == want[n].sm &&
                  p.item.len == want[n].len && p.item.data[0] == want[n].first,
              "item %u", (unsigned)n);
        n++;
    }
    CHECK(n == 5, "%u items", (unsigned)n);
    CHECK(p.bad_bytes == 2, "0xC5 and 0x8C are not valid, got %u", (unsigned)p.bad_bytes);
}

static void test_echo_clean(void)
{
    bench_t *b = bench_new(5000);
    run_echo(b, 0x1, 5000, 1, 200000);
    CHECK(b->model.nacks == 0, "%u NACKs", (unsigned)b->model.nacks);
    CHECK(b->model.hdr_err == 0, "%u header errors", (unsigned)b->model.hdr_err);
    CHECK(b->link.sm[0].bad_acks == 0, "bad ACKs");
    bench_free(b);
}

/* Slow service calls (up to 100 of 256 bytes per lap) and stalling cores. */
static void test_echo_four_sms(void)
{
    static const int every[] = {1, 7, 40, 100};
    for (size_t i = 0; i < sizeof every / sizeof every[0]; i++) {
        bench_t *b = bench_new(3000);
        b->model.stall_pct = 50;
        run_echo(b, 0xF, 3000, every[i], 2000000);
        CHECK(b->model.nacks == 0, "%u NACKs, service every %d", (unsigned)b->model.nacks, every[i]);
        CHECK(b->model.hdr_err == 0, "%u header errors", (unsigned)b->model.hdr_err);
        bench_free(b);
    }
}

static void test_gap_and_nack(void)
{
    bench_t *b = bench_new(64);
    static const uint8_t src[20] = {1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12, 13, 14, 15, 16, 17, 18, 19, 20};
    pem_link_write(&b->link, 0, src, sizeof src);
    pem_link_inject_gap(&b->link, 0, 3);
    for (uint32_t t = 0; t < 3000; t++) {
        pem_link_service(&b->link, t / 1000);
        bench_byte(b, t);
    }
    CHECK(b->model.nacks == 1 && b->link.sm[0].nacks == 1, "%u NACKs", (unsigned)b->model.nacks);
    CHECK(b->link.sm[0].watchdogs == 0, "the NACK alone should recover");
    CHECK(b->got_len[0] == sizeof src && memcmp(b->got[0], src, sizeof src) == 0,
          "%u bytes echoed", (unsigned)b->got_len[0]);
    bench_free(b);
}

/* Lost MISO bytes: headers, SEQ or payload turned into idle. A payload byte lost this way is
 * undetectable (the link has no checksum), so only progress is checked. A lost header can also
 * make the chip read payload bytes as a record and accept bytes that were never sent. Only a
 * reset recovers from that, so the library must report it (bad_acks) instead of recovering. */
static void test_corruption_recovers_or_is_reported(void)
{
    int recovered = 0;
    for (int seed = 1; seed <= 20; seed++) {
        srand((unsigned)seed);
        bench_t *b = bench_new(100000);
        b->corrupt_ppm = 2000;
        uint8_t byte = 0;
        uint32_t t = 0, sent = 0;
        while (t < 3000000 && b->link.sm[1].acked < 2000 && b->link.sm[1].bad_acks == 0) {
            uint8_t v = (uint8_t)(byte | 1);    /* never idle */
            if (pem_link_write(&b->link, 1, &v, 1)) {
                byte++;
                sent++;
            }
            pem_link_service(&b->link, t / 1000);
            bench_byte(b, t++);
        }
        CHECK(b->link.sm[1].acked >= 2000 || b->link.sm[1].bad_acks > 0,
              "seed %d: stuck at %u of %u without a report", seed,
              (unsigned)b->link.sm[1].acked, (unsigned)sent);
        recovered += b->link.sm[1].acked >= 2000;
        bench_free(b);
    }
    CHECK(recovered >= 15, "only %d of 20 runs recovered", recovered);
    srand(1);
}

/* The DMA advances while a record is written: the record must go out whole or not at all. */
static void test_dma_race(void)
{
    for (uint32_t race = 1; race <= 12; race++) {
        bench_t *b = bench_new(16);
        static const uint8_t payload[8] = {0xF1, 0xF2, 0xF3, 0xF4, 0xF5, 0xF6, 0xF7, 0xF8};
        b->race = race;
        bool ok = pem_link_put_record(&b->link, 0, 7, 0, payload);
        b->race = 0;
        for (uint32_t t = 0; t < 2 * RING; t++) {
            pem_miso_ring_update(&b->link.ring, b->dma % RING);
            model_miso(&b->model, b->ring[b->dma++ % RING]);
        }
        CHECK(b->model.sm[0].e == (ok ? 8 : 0), "race %u: ok=%d, E=%u", (unsigned)race, ok,
              b->model.sm[0].e);
        CHECK(b->model.hdr_err == 0 || !ok, "race %u: %u header errors", (unsigned)race,
              (unsigned)b->model.hdr_err);
        bench_free(b);
    }
}

/* Block reception gives the same result wherever the blocks split the items. */
static void test_block_reception(void)
{
    for (uint32_t block = 1; block <= 64; block++) {
        bench_t *b = bench_new(600);
        b->block = block;
        run_echo(b, 0xF, 600, 3, 60000);
        CHECK(b->link.parser.bad_bytes == 0 && b->link.sm[0].nacks == 0, "block %u: bad %u",
              (unsigned)block, (unsigned)b->link.parser.bad_bytes);
        bench_free(b);
    }
}

/* A slow CPU: the DMA moves several bytes every time a record is written. The first records
 * are too late, but the link must settle at a distance that works, not retry forever. */
static void test_slow_cpu_makes_progress(void)
{
    bench_t *b = bench_new(1000);
    b->race = 7;
    run_echo(b, 0x1, 1000, 1, 60000);
    b->race = 0;
    CHECK(b->link.ring.late > 0, "the race did not happen");
    CHECK(b->model.hdr_err == 0, "%u header errors", (unsigned)b->model.hdr_err);
    bench_free(b);
}

int main(void)
{
    srand(1);
    test_length_codes();
    test_reference_record();
    test_mosi_parser();
    test_echo_clean();
    test_echo_four_sms();
    test_gap_and_nack();
    test_corruption_recovers_or_is_reported();
    test_dma_race();
    test_block_reception();
    test_slow_cpu_makes_progress();
    if (failures) {
        printf("%d check(s) failed\n", failures);
        return 1;
    }
    printf("all tests passed\n");
    return 0;
}
