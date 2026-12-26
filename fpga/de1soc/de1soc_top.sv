// -----------------------------------------------------------------------------
// de1soc_top.sv
// DE1-SoC wrapper around the unmodified Tiny Tapeout top level
// (tt_um_uoftasic_protocol_emulator, src/project.v).
//
// Everything FPGA-specific lives here; nothing under src/ is changed.
//
//   CLOCK_50        -> clk (50 MHz, the design clock, no PLL)
//   KEY[0]          -> rst_n (active low), ANDed with the MCU reset line
//   SW[5:0]         -> ui_in[7:2] (PHY 0-5)
//   LEDR[7:0]       <- uo_out
//   LEDR[8]         <- design is out of reset
//   LEDR[9]         <- clock heartbeat, about 1.5 Hz
//   GPIO_0[26..32]  <-> STM32 (see the localparams below and README.md)
// -----------------------------------------------------------------------------

`default_nettype none

module de1soc_top (
    input  wire        CLOCK_50,
    input  wire [3:0]  KEY,
    input  wire [9:0]  SW,
    output wire [9:0]  LEDR,
    output wire [6:0]  HEX0,
    output wire [6:0]  HEX1,
    output wire [6:0]  HEX2,
    output wire [6:0]  HEX3,
    output wire [6:0]  HEX4,
    output wire [6:0]  HEX5,

    // GPIO_0 header, one port per wire to the MCU. Names are from the chip's side.
    output wire        GPIO_SCLK_RX,    // GPIO_0[26]  uo_out[1]
    input  wire        GPIO_MISO,       // GPIO_0[27]  ui_in[1]
    output wire        GPIO_SCLK_TX,    // GPIO_0[28]  uo_out[2]
    output wire        GPIO_MOSI,       // GPIO_0[29]  uo_out[3]
    input  wire        GPIO_UART_RX,    // GPIO_0[30]  ui_in[0], from the MCU TX
    output wire        GPIO_UART_TX,    // GPIO_0[31]  uo_out[0], to the MCU RX
    input  wire        GPIO_MCU_RST_N   // GPIO_0[32]  reset from the MCU, active low
);

    wire [7:0] ui_in;
    wire [7:0] uo_out;
    wire [7:0] uio_in;
    wire [7:0] uio_out;
    wire [7:0] uio_oe;

    // The MCU line has a weak pull-up (see create_project.tcl), so an unconnected or
    // unpowered MCU does not hold the design in reset. pem_system synchronizes rst_n.
    wire rst_n = KEY[0] & GPIO_MCU_RST_N;

    // uart_controller samples i_uart_rx directly in its FSM. The MCU's UART is
    // asynchronous to CLOCK_50, and Quartus re-encodes the FSM (one-hot), so the line is
    // synchronized here. It adds two clocks (40 ns) to an 8.68 us bit.
    reg [1:0] uart_rx_sync = 2'b11;
    always @(posedge CLOCK_50) uart_rx_sync <= {uart_rx_sync[0], GPIO_UART_RX};

    // MISO is NOT synchronized: miso_dly counts clocks from the SCLK falling edge to the
    // sample, so extra flops here would shift the window being measured.
    assign ui_in = {SW[5:0], GPIO_MISO, uart_rx_sync[1]};

    // PHY 10-17 are not brought out. A driven pin reads back its own output, as a pad does.
    assign uio_in = uio_out & uio_oe;

    tt_um_uoftasic_protocol_emulator u_chip (
        .ui_in   (ui_in),
        .uo_out  (uo_out),
        .uio_in  (uio_in),
        .uio_out (uio_out),
        .uio_oe  (uio_oe),
        .ena     (1'b1),
        .clk     (CLOCK_50),
        .rst_n   (rst_n)
    );

    assign GPIO_UART_TX = uo_out[0];
    assign GPIO_SCLK_RX = uo_out[1];
    assign GPIO_SCLK_TX = uo_out[2];
    assign GPIO_MOSI    = uo_out[3];

    reg [24:0] heartbeat = 25'd0;
    always @(posedge CLOCK_50) heartbeat <= heartbeat + 25'd1;

    assign LEDR = {heartbeat[24], rst_n, uo_out};

    // Seven-segment displays are active low: all off
    assign HEX0 = 7'h7F;
    assign HEX1 = 7'h7F;
    assign HEX2 = 7'h7F;
    assign HEX3 = 7'h7F;
    assign HEX4 = 7'h7F;
    assign HEX5 = 7'h7F;

    wire _unused = &{KEY[3:1], SW[9:6], 1'b0};

endmodule

`default_nettype wire
