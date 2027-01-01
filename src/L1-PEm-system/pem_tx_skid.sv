// -----------------------------------------------------------------------------
// pem_tx_skid.sv
// 2-entry buffer between one core's push port (engine o_rx_fifo_*) and the link's
// TX port (pem_link tx_*). pem_system has one per core.
//
// Why: a core's push byte comes out of a long chain inside pem_core. Without this
// buffer it ran straight into the link TX FIFO memory, which is placed far from the
// engine (gds #92: setup -1.74 ns at the slow corner on that path). The buffer
// ends that path at a flop, and the link FIFO is fed from a flop.
//
//   * in_ready is "not full" from cnt, a flop, so the core does not wait on the link.
//   * out_data and out_valid come from flops. A byte leaves when out_ready is high.
//   * One byte per clock gets through: a push and a pop can happen in the same clock.
//   * Nothing is dropped: a push is taken only while in_ready is high. The core only
//     pushes while its ready input is high, so a push is never lost here.
//   * clr empties the buffer one clock after it is seen. pem_link_ctrl registers sm_rst
//     once before it clears the link FIFO, so with clr = link_sm_rst[s] both empty
//     in the same clock and a byte pushed before that clock is dropped, as it was
//     without the buffer.
// -----------------------------------------------------------------------------

`default_nettype none

module pem_tx_skid #(
    parameter int WIDTH = 8
) (
    input  logic             clk,
    input  logic             rst,         // Synchronous, active high
    input  logic             clr,         // Empties the buffer one clock later

    input  logic [WIDTH-1:0] in_data,
    input  logic             in_valid,
    output logic             in_ready,    // Buffer not full

    output logic [WIDTH-1:0] out_data,    // Oldest byte; valid while out_valid = 1
    output logic             out_valid,   // Buffer not empty
    input  logic             out_ready
);

    logic [1:0]       cnt;     // 0, 1 or 2 entries held
    logic [WIDTH-1:0] head;    // oldest entry, drives out_data
    logic [WIDTH-1:0] tail;    // second entry, valid when cnt == 2
    logic             clr_q;

    wire wr = in_valid && (cnt != 2'd2);
    wire rd = out_ready && (cnt != 2'd0);

    always_ff @(posedge clk) begin
        if (rst) begin
            cnt   <= 2'd0;
            clr_q <= 1'b0;
        end else begin
            clr_q <= clr;
            if (clr_q)
                cnt <= 2'd0;
            else
                cnt <= cnt + {1'b0, wr} - {1'b0, rd};
        end
    end

    // Data needs no reset: cnt says which entries are valid.
    always_ff @(posedge clk) begin
        case (cnt)
            2'd0:    if (wr) head <= in_data;
            2'd1:    if (wr && rd) head <= in_data;
                     else if (wr)  tail <= in_data;
            default: if (rd) head <= tail;    // full, so wr is 0
        endcase
    end

    assign in_ready  = (cnt != 2'd2);
    assign out_valid = (cnt != 2'd0);
    assign out_data  = head;

endmodule

`default_nettype wire
