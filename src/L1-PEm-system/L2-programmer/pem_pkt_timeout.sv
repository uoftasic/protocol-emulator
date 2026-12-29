// =============================================================================
// pem_pkt_timeout : drops a partially received packet after TIMEOUT_CYCLES
// clocks with no new byte. `expired` is a 1-cycle pulse.
// =============================================================================

module pem_pkt_timeout #(
    parameter int unsigned TIMEOUT_CYCLES = 1_000_000
) (
    input  logic    clk,
    input  logic    rst_n,
    input  logic    soft_rst,
    input  logic    armed,      // a partial packet is being held
    input  logic    kick,       // a byte was accepted -> restart the window
    output logic    expired
);

    localparam int unsigned CW = (TIMEOUT_CYCLES > 2) ? $clog2(TIMEOUT_CYCLES) : 1;
    localparam logic [CW-1:0] LAST = CW'(TIMEOUT_CYCLES - 1);

    logic [CW-1:0] count;

    assign expired = armed && !kick && (count == LAST);

    always_ff @(posedge clk or negedge rst_n) begin
        if (!rst_n) begin
            count <= '0;
        end
        else if (soft_rst || !armed || kick || expired) begin
            count <= '0;
        end
        else begin
            count <= count + 1'b1;
        end
    end

endmodule
