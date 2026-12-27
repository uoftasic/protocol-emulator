// SPI slave bench: the chip RTL, an external SPI master and the STM32 SPI slaves of the link.
//
// The master clock has no relation to the chip clock. It samples MISO on its sampling edge like
// a normal SPI master, and wants it stable for MISO_SETUP_NS before that edge.
//   miso.hex    link bytes the MCU sends       mosi.log    link bytes the MCU receives
//   master.hex  bytes the master sends         master.log  bytes the master receives
`default_nettype none
`timescale 1ns / 1ps

module tb_spi_slave;
    parameter MISO_DELAY_NS = 22;   // STM32 on the link
    localparam PAD_NS = 10;         // chip pads and wires, round trip
    localparam MISO_SETUP_NS = 5;
    localparam SIZE = 4096;

    reg  clk = 1'b0, rst_n = 1'b0, uart_rx = 1'b1, link_miso = 1'b0;
    reg  go = 1'b0;                 // the MCU sends
    reg  start = 1'b0;              // the master sends
    reg  cpol = 1'b0, cpha = 1'b0;
    reg  foreign = 1'b0;            // clock another device between the frames
    integer half_ps = 125000, count = 0;
    reg  sclk = 1'b0, mosi = 1'b0, cs_n = 1'b1, done = 1'b0;
    wire [7:0] uo_out, uio_out, uio_oe;
    wire uart_tx = uo_out[0], sclk_rx = uo_out[1], sclk_tx = uo_out[2], link_mosi = uo_out[3];
    wire #(PAD_NS) miso = uo_out[7];

    always #10 clk = ~clk;

    tt_um_uoftasic_protocol_emulator dut (
        .ui_in({cs_n, mosi, sclk, 3'd0, link_miso, uart_rx}), .uo_out(uo_out),
        .uio_in(8'd0), .uio_out(uio_out), .uio_oe(uio_oe),
        .ena(1'b1), .clk(clk), .rst_n(rst_n)
    );

    integer mosi_log, master_log, k;
    reg [7:0] miso_mem [0:SIZE-1], master_mem [0:SIZE-1];
    initial begin
        for (k = 0; k < SIZE; k = k + 1) begin miso_mem[k] = 8'h00; master_mem[k] = 8'h00; end
        mosi_log = $fopen("mosi.log", "w");
        master_log = $fopen("master.log", "w");
        @(posedge go);
        $readmemh("miso.hex", miso_mem);
        $readmemh("master.hex", master_mem);
        @(negedge go);
        $fflush(mosi_log);
        $fflush(master_log);
    end

    // ---- STM32 SPI slaves with DMA ----
    integer   miso_pos = 0;
    reg [7:0] tx_shift = 8'h00, rx_shift = 8'h00;
    reg [2:0] tx_bit = 3'd0, rx_bit = 3'd0;
    always @(negedge sclk_rx) if (rst_n) begin
        if (tx_bit == 3'd7) begin
            tx_shift = go ? miso_mem[miso_pos] : 8'h00;
            if (go) miso_pos = miso_pos + 1;
        end else tx_shift = {tx_shift[6:0], 1'b0};
        tx_bit = tx_bit + 3'd1;
        link_miso <= #(MISO_DELAY_NS) tx_shift[7];
    end
    always @(posedge sclk_tx) if (rst_n) begin
        rx_shift = {rx_shift[6:0], link_mosi};
        rx_bit   = rx_bit + 3'd1;
        if (rx_bit == 3'd0 && go) $fwrite(mosi_log, "%02x\n", rx_shift);
    end

    // ---- External SPI master: frames of 1 to 16 bytes ----
    integer   i, b, left, frame_len;
    integer   setup_errors = 0;
    realtime  t_miso = 0, margin_min = 1.0e6;
    reg [7:0] in;
    always @(miso) t_miso = $realtime;
    task sample; begin
        in = {in[6:0], miso};
        if ($realtime - t_miso < margin_min) margin_min = $realtime - t_miso;
        if ($realtime - t_miso < MISO_SETUP_NS) setup_errors = setup_errors + 1;
    end endtask
    initial begin
        @(posedge start);
        left = 0; frame_len = 0;
        for (i = 0; i < count; i = i + 1) begin
            if (left == 0) begin
                frame_len = frame_len % 16 + 1;
                left = frame_len;
                cs_n = 1'b0;
                if (!cpha) mosi = master_mem[i][7];
                #(half_ps / 1000.0);
            end
            for (b = 7; b >= 0; b = b - 1) begin
                if (cpha) begin
                    sclk = ~cpol; mosi = master_mem[i][b];
                    #(half_ps / 1000.0) sclk = cpol; sample;
                    #(half_ps / 1000.0);
                end else begin
                    mosi = master_mem[i][b];
                    #(half_ps / 1000.0) sclk = ~cpol; sample;
                    #(half_ps / 1000.0) sclk = cpol;
                end
            end
            $fwrite(master_log, "%02x\n", in);
            left = left - 1;
            if (left == 0) begin
                #(half_ps / 1000.0) cs_n = 1'b1;
                #1003;
                if (foreign) for (b = 0; b < 5; b = b + 1) begin
                    mosi = ~mosi;
                    #(half_ps / 1000.0) sclk = ~cpol;
                    #(half_ps / 1000.0) sclk = cpol;
                end
                #1003;
            end
        end
        done = 1'b1;
    end
endmodule

`default_nettype wire