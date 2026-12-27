// Board bench: the DE1-SoC wrapper with the chip RTL, and models of the parts around it.
//
//   * STM32 SPI slaves, as in tb_cosim.v
//   * ADC on the SPI pins, LTC2308 or AD7928 (ADC_AD7928 = 1). Reads as {channel, 0x05A}.
//   * I2C register device at 0x40/0x41, register 0x11 = 0x1C
// The device models follow the bus rules of the data sheets, not the PEm programs, and count
// what breaks them: see adc_errors and i2c_errors.
`default_nettype none
`timescale 1ns / 1ps

module tb_board;
    parameter MISO_DELAY_NS = 22;
    parameter ADC_AD7928 = 0;
    parameter I2C_FAST = 0;
    // I2C limits in ns, standard mode or fast mode
    localparam T_LOW = I2C_FAST ? 1300 : 4700, T_HIGH = I2C_FAST ? 600 : 4000;
    localparam T_SU_STA = I2C_FAST ? 600 : 4700, T_HD_STA = I2C_FAST ? 600 : 4000;
    localparam T_SU_STO = I2C_FAST ? 600 : 4000, T_BUF = I2C_FAST ? 1300 : 4700;
    localparam T_SU_DAT = I2C_FAST ? 100 : 250, T_SCL = I2C_FAST ? 2500 : 10000;
    localparam T_VD = I2C_FAST ? 900 : 100;     // SDA of the device, after SCL falls

    reg  clk = 1'b0;
    reg  rst_n = 1'b0;
    reg  uart_rx = 1'b1;
    reg  miso = 1'b0;
    wire uart_tx, sclk_rx, sclk_tx, mosi;
    wire adc_sclk, adc_din, adc_convst;
    tri1 adc_dout, scl, sda;
    wire td_reset_n;

    always #10 clk = ~clk;

    de1soc_top dut (
        .CLOCK_50(clk), .KEY(4'hF), .SW(10'd0), .LEDR(), .HEX0(), .HEX1(), .HEX2(), .HEX3(),
        .HEX4(), .HEX5(),
        .GPIO_SCLK_RX(sclk_rx), .GPIO_MISO(miso), .GPIO_SCLK_TX(sclk_tx), .GPIO_MOSI(mosi),
        .GPIO_UART_RX(uart_rx), .GPIO_UART_TX(uart_tx), .GPIO_MCU_RST_N(rst_n),
        .ADC_SCLK(adc_sclk), .ADC_DIN(adc_din), .ADC_CONVST(adc_convst), .ADC_DOUT(adc_dout),
        .FPGA_I2C_SCLK(scl), .FPGA_I2C_SDAT(sda), .TD_RESET_N(td_reset_n)
    );

    // ---- STM32 SPI slaves ----
    reg  [7:0] miso_next = 8'h00;
    reg  [7:0] tx_shift = 8'h00;
    reg  [2:0] tx_bit = 3'd0;
    always @(negedge sclk_rx) if (rst_n) begin
        tx_shift = (tx_bit == 3'd7) ? miso_next : {tx_shift[6:0], 1'b0};
        tx_bit   = tx_bit + 3'd1;
        miso    <= #(MISO_DELAY_NS) tx_shift[7];
    end
    reg  [7:0] rx_shift = 8'h00;
    reg  [2:0] rx_bit = 3'd0;
    reg  [7:0] mosi_byte = 8'h00;
    reg        rx_tick = 1'b0;
    always @(posedge sclk_tx) begin
        rx_shift = {rx_shift[6:0], mosi};
        rx_bit   = rx_bit + 3'd1;
        if (rx_bit == 3'd0) begin
            mosi_byte = rx_shift;
            rx_tick   = ~rx_tick;
        end
    end

    // ---- ADC ----
    integer    adc_errors = 0;
    integer    adc_frames = 0;
    integer    adc_bits = 0;
    reg [15:0] adc_word = 16'd0, adc_cmd = 16'd0;
    reg [2:0]  adc_channel = 3'd0;
    reg        adc_active = 1'b0;
    realtime   t_select = 0, t_din = 0, t_sclk = 0;
    assign #20 adc_dout = adc_active ? adc_word[15] : 1'bz;

    always @(posedge adc_convst) if (rst_n) begin
        t_select   = $realtime;
        adc_active = 1'b0;
        if (adc_frames > 0) begin
            if (adc_bits != 16) adc_errors = adc_errors + 1;
            // LTC2308: S/D, O/S, S1, S0, UNI, SLP. AD7928: WRITE, SEQ, x, ADD2-0, ...
            adc_channel = ADC_AD7928 ? adc_cmd[12:10] : {adc_cmd[13:12], adc_cmd[14]};
            if (ADC_AD7928 ? !adc_cmd[15] : !adc_cmd[15] || adc_cmd[10]) adc_errors = adc_errors + 1;
        end
    end
    always @(negedge adc_convst) if (rst_n) begin
        // 1.6 us conversion time (LTC2308)
        if ($realtime - t_select < 1600) adc_errors = adc_errors + 1;
        adc_word   = ADC_AD7928 ? {1'b0, adc_channel, adc_channel, 9'h05A} : {adc_channel, 9'h05A, 4'd0};
        adc_bits   = 0;
        adc_active = 1'b1;
        adc_frames = adc_frames + 1;
    end
    always @(adc_din) t_din = $realtime;
    task adc_sample;            // DIN: 10 ns set-up time
        begin
            if ($realtime - t_din < 10) adc_errors = adc_errors + 1;
            adc_cmd  = {adc_cmd[14:0], adc_din};
            adc_bits = adc_bits + 1;
        end
    endtask
    always @(posedge adc_sclk) if (adc_active) begin
        if ($realtime - t_sclk < 25) adc_errors = adc_errors + 1;
        t_sclk = $realtime;
        if (!ADC_AD7928) adc_sample;
    end
    always @(negedge adc_sclk) if (adc_active) begin
        t_sclk = $realtime;
        if (ADC_AD7928) adc_sample;
        adc_word = {adc_word[14:0], 1'b0};
    end

    // ---- I2C device ----
    integer    i2c_errors = 0;
    integer    i2c_starts = 0, i2c_stops = 0;
    reg [7:0]  regs [0:255];
    reg [7:0]  i2c_shift = 8'd0, i2c_ptr = 8'd0;
    integer    i2c_bit = 0;     // 0-7 data, 8 ACK
    reg        i2c_pull = 1'b0, i2c_on = 1'b0, i2c_read = 1'b0, i2c_first = 1'b0, i2c_sub = 1'b0;
    reg        i2c_acked = 1'b0, i2c_started = 1'b0;
    realtime   t_scl = 0, t_sda = 0, t_free = 0, t_rise = -1.0e6, scl_min = 1.0e6;
    integer    k;
    assign #(T_VD) sda = i2c_pull ? 1'b0 : 1'bz;
    initial begin
        for (k = 0; k < 256; k = k + 1) regs[k] = 8'h00;
        regs[8'h11] = 8'h1C;
    end

    always @(sda) if (rst_n && td_reset_n && $realtime > 2000) begin   // the model has settled
        if (scl === 1'b1 && $realtime - t_scl > 1) begin
            if (!sda) begin     // START
                i2c_starts = i2c_starts + 1;
                if ($realtime - t_scl < T_SU_STA || $realtime - t_free < T_BUF) i2c_errors = i2c_errors + 1;
                i2c_bit = 0; i2c_on = 1'b1; i2c_first = 1'b1; i2c_read = 1'b0; i2c_pull = 1'b0;
            end else begin      // STOP
                i2c_stops = i2c_stops + 1;
                if ($realtime - t_scl < T_SU_STO) i2c_errors = i2c_errors + 1;
                i2c_on = 1'b0; i2c_pull = 1'b0;
                t_free = $realtime;
            end
        end
        t_sda = $realtime;
    end
    always @(posedge scl) if (rst_n) begin
        if ($realtime - t_scl < T_LOW || $realtime - t_sda < T_SU_DAT) i2c_errors = i2c_errors + 1;
        if ($realtime - t_rise < T_SCL) i2c_errors = i2c_errors + 1;
        if ($realtime - t_rise < scl_min) scl_min = $realtime - t_rise;
        t_rise = $realtime;
        t_scl = $realtime;
        if (i2c_on) begin
            if (i2c_bit < 8) i2c_shift = {i2c_shift[6:0], sda};
            else i2c_acked = !sda;
        end
    end
    always @(negedge scl) if (rst_n) begin
        if ($realtime - t_scl < T_HIGH) i2c_errors = i2c_errors + 1;
        if (i2c_on && i2c_first && i2c_bit == 0 && !i2c_started && $realtime - t_sda < T_HD_STA)
            i2c_errors = i2c_errors + 1;
        t_scl = $realtime;
        if (i2c_on && t_sda < t_scl) begin
            // The falling edge right after START does not end a bit
            if (i2c_first && i2c_bit == 0 && !i2c_started) i2c_started = 1'b1;
            else i2c_bit = i2c_bit + 1;
            if (i2c_bit == 8) begin
                if (i2c_first) begin
                    i2c_on   = i2c_shift[7:1] == 7'h20;
                    i2c_read = i2c_shift[0];
                    i2c_pull = i2c_on;
                    i2c_sub  = !i2c_shift[0];
                end else if (!i2c_read) begin
                    i2c_pull = 1'b1;
                    if (i2c_sub) i2c_ptr = i2c_shift;
                    else begin regs[i2c_ptr] = i2c_shift; i2c_ptr = i2c_ptr + 8'd1; end
                    i2c_sub = 1'b0;
                end else i2c_pull = 1'b0;
            end else if (i2c_bit == 9) begin
                if (i2c_read && !i2c_first && !i2c_acked) i2c_on = 1'b0;
                i2c_bit = 0;
                i2c_first = 1'b0;
                i2c_pull = i2c_read && i2c_on && !regs[i2c_ptr][7];
            end else if (i2c_read && !i2c_first) begin
                i2c_pull = !regs[i2c_ptr][7 - i2c_bit];
                if (i2c_bit == 7) i2c_ptr = i2c_ptr + 8'd1;
            end
        end
    end
    always @(i2c_starts) i2c_started = 1'b0;

    // Clock stretching: after a falling edge the device holds SCL for 0 to 6 us
    reg     stretch = 1'b0, scl_pull = 1'b0;
    integer stretched = 0, hold = 0;
    assign scl = scl_pull ? 1'b0 : 1'bz;
    always @(negedge scl) if (stretch && !scl_pull) begin
        hold = (hold * 13 + 1777) % 6007;
        #50 scl_pull = 1'b1;
        #(hold) if (dut.uio_oe[1] == 1'b0) stretched = stretched + 1;
        scl_pull = 1'b0;
    end
endmodule

`default_nettype wire
