// =============================================================================
// pem_fifo : small synchronous FIFO, ready/valid on both sides,
// first-word-fall-through (out_data is valid whenever out_valid is high).
// DEPTH must be a power of 2 and >= 2.
// =============================================================================

module pem_fifo #(
    parameter int unsigned WIDTH = 8,
    parameter int unsigned DEPTH = 8
) (
    input  logic                clk,
    input  logic                rst_n,
    input  logic                soft_rst,       // sync flush

    input  logic [WIDTH-1:0]    in_data,
    input  logic                in_valid,
    output logic                in_ready,

    output logic [WIDTH-1:0]    out_data,
    output logic                out_valid,
    input  logic                out_ready
);

    localparam int unsigned AW = $clog2(DEPTH);

    logic [WIDTH-1:0]   mem [DEPTH];
    logic [AW:0]        wr_ptr, rd_ptr;     // extra MSB distinguishes full/empty
    logic               full, empty, push, pop;

    assign empty = (wr_ptr == rd_ptr);
    assign full  = (wr_ptr[AW] != rd_ptr[AW]) && (wr_ptr[AW-1:0] == rd_ptr[AW-1:0]);

    assign in_ready  = !full;
    assign out_valid = !empty;
    assign out_data  = mem[rd_ptr[AW-1:0]];

    assign push = in_valid  && in_ready;
    assign pop  = out_valid && out_ready;

    always_ff @(posedge clk or negedge rst_n) begin
        if (!rst_n) begin
            wr_ptr <= '0;
            rd_ptr <= '0;
        end
        else if (soft_rst) begin
            wr_ptr <= '0;
            rd_ptr <= '0;
        end
        else begin
            if (push) wr_ptr <= wr_ptr + 1'b1;
            if (pop)  rd_ptr <= rd_ptr + 1'b1;
        end
    end

    // Storage: no reset needed (contents only visible when out_valid)
    always_ff @(posedge clk) begin
        if (push) begin
            mem[wr_ptr[AW-1:0]] <= in_data;
        end
    end

endmodule
