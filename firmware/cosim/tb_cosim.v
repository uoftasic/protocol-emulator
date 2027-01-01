// Co-simulation bench: the real chip RTL against the C protocol layer.
//
// The two STM32 SPI slaves are modelled here, so Python only runs once per SPI byte:
//   * MISO changes MISO_DELAY_NS after each SCLK_RX falling edge (STM32 tv(SO), pads, wires)
//   * miso_next is taken at each byte boundary, as DR is by the SPI shift register
//   * MOSI is sampled on SCLK_TX rising edges; rx_tick toggles for each received byte
`default_nettype none
`timescale 1ns / 1ps

module tb_cosim;
    parameter MISO_DELAY_NS = 22;

    reg  clk = 1'b0;
    reg  rst_n = 1'b0;
    reg  uart_rx = 1'b1;
    reg  miso = 1'b0;
    wire [7:0] uo_out;
    wire uart_tx = uo_out[0];
    wire sclk_rx = uo_out[1];
    wire sclk_tx = uo_out[2];
    wire mosi    = uo_out[3];

    always #10 clk = ~clk;

    tt_um_uoftasic_protocol_emulator dut (
        .ui_in({6'd0, miso, uart_rx}), .uo_out(uo_out), .uio_in(8'd0), .uio_out(), .uio_oe(),
        .ena(1'b1), .clk(clk), .rst_n(rst_n)
    );

    reg  [7:0] miso_next = 8'h00;
    reg  [7:0] tx_shift = 8'h00;
    reg  [2:0] tx_bit = 3'd0;
    // The X to 0 change when reset is applied also counts as a negedge: ignore it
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
endmodule

`default_nettype wire
