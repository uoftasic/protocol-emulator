`default_nettype none

module gpio_mapping_table_array_tb #(
    parameter int                          NUM_CORES = 4,
    parameter int                          NUM_PHY   = 18,
    parameter logic [2 * NUM_PHY - 1:0]    PHY_TYPES = '0
) (
    input  logic                           clk,
    input  logic                           rst,

    input  logic [4:0]                     i_csr_addr,
    input  logic [15:0]                    i_csr_din,
    input  logic                           i_csr_wren,
    output logic [15:0]                    o_csr_dout,
    output logic                           o_csr_error,

    input  logic                           i_map_write_allowed,
    output logic                           o_mapping_hold,

    input  logic [NUM_PHY - 1:0]           i_phy_in,
    output logic [NUM_PHY - 1:0]           o_phy_out,
    output logic [NUM_PHY - 1:0]           o_phy_outen,

    output logic [NUM_CORES * 8 - 1:0]     o_virt_in,
    output logic [NUM_CORES * 8 - 1:0]     o_array_virt_in,   // o_virt_in registered once, as in pem_engine
    output logic [NUM_CORES * 8 - 1:0]     o_array_virt_out,
    output logic [NUM_CORES * 8 - 1:0]     o_array_virt_outen,

    input  logic                           i_global_freeze,
    input  logic [NUM_CORES - 1:0]         i_core_soft_reset,

    input  logic [3:0]                     i_core_csr_addr,
    input  logic [15:0]                    i_core_csr_din,
    input  logic [NUM_CORES - 1:0]         i_core_csr_wren,
    output logic [NUM_CORES * 16 - 1:0]    o_core_csr_dout,
    output logic [NUM_CORES - 1:0]         o_core_csr_error,

    output logic [NUM_CORES * 5 - 1:0]     o_imem_addr,
    input  logic [NUM_CORES * 16 - 1:0]    i_imem_din,

    input  logic [NUM_CORES * 8 - 1:0]     i_tx_fifo_data,
    input  logic [NUM_CORES - 1:0]         i_tx_fifo_valid,
    output logic [NUM_CORES - 1:0]         o_tx_fifo_ready,

    input  logic [NUM_CORES - 1:0]         i_rx_fifo_ready,
    output logic [NUM_CORES * 8 - 1:0]     o_rx_fifo_data,
    output logic [NUM_CORES - 1:0]         o_rx_fifo_valid
);

    gpio_mapping_table #(
        .NUM_CORES(NUM_CORES),
        .NUM_PHY  (NUM_PHY),
        .PHY_TYPES(PHY_TYPES)
    ) u_mapping_table (
        .clk                (clk),
        .rst                (rst),

        .i_csr_addr         (i_csr_addr),
        .i_csr_din          (i_csr_din),
        .i_csr_wren         (i_csr_wren),
        .o_csr_dout         (o_csr_dout),
        .o_csr_error        (o_csr_error),

        .i_map_write_allowed(i_map_write_allowed),
        .o_mapping_hold     (o_mapping_hold),

        .i_phy_in           (i_phy_in),
        .o_phy_out          (o_phy_out),
        .o_phy_outen        (o_phy_outen),

        .i_virt_out         (o_array_virt_out),
        .i_virt_outen       (o_array_virt_outen),
        .o_virt_in          (o_virt_in)
    );

    // Same virtual input register as pem_engine (virt_in_q): the core array sees the GMT
    // output one clock later.
    always_ff @(posedge clk) begin
        if (rst) begin
            o_array_virt_in <= '0;
        end else begin
            o_array_virt_in <= o_virt_in;
        end
    end

    pem_core_array #(
        .NUM_CORES     (NUM_CORES),
        .NUM_SYNC_FLAGS(8)
    ) u_array (
        .clk                 (clk),
        .rst                 (rst),
        .i_soft_reset        (i_core_soft_reset),
        .i_halt_req          ({NUM_CORES{i_global_freeze || o_mapping_hold}}),

        .i_csr_addr          (i_core_csr_addr),
        .i_csr_din           (i_core_csr_din),
        .i_csr_wren          (i_core_csr_wren),
        .o_csr_dout          (o_core_csr_dout),
        .o_csr_error         (o_core_csr_error),

        .o_imem_addr         (o_imem_addr),
        .i_imem_din          (i_imem_din),

        .i_tx_fifo_data      (i_tx_fifo_data),
        .i_tx_fifo_valid     (i_tx_fifo_valid),
        .o_tx_fifo_ready     (o_tx_fifo_ready),
        .o_tx_fallback_event (),

        .o_rx_fifo_data      (o_rx_fifo_data),
        .o_rx_fifo_valid     (o_rx_fifo_valid),
        .i_rx_fifo_ready     (i_rx_fifo_ready),
        .o_rx_drop_event     (),

        .i_virt_in           (o_array_virt_in),
        .o_virt_out          (o_array_virt_out),
        .o_virt_outen        (o_array_virt_outen),

        .i_sync_csr_addr     (2'd0),
        .i_sync_csr_din      (16'd0),
        .i_sync_csr_wren     (1'b0),
        .o_sync_csr_dout     (),
        .o_sync_csr_error    ()
    );

endmodule

`default_nettype wire

