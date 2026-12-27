/* ---- Stage 10: a core as I2C slave on the bus of the FPGA board. Included by main.c. ----
 * The MCU is the I2C master: it drives SCL and SDA as GPIOs over the four wires of stage 8. The
 * bus also has the ADV7180 and the WM8731, so the slave must stay quiet when they are addressed.
 * Behind the slave is a register device, in link_poll(). It answers only while the master waits
 * for SCL, so every byte is stretched. */

enum { SM_I2CS = 2 };

static struct {
    uint8_t regs[256], ptr;
    bool first;
    uint32_t starts, writes, reads, bad;
} dev;

static bool dev_start(void *ctx, bool read) { (void)ctx; dev.starts++; dev.first = !read; return true; }
static bool dev_write(void *ctx, uint8_t b)
{
    (void)ctx;
    if (!dev.first && dev.ptr == 0xFF && b == 0xEE)
        return false;           /* the one thing it refuses */
    dev.writes++;
    if (dev.first)
        dev.ptr = b;
    else
        dev.regs[dev.ptr++] = b;
    dev.first = false;
    return true;
}
static uint8_t dev_read(void *ctx) { (void)ctx; dev.reads++; return dev.regs[dev.ptr++]; }
static void dev_unread(void *ctx) { (void)ctx; dev.reads--; dev.ptr--; }
static pem_i2c_slave_t dev_slave;

static void dev_data(void *ctx, uint8_t sm, const uint8_t *data, uint8_t len)
{
    (void)ctx;
    uint8_t out[2];
    if (sm != SM_I2CS || len > 2 || (len == 1 ? data[0] > 1 : data[1] != 0)) {
        dev.bad++;
        return;
    }
    pem_i2c_slave_record(&dev_slave, data, len, out);
    dev.bad += pem_link_write(&link, sm, out, 2) != 2;
}

/* ---- The master ---- */

static struct {
    uint32_t low, high;         /* cycles */
    uint32_t fall, rise;        /* time of the last edges */
    uint32_t period, held;      /* shortest clock period, longest wait for SCL */
    uint32_t stretched, timeouts;
    bool idle;
} mst;

static void mst_until(uint32_t from, uint32_t n)
{
    while (cycles() - from < n) {
    }
}

static void mst_rise(bool sda)
{
    uint32_t t = cycles(), waited;
    i2cm_drive(true, sda);
    while (!(i2cm_levels() & 1u)) {
        waited = cycles() - t;
        if (waited > 2u * (SYSCLK_HZ / 1000000u))
            link_poll();        /* the slave holds SCL until the link has brought its answer */
        if (waited > 5u * (SYSCLK_HZ / 1000u)) {
            mst.timeouts++;
            break;
        }
    }
    waited = cycles() - t;
    if (waited > 2u * (SYSCLK_HZ / 1000000u))
        mst.stretched++;
    if (waited > mst.held)
        mst.held = waited;
    t = cycles();
    if (t - mst.rise < mst.period)
        mst.period = t - mst.rise;
    mst.rise = t;
}

static void mst_fall(bool sda)
{
    i2cm_drive(false, sda);
    mst.fall = cycles();
}

static bool mst_bit(bool v)
{
    mst_until(mst.fall, 36);            /* 200 ns hold time */
    i2cm_drive(false, v);
    mst_until(mst.fall, mst.low);
    mst_rise(v);
    mst_until(mst.rise, mst.high);
    bool seen = (i2cm_levels() & 2u) != 0;
    mst_fall(v);
    return seen;
}

static void mst_begin(void)             /* START, or repeated START */
{
    link_poll();                        /* also when nothing is for the slave: the rings go round */
    if (!mst.idle) {
        mst_until(mst.fall, 36);
        i2cm_drive(false, true);
        mst_until(mst.fall, mst.low);
        mst_rise(true);
    }
    mst_until(mst.rise, mst.low);       /* set-up time, or bus free time */
    i2cm_drive(true, false);
    mst_until(cycles(), mst.high);
    mst_fall(false);
    mst.idle = false;
}

static void mst_end(void)               /* STOP */
{
    mst_until(mst.fall, 36);
    i2cm_drive(false, false);
    mst_until(mst.fall, mst.low);
    mst_rise(false);
    mst_until(mst.rise, mst.high);
    i2cm_drive(true, true);
    mst.rise = cycles();
    mst.idle = true;
}

static uint8_t mst_byte(uint8_t v, bool ack_out, bool *ack_in)
{
    uint8_t seen = 0;
    for (int i = 7; i >= 0; i--)
        seen = (uint8_t)(seen << 1 | mst_bit(v >> i & 1u));
    *ack_in = !mst_bit(!ack_out);
    return seen;
}

/* Returns the number of acknowledged bytes, the address byte included */
static uint32_t mst_write(uint8_t addr, const uint8_t *data, uint32_t len, bool stop)
{
    uint32_t acks = 0;
    bool ack;
    mst_begin();
    mst_byte((uint8_t)(addr << 1), false, &ack);
    while (ack && ++acks <= len)
        mst_byte(data[acks - 1], false, &ack);
    if (stop)
        mst_end();
    return acks;
}

static bool mst_read(uint8_t addr, uint8_t *data, uint32_t len)
{
    bool ack, unused;
    mst_begin();
    mst_byte((uint8_t)(addr << 1 | 1), false, &ack);
    for (uint32_t i = 0; ack && i < len; i++)
        data[i] = mst_byte(0xFF, i < len - 1, &unused);
    mst_end();
    return ack;
}

/* ---- The test ---- */

static void i2cs_run(uint8_t addr, const char *name, uint32_t low_ns, uint32_t high_ns, uint32_t ms)
{
    static uint8_t model[256];
    uint8_t buf[17], got[16], bright_reg = 0x0A, bright = 0, v;
    uint32_t transfers = 0, in = 0, out = 0, others = 0, wrong = 0, wrong_acks = 0, wrong_others = 0;

    chip_reset();
    pem_i2c_slave_load(SM_I2CS, addr, write_imem, write_csr);
    mcu_on_i2c_bus(3);
    int32_t core = read_csr(PEM_CSR_CORE_STATUS), gmt = read_csr(PEM_CSR_GMT_STATUS);
    memset(&dev, 0, sizeof dev);
    memset(model, 0, sizeof model);
    dev_slave = (pem_i2c_slave_t){.start = dev_start, .write = dev_write, .read = dev_read, .unread = dev_unread};
    link_start(0, 3);
    link.on_data = dev_data;
    write_csr((uint8_t)PEM_CSR_CORE_SM_CTRL(SM_I2CS), PEM_CONT_RUN);

    memset(&mst, 0, sizeof mst);
    mst.low = low_ns * 9u / 50u;
    mst.high = high_ns * 9u / 50u;
    mst.period = UINT32_MAX;
    mst.idle = true;
    mst.rise = cycles();
    mst_read(0x20, &bright, 1);
    mst_write(0x20, &bright_reg, 1, false);
    mst_read(0x20, &bright, 1);

    /* Every address, once: who is there? */
    uint32_t present = 0, expected = 0;
    for (uint8_t a = 0x08; a < 0x78; a++) {
        bool ours = a == addr, want = ours || a == 0x1A || a == 0x20;
        bool ack = mst_write(a, NULL, 0, true) == 1;
        present += ack;
        expected += want;
        wrong_acks += ack != want;
    }
    uint32_t starts = 1;

    for (uint32_t start = millis(), i = 0; millis() - start < ms; i++) {
        uint8_t reg = pattern(1, i), n = (uint8_t)(1u + (pattern(2, i) & 15u));
        switch (pattern(0, i) % 4u) {
        case 0:                                         /* write registers */
            buf[0] = reg;
            for (uint8_t k = 0; k < n; k++) {
                uint8_t to = (uint8_t)(reg + k);
                buf[1 + k] = pattern(3, i + k * 7919u);
                if (to == 0xFF && buf[1 + k] == 0xEE)
                    buf[1 + k] = 0xEF;
                model[to] = buf[1 + k];
            }
            wrong_acks += mst_write(addr, buf, n + 1u, true) != n + 2u;
            in += n + 1u;
            starts++;
            break;
        case 1:                                         /* pointer, repeated START, read */
            wrong_acks += mst_write(addr, &reg, 1, false) != 2;
            wrong_acks += !mst_read(addr, got, n);
            for (uint8_t k = 0; k < n; k++)
                wrong += got[k] != model[(uint8_t)(reg + k)];
            in++;
            out += n;
            starts += 2;
            break;
        case 2:                                         /* the ADV7180, with our address in the data */
            buf[0] = bright_reg;
            buf[1] = i & 4 ? (uint8_t)(addr << 1) : pattern(4, i);
            wrong_others += mst_write(0x20, buf, 2, true) != 3;
            wrong_others += mst_write(0x20, buf, 1, false) != 2;
            wrong_others += !mst_read(0x20, &v, 1) || v != buf[1];
            others += 3;
            break;
        default:                                        /* the codec, nobody, and refused data */
            wrong_others += mst_write(0x1A, NULL, 0, true) != 1;
            wrong_others += mst_write(addr ^ 1u, &reg, 1, true) != 0;
            others += 2;
            buf[0] = 0xFF;
            buf[1] = 0xEE;
            wrong_acks += mst_write(addr, buf, 3, true) != 2;
            in++;
            starts++;
        }
        transfers++;
    }
    buf[0] = bright_reg;
    buf[1] = bright;
    mst_write(0x20, buf, 2, true);
    mst_write(addr, NULL, 0, true);                     /* takes back the byte fetched last */
    starts++;
    for (uint32_t t = millis(); millis() - t < 3;)
        link_poll();

    bool same = memcmp(model, dev.regs, sizeof model) == 0 && dev.starts == starts && dev.writes == in &&
                dev.reads == out && dev.bad == 0;
    uint32_t trouble = link.parser.bad_bytes + link.sm[SM_I2CS].nacks + link.sm[SM_I2CS].watchdogs +
                       link.sm[SM_I2CS].bad_acks;
    int32_t hdr = read_csr(PEM_CSR_LINK_HDR_ERR);
    link_stop(0, 3);
    chip_reset();
    spim_release();

    bool ok = transfers > 100 && in > 100 && out > 100 && others > 100 && !wrong && !wrong_acks && !wrong_others &&
              same && !trouble && !hdr && !mst.timeouts && gmt == 0 && core >= 0 && !(core & PEM_CORE_STATUS_ERROR);
    print("  %s 0x%02X %s: %lu B in, %lu B out, wrong %lu, ACK %lu; others %lu, wrong %lu; found %lu/%lu\n",
          ok ? "PASS" : (checks_failed++, "FAIL"), addr, name, (unsigned long)in, (unsigned long)out, (unsigned long)wrong,
          (unsigned long)wrong_acks, (unsigned long)others, (unsigned long)wrong_others, (unsigned long)present,
          (unsigned long)expected);
    print("       SCL up to %lu kHz, stretched %lu times, %lu us at most\n",
          (unsigned long)(SYSCLK_HZ / 1000u / mst.period), (unsigned long)mst.stretched,
          (unsigned long)(mst.held / (SYSCLK_HZ / 1000000u)));
    if (!ok)
        print("       device: %lu/%lu starts, %lu/%lu in, %lu/%lu out, %lu bad records; link %lu, hdr %ld, core %lX, "
              "gmt %lX, timeouts %lu\n", (unsigned long)dev.starts, (unsigned long)starts, (unsigned long)dev.writes,
              (unsigned long)in, (unsigned long)dev.reads, (unsigned long)out, (unsigned long)dev.bad,
              (unsigned long)trouble, (long)hdr, (unsigned long)core, (unsigned long)gmt, (unsigned long)mst.timeouts);
}

static void stage10(uint32_t ms)
{
    print("== Stage 10: I2C slave, %lu s per line\n", (unsigned long)(ms / 1000u));
    i2cs_run(0x50, "100 kHz", 4700, 4300, ms);
    i2cs_run(0x50, "400 kHz", 1300, 900, ms);
    i2cs_run(0x2D, "400 kHz", 1300, 900, ms);
    i2cs_run(0x08, "400 kHz", 1300, 900, ms);
    i2cs_run(0x77, "400 kHz", 1300, 900, ms);
}