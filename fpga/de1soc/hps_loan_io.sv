`default_nettype none

// The pins of the on-board Ethernet PHY (HPS_GPIO14 to 27) for the FPGA fabric, through the loan I/O
// of the HPS. The structure follows what Platform Designer generates: Quartus wants the HPS side in an
// entity of its own. The HPS has to be set up for it as well, see hps/hps_pins.tcl.
module hps_loan_io (
    inout  wire [27:14] pad,
    input  wire [27:14] out,
    input  wire [27:14] oe,
    output wire [27:14] in
);
    wire [28:0] i0, o0, oe0, i1, o1, oe1;
    wire [8:0]  i2, o2, oe2;
    wire [66:0] loan_in;
    assign in = loan_in[27:14];

    cyclonev_hps_interface_loan_io loan_io_inst (
        .loanio_in(loan_in), .loanio_out({39'd0, out, 14'd0}), .loanio_oe({39'd0, oe, 14'd0}),
        .GPIO_IN({i2, i1, i0}), .GPIO_OUT({o2, o1, o0}), .GPIO_OE({oe2, oe1, oe0}));

    hps_loan_border border (
        .pad(pad), .i0(i0), .o0(o0), .oe0(oe0), .i1(i1), .o1(o1), .oe1(oe1), .i2(i2), .o2(o2), .oe2(oe2));
endmodule

module hps_loan_border (
    inout  wire [27:14] pad,
    output wire [28:0]  i0,
    input  wire [28:0]  o0, oe0,
    output wire [28:0]  i1,
    input  wire [28:0]  o1, oe1,
    output wire [8:0]   i2,
    input  wire [8:0]   o2, oe2
);
    wire [28:0] pad_o, pad_oe;
    wire [13:0] floating;

    cyclonev_hps_peripheral_gpio gpio_inst (
        .LOANIO0_I(i0), .LOANIO0_O(o0), .LOANIO0_OE(oe0), .LOANIO1_I(i1), .LOANIO1_O(o1), .LOANIO1_OE(oe1),
        .LOANIO2_I(i2), .LOANIO2_O(o2), .LOANIO2_OE(oe2),
        .GPIO0_PORTA_I({pad, floating}), .GPIO0_PORTA_O(pad_o), .GPIO0_PORTA_OE(pad_oe));

    genvar p;
    generate
        for (p = 14; p < 28; p = p + 1) begin : g_pad
            assign pad[p] = pad_oe[p] ? pad_o[p] : 1'bz;
        end
    endgenerate
endmodule

`default_nettype wire
