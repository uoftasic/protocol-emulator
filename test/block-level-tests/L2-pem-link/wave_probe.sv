// Waveform dump module for the pem_link block-level bench.
//
// Compiled in only when the bench is built with WAVES=1. cocotb drives pem_link
// directly (there is no testbench wrapper, matching the other block-level
// tests), so no module exists to host $dumpvars. This provides one, elaborated
// as a second top alongside the DUT via iverilog's -s flag.
//
// The dump lands in the directory make was run from, as pem_link.fst.

`timescale 1ns / 1ps
`default_nettype none

module pem_link_waves;

    initial begin
        $dumpfile("pem_link.fst");
        // 0 = the whole hierarchy below pem_link, so the sub-blocks' internal
        // state (parser FSM, E[s], nack_sent, clk1_hold) is visible even though
        // the bench itself never reads it.
        $dumpvars(0, pem_link);
    end

endmodule

`default_nettype wire
