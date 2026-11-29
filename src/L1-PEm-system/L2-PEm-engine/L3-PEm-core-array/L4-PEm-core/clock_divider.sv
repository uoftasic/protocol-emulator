// clock_divider.sv - fractional clock-enable generator for the PEm core (L4).
//
// Emits a one-cycle pulse on clk_en once every (divisor / 16) enabled clocks
// on average.
//
//   divisor  : UQ12.4 unsigned (12 integer bits, 4 fractional bits), so
//              0x0010 = 1.0, 0x0018 = 1.5, 0x0028 = 2.5. Values below 1.0 are
//              clamped to 1.0 as a safety net (the core already rejects them).
//   i_enable : run/pause from the core. While low, the phase holds and
//              clk_en is low; the phase resumes where it left off.
//   rst      : synchronous, active high, and has priority over i_enable.
//              The core drives it on full reset, core soft reset, and any
//              accepted CLKDIV write.
//
// Each enabled clock the accumulator gains 1.0. When the sum reaches the
// divisor, clk_en pulses and the divisor is subtracted. The leftover fraction
// carries over, which is how fractional divisors work. clk_en is combinational
// off the registered phase, the divisor input and i_enable.
//
// Timing matches the core's test-only divider model (phase resets to 0 and
// the compare is (phase + 1.0) >= divisor), so the first pulse after reset at
// divisor 1.0 is on the first enabled clock.

`default_nettype none

module clock_divider (
    input  logic        clk,
    input  logic        rst,
    input  logic        i_enable,
    input  logic [15:0] divisor,
    output logic        clk_en
);

    localparam logic [16:0] ONE = 17'h00010;  // 1.0 in Q.4

    logic [15:0] phase;      // leftover fraction between enabled clocks (UQ12.4)
    logic [15:0] div_eff;    // divisor, clamped to >= 1.0
    logic [16:0] sum;        // phase + 1.0 (one extra bit so it cannot overflow)
    logic [15:0] remainder;  // sum - div_eff (only used when clk_en is high)

    assign div_eff   = (divisor < 16'h0010) ? 16'h0010 : divisor;
    assign sum       = {1'b0, phase} + ONE;
    assign clk_en    = !rst && i_enable && (sum >= {1'b0, div_eff});
    assign remainder = sum[15:0] - div_eff;

    always_ff @(posedge clk) begin
        if (rst)           phase <= 16'd0;
        else if (i_enable) phase <= clk_en ? remainder : sum[15:0];
    end

endmodule

`default_nettype wire