/* ---- Stage 6: protocol programs against real devices. Included by main.c. ----
 *
 * Three cores run at once. UART TX and RX exchange data with USART2 of this MCU the whole time;
 * the third core is the SPI master (on-board ADC) or the I2C master (on-board ADV7180 and
 * WM8731). Core n uses SM n of the link. */

enum { SM_UART_TX = 0, SM_UART_RX = 1, SM_SPI = 2, SM_I2C = 3 };

#define CHAN_SIZE 256u
static struct {
    uint8_t buf[CHAN_SIZE];
    uint32_t wr, rd;
} chan[PEM_NUM_SM];

static void chan_data(void *ctx, uint8_t sm, const uint8_t *data, uint8_t len)
{
    (void)ctx;
    for (uint8_t i = 0; i < len; i++)
        chan[sm].buf[chan[sm].wr++ % CHAN_SIZE] = data[i];
}

/* Background UART traffic, run from link_poll() */
static struct {
    bool on;                            /* new bytes are sent */
    uint32_t down_queued, down_got, down_err;   /* link -> UART TX program -> USART2 */
    uint32_t up_sent, up_got, up_err;           /* USART2 -> UART RX program -> link */
} uart;

/* Bytes 1 to 3 on the MCU's TX wire are programmer commands: leave them out */
static uint8_t uart_up_byte(uint32_t pos)
{
    uint8_t v = pattern(9, pos);
    return v >= 1 && v <= 3 ? (uint8_t)(v + 0x80) : v;
}

static void uart_background(void)
{
    int c = chip_uart_getc();
    if (c >= 0) {
        uart.down_err += (uint8_t)c != pattern(8, uart.down_got) || uart.down_got >= uart.down_queued;
        uart.down_got++;
    }
    while (chan[SM_UART_RX].rd != chan[SM_UART_RX].wr) {
        uint8_t v = chan[SM_UART_RX].buf[chan[SM_UART_RX].rd++ % CHAN_SIZE];
        uart.up_err += v != uart_up_byte(uart.up_got) || uart.up_got >= uart.up_sent;
        uart.up_got++;
    }
    if (!uart.on)
        return;
    if (chip_uart_tx_ready())
        chip_uart_putc(uart_up_byte(uart.up_sent++));
    if (pem_link_pending(&link, SM_UART_TX) < 16) {
        uint8_t v = pattern(8, uart.down_queued);
        uart.down_queued += pem_link_write(&link, SM_UART_TX, &v, 1);
    }
}

/* Send bytes to a program and wait for its answer. Returns false on a timeout. */
static bool chan_transfer(uint8_t sm, const uint8_t *out, uint32_t out_len, uint8_t *in, uint32_t in_len)
{
    uint32_t sent = 0, got = 0, start = millis();
    while (got < in_len) {
        sent += pem_link_write(&link, sm, out + sent, out_len - sent);
        link_poll();
        while (got < in_len && chan[sm].rd != chan[sm].wr)
            in[got++] = chan[sm].buf[chan[sm].rd++ % CHAN_SIZE];
        if (millis() - start > 50)
            return false;
    }
    return true;
}

/* PHY 16 high, from pin 6 of a core that stays halted: the MCU gets at the I2C bus */
static void mcu_on_i2c_bus(uint8_t halted_core)
{
    i2cm_start();
    write_csr((uint8_t)(PEM_CSR_CORE_SM_CTRL(halted_core) + PEM_CORE_PIN_OUT), 0x40);
    write_csr((uint8_t)(PEM_CSR_CORE_SM_CTRL(halted_core) + PEM_CORE_PIN_DIR), 0x40);
    write_csr(PEM_CSR_PHY_MAP(16), PEM_PHY_MAP_VALUE(halted_core, 6));
}

/* The MCU as a second device that stretches the clock: it catches a falling edge of SCL and holds
 * SCL for up to 23 us */
static uint32_t stretches;
static void stretch_background(void)
{
    static uint32_t skip;
    uart_background();
    if (skip++ % 4)
        return;
    uint32_t start = cycles();
    while (!(i2cm_levels() & 1u))
        if (cycles() - start > 5u * (SYSCLK_HZ / 1000000u))
            return;
    while (i2cm_levels() & 1u)
        if (cycles() - start > 5u * (SYSCLK_HZ / 1000000u))
            return;
    i2cm_drive(false, true);
    for (start = cycles(); cycles() - start < pattern(6, stretches) * 16u;) {
    }
    i2cm_drive(true, true);
    stretches++;
}

/* pem_programmer answers every 4 bytes, so it must not hear the UART test data on the shared
 * wire: the free core drives PHY 17 high, which holds the programmer's RX high in de1soc_top
 * (as in stage 11). */
static uint8_t stage6_pins_core, stage6_keep;   /* keep: pin 6 for PHY 16 in the stretch test */

static void stage6_gate(bool on)
{
    uint8_t level = (uint8_t)((on ? 0x80 : 0x00) | stage6_keep);
    pem_link_write(&link, stage6_pins_core, &level, 1);
    for (uint32_t start = millis(); millis() - start < 2;)
        link_poll();
}

static bool stage6_start(uint8_t core, const pem_program_t *third, bool stretch)
{
    chip_reset();
    stage6_pins_core = core == SM_SPI ? SM_I2C : SM_SPI;
    uint8_t at = pem_program_load(&pem_prog_uart_tx, SM_UART_TX, 0, write_imem, write_csr);
    at = pem_program_load(&pem_prog_uart_rx, SM_UART_RX, at, write_imem, write_csr);
    at = pem_program_load(third, core, at, write_imem, write_csr);
    if (at)
        at = pem_program_load(&pem_prog_pins_out, stage6_pins_core, at, write_imem, write_csr);
    print("== Stage 6: %s, %s and %s at once, %u of 32 IMEM words\n", pem_prog_uart_tx.name,
          pem_prog_uart_rx.name, third->name, at);
    int32_t status = read_csr(PEM_CSR_CORE_STATUS), gmt = read_csr(PEM_CSR_GMT_STATUS);
    if (!check(at != 0 && status >= 0 && !(status & PEM_CORE_STATUS_ERROR) && gmt == 0,
               "programs loaded, pins mapped", (uint32_t)gmt, 0))
        return false;

    stage6_keep = 0;
    if (stretch) {
        mcu_on_i2c_bus(2);      /* core 2 is also the gate core here: keep pin 6 high with it */
        stage6_keep = 0x40;
        write_csr((uint8_t)(PEM_CSR_CORE_SM_CTRL(2) + PEM_CORE_PIN_DIR), 0xC0);
    }
    memset(chan, 0, sizeof chan);
    memset(&uart, 0, sizeof uart);
    link_start(1, 3);
    link.on_data = chan_data;
    write_csr((uint8_t)PEM_CSR_CORE_SM_CTRL(core), PEM_CONT_RUN);
    write_csr((uint8_t)PEM_CSR_CORE_SM_CTRL(SM_UART_TX), PEM_CONT_RUN);
    write_csr((uint8_t)PEM_CSR_CORE_SM_CTRL(SM_UART_RX), PEM_CONT_RUN);
    write_csr((uint8_t)PEM_CSR_CORE_SM_CTRL(stage6_pins_core), PEM_CONT_RUN);
    stage6_gate(true);
    /* The UART RX program can catch the end of the programmer's traffic: drop that */
    for (uint32_t start = millis(); millis() - start < 3;)
        link_poll();
    while (chip_uart_getc() >= 0) {
    }
    chan[SM_UART_RX].rd = chan[SM_UART_RX].wr;
    uart.on = true;
    background = stretch ? stretch_background : uart_background;
    return true;
}

static void stage6_finish(void)
{
    uart.on = false;
    for (uint32_t start = millis(); millis() - start < 10;)
        link_poll();
    background = NULL;
    stage6_gate(false);
    spim_release();
    print("  %s UART link to wire: %lu bytes, %lu errors; wire to link: %lu bytes, %lu errors\n",
          uart.down_got == uart.down_queued && uart.up_got == uart.up_sent && !uart.down_err &&
                  !uart.up_err && uart.up_got > 1000 && uart.down_got > 1000
              ? "PASS" : (checks_failed++, "FAIL"),
          (unsigned long)uart.down_got, (unsigned long)(uart.down_err + uart.down_queued - uart.down_got),
          (unsigned long)uart.up_got, (unsigned long)(uart.up_err + uart.up_sent - uart.up_got));
    uint32_t trouble = link.parser.bad_bytes;
    for (int s = 0; s < (int)PEM_NUM_SM; s++)
        trouble += link.sm[s].nacks + link.sm[s].watchdogs + link.sm[s].bad_acks;
    int32_t hdr = read_csr(PEM_CSR_LINK_HDR_ERR);
    check(trouble == 0 && hdr == 0, "link errors", trouble + (uint32_t)hdr, 0);
    link_stop(1, 3);
}

/* ---- ADC ---- */

static int32_t adc_frame(uint16_t command)
{
    const uint8_t out[] = {(uint8_t)(command >> 8), (uint8_t)command};
    uint8_t in[2];
    return chan_transfer(SM_SPI, out, 2, in, 2) ? in[0] << 8 | in[1] : -1;
}

/* LTC2308: S/D, O/S, S1, S0, UNI, SLP, then don't care */
#define LTC_SINGLE(ch)  ((uint16_t)(0x8800u | ((ch) & 1u) << 14 | ((ch) >> 1) << 12))
#define LTC_DIFF(pair, swap, unipolar) ((uint16_t)((swap) << 14 | (pair) << 12 | (unipolar) << 11))
/* AD7928: WRITE, power on, 2.5 V range, straight binary */
#define AD7928_CH(ch)   ((uint16_t)(0x8310u | (ch) << 10))

/* Mean of 64 results in LSB (1 mV), after one frame that selects the input. low_bits collects
 * the four bits after the 12-bit result, which the LTC2308 sends as zero. */
static int32_t ltc_mean(uint16_t command, bool bipolar, uint32_t *low_bits, uint32_t *timeouts)
{
    int32_t sum = 0;
    *timeouts += adc_frame(command) < 0;
    for (int i = 0; i < 64; i++) {
        int32_t v = adc_frame(command);
        *timeouts += v < 0;
        *low_bits |= (uint32_t)v & 0xFu;
        sum += bipolar ? (int16_t)v >> 4 : v >> 4;
    }
    return sum / 64;
}

static void stage6_spi(void)
{
    if (!stage6_start(SM_SPI, &pem_prog_spi_adc, false))
        return;
    /* The AD7928 puts the channel number in front of every result */
    int32_t v = 0;
    for (int i = 0; i < 4; i++)
        v = adc_frame(AD7928_CH(2));
    if (v < 0 || v >> 12 == 2) {
        print("  ADC reply 0x%04lX: %s\n", (unsigned long)v, v < 0 ? "none" : "AD7928, not supported here");
        checks_failed++;
        stage6_finish();
        return;
    }

    /* The ADC inputs are open, so there is no known voltage to compare with, and the readings
     * depend on the charge left by the conversion before. They are printed for information
     * only: checking channels and accuracy needs a known voltage on the ADC header. */
    static const struct {
        const char *name;
        uint16_t command;
        bool bipolar;
    } modes[] = {
        {"CH0 single-ended", LTC_SINGLE(0u), false},
        {"CH0-CH1 unipolar", LTC_DIFF(0u, 0u, 1u), false},
        {"CH0-CH1 bipolar", LTC_DIFF(0u, 0u, 0u), true},
    };
    static const uint8_t order[] = {0, 1, 2, 0, 2, 1, 0};   /* every mode after every other */
    int32_t low[3] = {99999, 99999, 99999}, high[3] = {-99999, -99999, -99999};
    uint32_t low_bits = 0, timeouts = 0, frames = 0;
    for (uint32_t i = 0; i < 4 * sizeof order; i++) {
        uint8_t m = order[i % sizeof order];
        int32_t mean = ltc_mean(modes[m].command, modes[m].bipolar, &low_bits, &timeouts);
        if (mean < low[m])
            low[m] = mean;
        if (mean > high[m])
            high[m] = mean;
    }
    for (uint32_t m = 0; m < 3; m++)
        print("  info: %s, open input: %ld to %ld mV\n", modes[m].name, (long)low[m], (long)high[m]);
    for (uint32_t start = millis(); millis() - start < 3000; frames++) {
        v = adc_frame(LTC_SINGLE(frames % 8));
        timeouts += v < 0;
        low_bits |= (uint32_t)v & 0xFu;
    }
    print("  %lu more frames, all channels in turn\n", (unsigned long)frames);
    check(low_bits == 0, "bits after the 12-bit result", low_bits, 0);
    check(timeouts == 0, "missing frames", timeouts, 0);
    stage6_finish();
}

/* ---- I2C ---- */

#define ADV7180_ADDR 0x40u
#define WM8731_ADDR  0x34u

static uint32_t i2c_timeouts, i2c_nacks;
static bool i2c_od;             /* the program is pem_prog_i2c_od */

/* The same transfer for pem_prog_i2c_od, one link byte per SCL pulse */
static bool i2c_od_transfer(uint8_t addr, const uint8_t *wr, uint32_t len, uint8_t *rd, uint32_t read_len)
{
    uint8_t out[8 * PEM_I2C_OD_MAX], in[8 * PEM_I2C_OD_MAX], got;
    uint32_t n = pem_i2c_od_unit(out, PEM_I2C_START, addr, false, len == 0 && read_len == 0);
    for (uint32_t i = 0; i < len; i++)
        n += pem_i2c_od_unit(out + n, PEM_I2C_NO_START, wr[i], false, i == len - 1 && read_len == 0);
    if (read_len > 0)
        n += pem_i2c_od_unit(out + n, PEM_I2C_REPEATED_START, addr | 1u, false, false);
    for (uint32_t i = 0; i < read_len; i++)
        n += pem_i2c_od_unit(out + n, PEM_I2C_NO_START, 0xFF, i < read_len - 1, i == read_len - 1);
    if (!chan_transfer(SM_I2C, out, n, in, n)) {
        i2c_timeouts++;
        return false;
    }
    bool ack, acked = true;
    const uint8_t *p = in;
    for (uint32_t i = 0; i <= len; i++, p += i == 1 ? 11 : 9) {
        pem_i2c_od_result(p, i == 0 ? PEM_I2C_START : PEM_I2C_NO_START, &got, &ack);
        acked &= ack;
    }
    if (read_len > 0) {
        pem_i2c_od_result(p, PEM_I2C_REPEATED_START, &got, &ack);
        acked &= ack;
        p += 11;
    }
    for (uint32_t i = 0; i < read_len; i++, p += 9)
        pem_i2c_od_result(p, PEM_I2C_NO_START, &rd[i], &ack);
    i2c_nacks += !acked;
    return acked;
}

/* Write len bytes after a START; with read_len > 0, repeated START and read. The address
 * bytes are added here. Returns true if every byte was acknowledged. */
static bool i2c_transfer(uint8_t addr, const uint8_t *wr, uint32_t len, uint8_t *rd, uint32_t read_len)
{
    if (i2c_od)
        return i2c_od_transfer(addr, wr, len, rd, read_len);
    uint8_t out[2 * 12], in[2 * 12];
    uint32_t n = 0;
    pem_i2c_unit(&out[2 * n++], true, addr, false, len == 0 && read_len == 0);
    for (uint32_t i = 0; i < len; i++)
        pem_i2c_unit(&out[2 * n++], false, wr[i], false, i == len - 1 && read_len == 0);
    uint32_t data = n;
    if (read_len > 0) {
        pem_i2c_unit(&out[2 * n++], true, addr | 1u, false, false);
        data = n;
        for (uint32_t i = 0; i < read_len; i++)
            pem_i2c_unit(&out[2 * n++], false, 0xFF, i < read_len - 1, i == read_len - 1);
    }
    if (!chan_transfer(SM_I2C, out, 2 * n, in, 2 * n)) {
        i2c_timeouts++;
        return false;
    }
    bool acked = true;
    for (uint32_t i = 0; i < data; i++)
        acked &= in[2 * i + 1] == 0;
    for (uint32_t i = 0; i < read_len; i++)
        rd[i] = in[2 * (data + i)];
    i2c_nacks += !acked;
    return acked;
}

static void stage6_i2c(const pem_program_t *prog, uint16_t clkdiv, bool stretch)
{
    pem_program_t p = *prog;
    p.clkdiv = clkdiv;
    i2c_od = prog == &pem_prog_i2c_od;
    stretches = 0;
    if (!stage6_start(SM_I2C, &p, stretch))
        return;
    const uint8_t ident_reg = 0x11, bright_reg = 0x0A;
    uint8_t ident = 0, saved = 0, back = 0;
    i2c_timeouts = i2c_nacks = 0;

    bool ok = i2c_transfer(ADV7180_ADDR, &ident_reg, 1, &ident, 1);
    print("  ADV7180 at 0x40: %s, IDENT register 0x11 = 0x%02X\n", ok ? "ACK" : "NO ACK", ident);
    check(ok && ident == 0x1C, "ADV7180 IDENT", ident, 0x1C);
    check(!i2c_transfer(0x60, NULL, 0, NULL, 0) && i2c_timeouts == 0, "absent address 0x60: no ACK", 0, 0);
    uint32_t codec_acks = 0;
    for (int i = 0; i < 1000; i++)
        codec_acks += i2c_transfer(WM8731_ADDR, NULL, 0, NULL, 0);
    check(codec_acks == 1000, "WM8731 at 0x34, ACKs", codec_acks, 1000);

    /* Write and read back a harmless register (picture brightness), then restore it */
    i2c_transfer(ADV7180_ADDR, &bright_reg, 1, &saved, 1);
    i2c_nacks = 0;
    uint32_t errors = 0, rounds = 0;
    for (uint32_t start = millis(); millis() - start < 3000; rounds++) {
        uint8_t wr[] = {bright_reg, pattern(7, rounds)};
        i2c_transfer(ADV7180_ADDR, wr, 2, NULL, 0);
        i2c_transfer(ADV7180_ADDR, &bright_reg, 1, &back, 1);
        errors += back != wr[1];
    }
    print("  %lu write/read-back rounds\n", (unsigned long)rounds);
    if (stretch)
        print("  %s the MCU held SCL %lu times\n", stretches > 1000 ? "PASS" : (checks_failed++, "FAIL"),
              (unsigned long)stretches);
    check(rounds > 100 && errors == 0, "register read-back errors", errors, 0);
    check(i2c_nacks == 0 && i2c_timeouts == 0, "missing ACKs and timeouts", i2c_nacks + i2c_timeouts, 0);
    const uint8_t restore[] = {bright_reg, saved};
    i2c_transfer(ADV7180_ADDR, restore, 2, NULL, 0);
    i2c_transfer(ADV7180_ADDR, &bright_reg, 1, &back, 1);
    check(back == saved, "register restored", back, saved);
    stage6_finish();
}

static void stage6(void)
{
    stage6_spi();
    stage6_i2c(&pem_prog_i2c, pem_prog_i2c.clkdiv, false);
    stage6_i2c(&pem_prog_i2c_400k, pem_prog_i2c_400k.clkdiv, false);
    stage6_i2c(&pem_prog_i2c_od, 0x0040, false);
    stage6_i2c(&pem_prog_i2c_od, 0x0010, false);
    stage6_i2c(&pem_prog_i2c_od, 0x0010, true);
}