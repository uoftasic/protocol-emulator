`default_nettype none

module pem_imem #(
    parameter int NUM_CORES = 4
) (
    input  logic                     clk,
    input  logic                     rst,

    input  logic                     i_write_allowed,
    input  logic [4:0]               i_wr_addr,
    input  logic [15:0]              i_wr_din,
    input  logic                     i_wr_en,

    input  logic [NUM_CORES*5-1:0]   i_rd_addr,
    output logic [NUM_CORES*16-1:0]  o_rd_dout
);

    // -------------------- Storage --------------------

    // Contents are not cleared by reset; the firmware loader owns the image.
    logic [15:0] mem_q [32];
    logic        write_accept;

    assign write_accept = i_wr_en && i_write_allowed && !rst;

    always_ff @(posedge clk) begin
        if (write_accept) begin
            mem_q[i_wr_addr] <= i_wr_din;
        end
    end

    // -------------------- Asynchronous per-core read --------------------

    always_comb begin
        for (int core = 0; core < NUM_CORES; core++) begin
            o_rd_dout[core*16 +: 16] = mem_q[i_rd_addr[core*5 +: 5]];
        end
    end

endmodule

`default_nettype wire

