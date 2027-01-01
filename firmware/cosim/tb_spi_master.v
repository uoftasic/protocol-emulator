// SPI master bench: the DE1-SoC wrapper with the chip RTL, an external SPI slave on the four
// wires of the SPI port, and the STM32 SPI slaves of the link.
//
// The slave follows the SPI rules, not the PEm program: it shifts on one edge, samples on the
// other, and counts what is not allowed (errors).
//   miso.hex   link bytes the MCU sends        mosi.log   link bytes the MCU receives
//   slave.hex  bytes the slave sends           slave.log  one line of bytes per frame it receives
`default_nettype none
`timescale 1ns / 1ps

module tb_spi_master;
    parameter SLAVE_DELAY_NS = 40;  // clock to MISO of the slave, with the wires
    localparam MISO_DELAY_NS = 22;  // STM32 on the link
    localparam SIZE = 8192;

    reg  clk = 1'b0, rst_n = 1'b0, uart_rx = 1'b1, link_miso = 1'b0;
    reg  go = 1'b0;
    reg  cpol = 1'b0, cpha = 1'b0;
    wire uart_tx, sclk_rx, sclk_tx, link_mosi;
    tri1 sclk, mosi, cs_n, miso;

    always #10 clk = ~clk;

    de1soc_top dut (
        .CLOCK_50(clk), .KEY(4'hF), .SW(10'd0), .LEDR(), .HEX0(), .HEX1(), .HEX2(), .HEX3(),
        .HEX4(), .HEX5(),
        .GPIO_SCLK_RX(sclk_rx), .GPIO_MISO(link_miso), .GPIO_SCLK_TX(sclk_tx), .GPIO_MOSI(link_mosi),
        .GPIO_UART_RX(uart_rx), .GPIO_UART_TX(uart_tx), .GPIO_MCU_RST_N(rst_n),
        .GPIO_SPI_SCLK(sclk), .GPIO_SPI_MOSI(mosi), .GPIO_SPI_CS_N(cs_n), .GPIO_SPI_MISO(miso),
        .ADC_SCLK(), .ADC_DIN(), .ADC_CONVST(), .ADC_DOUT(1'b1),
        .FPGA_I2C_SCLK(), .FPGA_I2C_SDAT(), .TD_RESET_N()
    );

    integer mosi_log, slave_log, k;
    reg [7:0] miso_mem [0:SIZE-1], slave_mem [0:SIZE-1];
    initial begin
        for (k = 0; k < SIZE; k = k + 1) begin miso_mem[k] = 8'h00; slave_mem[k] = 8'h00; end
        mosi_log = $fopen("mosi.log", "w");
        slave_log = $fopen("slave.log", "w");
        @(posedge go);
        $readmemh("miso.hex", miso_mem);
        $readmemh("slave.hex", slave_mem);
        @(negedge go);
        $fflush(mosi_log);
        $fflush(slave_log);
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

    // ---- External SPI slave ----
    integer   errors = 0, frames = 0, bits = 0, pos = 0;
    realtime  t_edge = 0, t_sample = -1.0e6, t_mosi = 0, t_cs = 0;
    realtime  setup_min = 1.0e6, hold_min = 1.0e6, period_min = 1.0e6;
    reg [7:0] in = 8'h00, out = 8'h00;
    reg       miso_out = 1'b1, active = 1'b0;
    assign miso = active ? miso_out : 1'bz;

    task drive; begin       // next bit after the shifting edge
        out = bits % 8 == 0 ? slave_mem[pos + bits / 8] : {out[6:0], 1'b0};
        miso_out <= #(SLAVE_DELAY_NS) out[7];
    end endtask
    always @(cs_n) if (go) begin
        if (sclk !== cpol) errors = errors + 1;                         // the clock must be idle
        if (!cs_n) begin
            if ($realtime - t_cs < 100) errors = errors + 1;            // high time
            active <= #(SLAVE_DELAY_NS) 1'b1;
            bits = 0;
            if (!cpha) drive;
        end else begin
            active <= #(SLAVE_DELAY_NS) 1'b0;
            if ($realtime - t_edge < 20) errors = errors + 1;
            if (bits == 0 || bits % 8 != 0) errors = errors + 1;        // whole bytes
            pos = pos + bits / 8;
            frames = frames + 1;
            $fwrite(slave_log, "\n");
        end
        t_cs = $realtime;
    end
    always @(mosi) begin
        if (go && !cs_n && $realtime - t_sample < hold_min) hold_min = $realtime - t_sample;
        t_mosi = $realtime;
    end
    always @(sclk) if (go && !cs_n) begin
        if ($realtime - t_cs < 40 || $realtime - t_edge < 40) errors = errors + 1;
        t_edge = $realtime;
        if ((sclk != cpol) != cpha) begin           // sampling edge
            in = {in[6:0], mosi};
            if ($realtime - t_mosi < setup_min) setup_min = $realtime - t_mosi;
            if (bits % 8 != 0 && $realtime - t_sample < period_min) period_min = $realtime - t_sample;
            t_sample = $realtime;
            bits = bits + 1;
            if (bits % 8 == 0) $fwrite(slave_log, "%02x", in);
        end else if (cpha || bits > 0) drive;       // shifting edge
    end
endmodule

`default_nettype wire