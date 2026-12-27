// I2C slave bench: the DE1-SoC wrapper with the chip RTL, an external I2C master on the wires of
// the MCU (PHY 16 high), and the STM32 SPI slaves of the link. The bus checks do not depend on the
// program: every change of SDA with SCL high must be a START or STOP of the master.
`default_nettype none
`timescale 1ns / 1ps

module tb_i2c_slave;
    parameter MISO_DELAY_NS = 22;

    reg  clk = 1'b0, rst_n = 1'b0, uart_rx = 1'b1, miso = 1'b0;
    reg  m_scl = 1'b1, m_sda = 1'b1;    // the master: 0 pulls low
    reg  m_cond = 1'b0;                 // the master makes a START or STOP now
    wire uart_tx, sclk_rx, sclk_tx, mosi, scl_in, sda_in;
    tri1 scl, sda;

    always #10 clk = ~clk;

    de1soc_top dut (
        .CLOCK_50(clk), .KEY(4'hF), .SW(10'd0), .LEDR(), .HEX0(), .HEX1(), .HEX2(), .HEX3(),
        .HEX4(), .HEX5(),
        .GPIO_SCLK_RX(sclk_rx), .GPIO_MISO(miso), .GPIO_SCLK_TX(sclk_tx), .GPIO_MOSI(mosi),
        .GPIO_UART_RX(uart_rx), .GPIO_UART_TX(uart_tx), .GPIO_MCU_RST_N(rst_n),
        .GPIO_SPI_SCLK(scl_wire), .GPIO_SPI_MOSI(sda_wire), .GPIO_SPI_CS_N(scl_in), .GPIO_SPI_MISO(sda_in),
        .ADC_SCLK(), .ADC_DIN(), .ADC_CONVST(), .ADC_DOUT(1'b1),
        .FPGA_I2C_SCLK(scl), .FPGA_I2C_SDAT(sda), .TD_RESET_N()
    );
    wire scl_wire = m_scl, sda_wire = m_sda;

    // ---- STM32 SPI slaves, as in tb_board.v ----
    reg  [7:0] miso_next = 8'h00, tx_shift = 8'h00;
    reg  [2:0] tx_bit = 3'd0;
    always @(negedge sclk_rx) if (rst_n) begin
        tx_shift = (tx_bit == 3'd7) ? miso_next : {tx_shift[6:0], 1'b0};
        tx_bit   = tx_bit + 3'd1;
        miso    <= #(MISO_DELAY_NS) tx_shift[7];
    end
    reg  [7:0] rx_shift = 8'h00, mosi_byte = 8'h00;
    reg  [2:0] rx_bit = 3'd0;
    reg        rx_tick = 1'b0;
    always @(posedge sclk_tx) begin
        rx_shift = {rx_shift[6:0], mosi};
        rx_bit   = rx_bit + 3'd1;
        if (rx_bit == 3'd0) begin mosi_byte = rx_shift; rx_tick = ~rx_tick; end
    end

    // ---- Bus checks ----
    wire #2  m_sda_was = m_sda;
    reg      check = 1'b0;
    integer  glitches = 0, held = 0;
    realtime t_sda = 0, t_fall = 0, t_release = 0;
    realtime setup_min = 1.0e6, valid_max = 0, stretch_max = 0;
    always @(sda) if (check) begin
        if (scl === 1'b1 && !m_cond) glitches = glitches + 1;
        // The slave moved SDA with only the master holding SCL low: data valid time. m_sda_was
        // leaves out the edges that the master made itself.
        if (!m_scl && m_sda && m_sda_was && !dut.uio_oe[1] && $realtime - t_fall > valid_max) valid_max = $realtime - t_fall;
        t_sda = $realtime;
    end
    always @(negedge m_scl) t_fall = $realtime;
    always @(posedge m_scl) t_release = $realtime;
    always @(posedge scl) if (check) begin
        if ($realtime - t_sda < setup_min) setup_min = $realtime - t_sda;
        if ($realtime - t_release > 1) held = held + 1;
        if ($realtime - t_release > stretch_max) stretch_max = $realtime - t_release;
    end
endmodule

`default_nettype wire