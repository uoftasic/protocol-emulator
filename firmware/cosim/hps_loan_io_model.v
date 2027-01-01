// Simulation model of fpga/de1soc/hps_loan_io.sv: plain tri-state pads.
module hps_loan_io (inout wire [27:14] pad, input wire [27:14] out, input wire [27:14] oe, output wire [27:14] in);
    genvar p;
    generate
        for (p = 14; p < 28; p = p + 1) begin : g_pad
            assign pad[p] = oe[p] ? out[p] : 1'bz;
        end
    endgenerate
    assign in = pad;
endmodule
