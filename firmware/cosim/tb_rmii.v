// RMII bench: the chip RTL, a 10 Mbit/s RMII PHY model and the STM32 SPI slaves.
//
// The chip clock is REF_CLK. All traffic comes from and goes to files in the working directory,
// so the simulation runs without Python in the loop:
//   miso.hex  link bytes the MCU sends, clocked out by SCLK_RX (the DMA)
//   rxd.hex   {CRS_DV, RXD[1:0]} per di-bit, from the PHY
//   mosi.log  every MOSI byte
//   tx.log    one line per frame on TXD: gap before it in clocks, bytes in hex
// The PHY model follows the RMII and 802.3 rules, not the PEm programs.
`default_nettype none
`timescale 1ns / 1ps

module tb_rmii;
    parameter MISO_DELAY_NS = 22;
    parameter RXD_DELAY_NS = 14;    // PHY output delay after REF_CLK
    localparam MISO_SIZE = 65536, RXD_SIZE = 262144;

    reg  clk = 1'b0;
    reg  rst_n = 1'b0;
    reg  uart_rx = 1'b1;
    reg  miso = 1'b0;
    reg  go = 1'b0;                 // start the traffic
    reg  [1:0] rxd = 2'b00;
    reg  crs_dv = 1'b0;
    wire [7:0] uo_out, uio_out, uio_oe;
    wire uart_tx = uo_out[0], sclk_rx = uo_out[1], sclk_tx = uo_out[2], mosi = uo_out[3];
    wire [1:0] txd = uo_out[5:4];
    wire tx_en = uo_out[6], mdc = uo_out[7];
    tri1 mdio;
    assign mdio = uio_oe[0] ? uio_out[0] : 1'bz;

    always #10 clk = ~clk;

    tt_um_uoftasic_protocol_emulator dut (
        .ui_in({3'd0, crs_dv, rxd, miso, uart_rx}), .uo_out(uo_out),
        .uio_in({7'd0, mdio}), .uio_out(uio_out), .uio_oe(uio_oe),
        .ena(1'b1), .clk(clk), .rst_n(rst_n)
    );

    integer mosi_log, tx_log;
    reg [7:0] miso_mem [0:MISO_SIZE-1];
    reg [2:0] rxd_mem [0:RXD_SIZE-1];
    integer   k;
    initial begin
        for (k = 0; k < MISO_SIZE; k = k + 1) miso_mem[k] = 8'h00;
        for (k = 0; k < RXD_SIZE; k = k + 1) rxd_mem[k] = 3'b000;
        mosi_log = $fopen("mosi.log", "w");
        tx_log = $fopen("tx.log", "w");
        @(posedge go);
        $readmemh("miso.hex", miso_mem);
        $readmemh("rxd.hex", rxd_mem);
        @(negedge go);
        $fflush(mosi_log);
        $fflush(tx_log);
    end

    // ---- STM32 SPI slaves with DMA ----
    integer   miso_pos = 0;
    reg [7:0] tx_shift = 8'h00;
    reg [2:0] tx_bit = 3'd0;
    always @(negedge sclk_rx) if (rst_n) begin
        if (tx_bit == 3'd7) begin
            tx_shift = go ? miso_mem[miso_pos] : 8'h00;
            if (go) miso_pos = miso_pos + 1;
        end else tx_shift = {tx_shift[6:0], 1'b0};
        tx_bit = tx_bit + 3'd1;
        miso <= #(MISO_DELAY_NS) tx_shift[7];
    end
    reg [7:0] rx_shift = 8'h00;
    reg [2:0] rx_bit = 3'd0;
    always @(posedge sclk_tx) if (rst_n) begin
        rx_shift = {rx_shift[6:0], mosi};
        rx_bit   = rx_bit + 3'd1;
        if (rx_bit == 3'd0 && go) $fwrite(mosi_log, "%02x\n", rx_shift);
    end

    // ---- PHY, receive side: a new di-bit every 10 REF_CLK ----
    integer rxd_pos = 0, rxd_phase = 3;
    always @(posedge clk) if (go) begin
        rxd_phase = (rxd_phase == 9) ? 0 : rxd_phase + 1;
        if (rxd_phase == 0) begin
            {crs_dv, rxd} <= #(RXD_DELAY_NS) rxd_mem[rxd_pos];
            rxd_pos = rxd_pos + 1;
        end
    end

    // ---- PHY, transmit side ----
    integer   tx_errors = 0, tx_frames = 0;
    integer   tx_clk = 0, tx_gap = 0;
    reg       tx_was = 1'b0;
    reg [1:0] txd_was = 2'b00;
    reg [7:0] tx_byte = 8'h00;
    always @(posedge clk) if (rst_n) begin
        if (tx_en === 1'b1) begin
            if (!tx_was) begin
                tx_clk = 0;
                $fwrite(tx_log, "%0d ", tx_gap);
            end
            if (tx_clk % 10 == 0) begin
                tx_byte = {txd, tx_byte[7:2]};
                if (tx_clk % 40 == 30) $fwrite(tx_log, "%02x", tx_byte);
            end else if (txd !== txd_was) tx_errors = tx_errors + 1;    // the PHY may sample any cycle
            tx_clk = tx_clk + 1;
            tx_gap = 0;
        end else begin
            if (tx_was) begin
                if (tx_clk % 40 != 0) tx_errors = tx_errors + 1;
                $fwrite(tx_log, "\n");
                tx_frames = tx_frames + 1;
            end
            tx_gap = tx_gap + 1;
        end
        tx_was  = tx_en === 1'b1;
        txd_was = txd;
    end

    // ---- Margins in the link FIFOs, 8 bytes each ----
    // TX must not run empty in a frame. The last 10 bytes are left out: there it drains.
    // RX must have room for each byte the program pushes.
    wire [3:0] tx_level = dut.u_system.u_link.st_rx_level[3:0];     // SM 0, from the MCU
    wire [3:0] rx_level = dut.u_system.u_link.st_tx_level[7:4];     // SM 1, to the MCU
    reg [39:0] tx_history = 40'd0;
    integer    tx_level_min = 99, rx_level_max = 0;      // 99: not measured
    always @(negedge clk) if (go) begin                 // tx_clk changes on the rising edge
        if (tx_en === 1'b1 && tx_clk % 40 == 5) begin
            if (tx_clk > 320 + 400 && tx_history[39:36] < tx_level_min) tx_level_min = tx_history[39:36];
            tx_history = {tx_history[35:0], tx_level};
        end
        if (rx_level > rx_level_max) rx_level_max = rx_level;
    end

    // ---- PHY, management: address 1. Register 2/3 identify a LAN8720A. ----
    integer    mdio_errors = 0, mdio_ones = 0, mdio_bit = -1;
    reg [15:0] mdio_regs [0:31];
    reg [31:0] mdio_shift = 32'd0;
    reg        mdio_drive = 1'b0, mdio_out = 1'b1, mdio_hit = 1'b0;
    realtime   t_mdc = 0, t_mdio = 0;
    assign mdio = mdio_drive ? mdio_out : 1'bz;
    initial begin
        for (k = 0; k < 32; k = k + 1) mdio_regs[k] = 16'h0000;
        mdio_regs[1] = 16'h7809;
        mdio_regs[2] = 16'h0007;
        mdio_regs[3] = 16'hC0F1;
    end
    always @(mdio) t_mdio = $realtime;
    always @(posedge mdc) if (rst_n && go) begin
        if ($realtime - t_mdc < 400) mdio_errors = mdio_errors + 1;                 // 2.5 MHz
        if (!mdio_drive && $realtime - t_mdio < 10) mdio_errors = mdio_errors + 1;  // set-up
        t_mdc = $realtime;
        if (mdio_bit < 0) begin
            if (mdio) mdio_ones = mdio_ones + 1;
            else begin
                if (mdio_ones < 32) mdio_errors = mdio_errors + 1;
                mdio_bit = 1; mdio_ones = 0; mdio_shift = 32'd0;
            end
        end else begin
            mdio_shift = {mdio_shift[30:0], mdio};
            mdio_bit = mdio_bit + 1;
            // 14 bits: 01, opcode, PHY address, register address
            if (mdio_bit == 14) mdio_hit = mdio_shift[13:0] >> 5 == {2'b01, 2'b10, 5'd1};
            if (mdio_hit) begin     // read: 0 in the second turnaround bit, then the data
                if (mdio_bit == 15) begin mdio_out <= #300 1'b0; mdio_drive <= #300 1'b1; end
                if (mdio_bit >= 16 && mdio_bit < 32)
                    mdio_out <= #300 mdio_regs[mdio_shift[mdio_bit - 14 +: 5]][31 - mdio_bit];
                if (mdio_bit == 32) mdio_drive <= #300 1'b0;
            end
            if (mdio_bit == 32) begin
                if (mdio_shift[31:23] == {2'b01, 2'b01, 5'd1}) mdio_regs[mdio_shift[22:18]] = mdio_shift[15:0];
                mdio_bit = -1; mdio_hit = 1'b0;
            end
        end
    end
endmodule

`default_nettype wire
