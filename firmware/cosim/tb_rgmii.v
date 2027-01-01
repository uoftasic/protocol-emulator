// RGMII bench: the chip RTL, a PHY model in the 10 Mbit/s mode and the STM32 SPI slaves. With BOARD
// defined, the chip is inside the FPGA wrapper and the PHY is on the pads of the wrapper.
//
// RXC is the PHY's own clock, RXC_PERIOD_PS long and unrelated to the chip clock. All traffic comes
// from and goes to files in the working directory, so the simulation runs without Python in the loop:
//   miso.hex  link bytes the MCU sends, clocked out by SCLK_RX (the DMA)
//   rxd.hex   {RX_CTL, RXD[3:0]} per RXC period, from the PHY
//   mosi.log  every MOSI byte
//   tx.log    one line per frame on TXD: gap before it in clocks, bytes in hex
// The PHY model follows the RGMII 1.3 and 802.3 rules, not the PEm programs.
`default_nettype none
`timescale 1ns / 1ps

module tb_rgmii;
    parameter MISO_DELAY_NS = 22;
    parameter RXC_PERIOD_PS = 400000;
    parameter RXD_SKEW_PS = 500;    // RXD and RX_CTL after RXC, or before it if negative
    localparam MISO_SIZE = 65536, RXD_SIZE = 262144;

    reg  clk = 1'b0;
    reg  rst_n = 1'b0;
    reg  uart_rx = 1'b1;
    reg  miso = 1'b0;
    reg  go = 1'b0;                 // start the traffic
    reg  [3:0] rxd = 4'hD;
    reg  rx_ctl = 1'b0, rxc = 1'b0;
    wire uart_tx, sclk_rx, sclk_tx, mosi, tx_ctl, txc, mdc;
    wire [3:0] txd;
    tri1 mdio;

    always #10 clk = ~clk;

`ifdef BOARD
`define CHIP dut.u_chip
    tri1 scl, sda;                  // must stay quiet: MDIO and TX_CTL share their chip pins
    integer i2c_errors = 0;
    always @(negedge scl, negedge sda) if (go) i2c_errors = i2c_errors + 1;
    wire [3:0] rxd_pad = rxd;
    wire rxc_pad = rxc, rx_ctl_pad = rx_ctl;
    de1soc_top dut (
        .CLOCK_50(clk), .KEY(4'hF), .SW(10'd0), .GPIO_MCU_RST_N(rst_n),
        .GPIO_SCLK_RX(sclk_rx), .GPIO_MISO(miso), .GPIO_SCLK_TX(sclk_tx), .GPIO_MOSI(mosi),
        .GPIO_UART_RX(uart_rx), .GPIO_UART_TX(uart_tx), .ADC_DOUT(1'b1),
        .FPGA_I2C_SCLK(scl), .FPGA_I2C_SDAT(sda),
        .HPS_ENET_GTX_CLK(txc), .HPS_ENET_TX_DATA(txd), .HPS_ENET_TX_EN(tx_ctl),
        .HPS_ENET_RX_CLK(rxc_pad), .HPS_ENET_RX_DATA(rxd_pad), .HPS_ENET_RX_DV(rx_ctl_pad),
        .HPS_ENET_MDC(mdc), .HPS_ENET_MDIO(mdio)
    );
`else
`define CHIP dut
    localparam i2c_errors = 0;
    wire [7:0] uo_out, uio_out, uio_oe;
    assign {txd, mosi, sclk_tx, sclk_rx, uart_tx} = uo_out;
    assign tx_ctl = uio_oe[1] ? uio_out[1] : 1'bz;
    assign txc = uio_oe[2] ? uio_out[2] : 1'bz;
    assign mdc = uio_oe[3] ? uio_out[3] : 1'b0;
    assign mdio = uio_oe[0] ? uio_out[0] : 1'bz;
    tt_um_uoftasic_protocol_emulator dut (
        .ui_in({rxc, rx_ctl, rxd, miso, uart_rx}), .uo_out(uo_out),
        .uio_in({7'd0, mdio}), .uio_out(uio_out), .uio_oe(uio_oe),
        .ena(1'b1), .clk(clk), .rst_n(rst_n)
    );
`endif

    integer mosi_log, tx_log;
    reg [7:0] miso_mem [0:MISO_SIZE-1];
    reg [4:0] rxd_mem [0:RXD_SIZE-1];
    integer   k;
    initial begin
        for (k = 0; k < MISO_SIZE; k = k + 1) miso_mem[k] = 8'h00;
        for (k = 0; k < RXD_SIZE; k = k + 1) rxd_mem[k] = 5'h0D;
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

    // ---- PHY, receive side: a nibble per RXC period, the link state in RXD between frames ----
    integer rxd_pos = 0;
    initial begin
        #3333;
        forever begin
            if (RXD_SKEW_PS < 0) begin next_rxd; #((0.0 - RXD_SKEW_PS) / 1000.0); end
            rxc = 1'b1;
            if (RXD_SKEW_PS >= 0) begin #(RXD_SKEW_PS / 1000.0); next_rxd; end
            #(RXC_PERIOD_PS / 2000.0 - (RXD_SKEW_PS > 0 ? RXD_SKEW_PS : 0) / 1000.0) rxc = 1'b0;
            #(RXC_PERIOD_PS / 2000.0 - (RXD_SKEW_PS < 0 ? -RXD_SKEW_PS : 0) / 1000.0);
        end
    end
    task next_rxd;
        if (go) begin
            {rx_ctl, rxd} = rxd_mem[rxd_pos];
            rxd_pos = rxd_pos + 1;
        end
    endtask

    // ---- PHY, transmit side: samples at the rising edge of TXC ----
    integer   tx_errors = 0, tx_frames = 0, txc_errors = 0;
    integer   tx_nibble = 0, tx_gap = 0;
    reg       tx_was = 1'b0, txc_on = 1'b0;
    reg [3:0] tx_low = 4'h0;
    realtime  t_txc = 0, t_txd = 0, t_fall = 0, setup_min = 1000, hold_min = 1000;
    always @(txd, tx_ctl) begin
        if (txc_on && go && $realtime - t_txc < hold_min) hold_min = $realtime - t_txc;
        if (txc_on && go && $realtime - t_fall < hold_min) hold_min = $realtime - t_fall;
        t_txd = $realtime;
    end
    always @(negedge txc) begin                     // TX_CTL is sampled here too: no error
        if (txc_on && tx_ctl !== tx_was) tx_errors = tx_errors + 1;
        if (txc_on && ($realtime - t_txc < 160 || $realtime - t_txc > 240)) txc_errors = txc_errors + 1;
        t_fall = $realtime;
    end
    always @(posedge txc) if (rst_n) begin
        if (txc_on && ($realtime - t_txc < 399.9 || $realtime - t_txc > 400.1)) txc_errors = txc_errors + 1;
        if (go && $realtime - t_txd < setup_min) setup_min = $realtime - t_txd;
        t_txc = $realtime;
        txc_on = 1'b1;
        if (tx_ctl === 1'b1) begin
            if (!tx_was) begin
                tx_nibble = 0;
                $fwrite(tx_log, "%0d ", tx_gap * 20);
            end
            if (tx_nibble % 2) $fwrite(tx_log, "%x%x", txd, tx_low);
            tx_low = txd;
            tx_nibble = tx_nibble + 1;
            tx_gap = 0;
        end else begin
            if (tx_was) begin
                if (tx_nibble % 2) tx_errors = tx_errors + 1;
                $fwrite(tx_log, "\n");
                tx_frames = tx_frames + 1;
            end
            tx_gap = tx_gap + 1;
        end
        tx_was = tx_ctl === 1'b1;
    end
    // ---- Margins in the link FIFOs, 8 bytes each ----
    // TX must not run empty in a frame. The last 10 bytes are left out: there it drains.
    // RX must have room for each byte the program pushes.
    wire [3:0] tx_level = `CHIP.u_system.u_link.st_rx_level[3:0];     // SM 0, from the MCU
    wire [3:0] rx_level = `CHIP.u_system.u_link.st_tx_level[7:4];     // SM 1, to the MCU
    reg [39:0] tx_history = 40'd0;
    integer    tx_level_min = 99, rx_level_max = 0;      // 99: not measured
    always @(negedge txc) if (go && tx_was && tx_nibble % 2) begin
        if (tx_nibble > 36 && tx_history[39:36] < tx_level_min) tx_level_min = tx_history[39:36];
        tx_history = {tx_history[35:0], tx_level};
    end
    always @(negedge clk) if (go && rx_level > rx_level_max) rx_level_max = rx_level;
    // ---- PHY, management: address 1. Register 2/3 identify a KSZ9021. ----
    integer    mdio_errors = 0, mdio_ones = 0, mdio_bit = -1;
    reg [15:0] mdio_regs [0:31];
    reg [31:0] mdio_shift = 32'd0;
    reg        mdio_drive = 1'b0, mdio_out = 1'b1, mdio_hit = 1'b0;
    realtime   t_mdc = 0, t_mdio = 0;
    assign mdio = mdio_drive ? mdio_out : 1'bz;
    initial begin
        for (k = 0; k < 32; k = k + 1) mdio_regs[k] = 16'h0000;
        mdio_regs[1] = 16'h7809;
        mdio_regs[2] = 16'h0022;
        mdio_regs[3] = 16'h1611;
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
