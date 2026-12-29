// Bench for pem_programmer against the blocks it really talks to: serial pins ->
// uart_controller -> pem_programmer -> pem_engine. The hookup here is the one
// pem_system needs. Link CSR and FIFO inputs of the engine are tied off.
`default_nettype none

module pem_programmer_tb #(
    parameter int CLK_PER_BIT    = 16,
    parameter int TIMEOUT_CYCLES = 2000
) (
    input  logic clk,
    input  logic rst,           // active-high, synchronous, as in pem_system
    input  logic uart_rx,
    output logic uart_tx,
    output logic pkt_timeout,
    output logic bad_cmd
);
    logic [7:0]  rx_data, tx_data, csr_addr;
    logic        rx_ready, tx_valid, tx_busy, csr_we, imem_we;
    logic [4:0]  imem_addr;
    logic [15:0] csr_din, csr_dout, imem_din;

    uart_controller #(.CLK_PER_BIT(CLK_PER_BIT)) u_uart (
        .clk(clk), .rst(rst), .ares(1'b0),
        .i_uart_rx(uart_rx), .o_uart_tx(uart_tx),
        .i_tx_data(tx_data), .i_tx_en(tx_valid), .o_tx_busy(tx_busy),
        .o_rx_data(rx_data), .o_rx_ready(rx_ready)
    );

    pem_programmer #(.TIMEOUT_CYCLES(TIMEOUT_CYCLES)) u_prog (
        .clk(clk), .rst_n(!rst), .soft_rst(1'b0),
        .uart_rx_data(rx_data), .uart_rx_valid(rx_ready), .uart_rx_ready(),
        .uart_tx_data(tx_data), .uart_tx_valid(tx_valid), .uart_tx_ready(!tx_busy),
        .imem_addr(imem_addr), .imem_din(imem_din), .imem_we(imem_we), .imem_dout(16'd0),
        .csr_addr(csr_addr), .csr_din(csr_din), .csr_we(csr_we), .csr_re(), .csr_dout(csr_dout),
        .pkt_timeout(pkt_timeout), .bad_cmd(bad_cmd)
    );

    pem_engine #(
        .NUM_CORES(4), .NUM_PHY(18), .PHY_TYPES({{8{2'b11}}, {4{2'b10}}, {6{2'b01}}})
    ) u_engine (
        .clk(clk), .rst(rst),
        .i_csr_addr(csr_addr), .i_csr_din(csr_din), .i_csr_wren(csr_we), .o_csr_dout(csr_dout),
        .o_all_cores_halted(),
        .i_imem_addr(imem_addr), .i_imem_din(imem_din), .i_imem_wren(imem_we),
        .i_tx_fifo_data(32'd0), .i_tx_fifo_valid(4'd0), .o_tx_fifo_ready(), .o_tx_fallback_event(),
        .o_rx_fifo_data(), .o_rx_fifo_valid(), .i_rx_fifo_ready(4'd0), .o_rx_drop_event(),
        .o_soft_reset(),
        .o_link_csr_addr(), .o_link_csr_din(), .o_link_csr_wren(),
        .i_link_csr_dout(16'd0), .i_link_csr_error(1'b0),
        .i_phy_in(18'd0), .o_phy_out(), .o_phy_outen()
    );
endmodule

`default_nettype wire
