// -----------------------------------------------------------------------------
// pem_link_stub.sv
// PLACEHOLDER for the PEm Link IP (pem_link). Not the real design.
//
// The real module lives on origin/L2/pem-link (src/pem_link.sv). This stub
// keeps the same module name, parameter and port list so the L1 top can be
// elaborated and synthesized before the IP is delivered. Every output is tied
// to 0 and every input is absorbed by _unused.
//
// When the PEm Link IP arrives: delete this file and add the real sources.
// Do not edit the real Link RTL to match this stub.
// -----------------------------------------------------------------------------

`default_nettype none

/* verilator lint_off DECLFILENAME */
module pem_link #(
    parameter N = 4                         // Number of SMs served (1-4; record header has a 2-bit SM index)
) (
    // ---------------- System ----------------
    input  wire           clk,              // System clock, same domain as the SMs (default 50 MHz)
    input  wire           rst_n,            // Asynchronous reset, active low

    // ---------------- MCU side (SPI pins) ----------------
    output wire           sclk_rx,          // CLK1: clock for MISO; may be paused (held low) in mode 1
    input  wire           miso,             // Serial data MCU -> PEm (RX direction)
    output wire           sclk_tx,          // CLK2: clock for MOSI; identical to sclk_rx in mode 0
    output wire           mosi,             // Serial data PEm -> MCU (TX direction)

    // ---------------- SM side: RX (link -> SM) ----------------
    output wire [8*N-1:0] rx_data,          // Head byte of RX FIFO[s]
    output wire [N-1:0]   rx_valid,         // RX FIFO[s] is non-empty
    input  wire [N-1:0]   rx_ready,         // SM s pulls one byte this cycle

    // ---------------- SM side: TX (SM -> link) ----------------
    input  wire [8*N-1:0] tx_data,          // Byte pushed by SM s into TX FIFO[s]
    input  wire [N-1:0]   tx_valid,         // SM s presents a byte this cycle
    output wire [N-1:0]   tx_ready,         // TX FIFO[s] is not full

    // ---------------- CSR configuration inputs ----------------
    input  wire           cfg_link_en,      // Link enable; rise latches mode/sclk_sel/miso_dly and starts, fall stops and flushes
    input  wire           cfg_mode,         // 0 = predictive, 1 = pull; latched on link_en rise
    input  wire [1:0]     cfg_sclk_sel,     // SCLK divider: 0=/4, 1=/8, 2=/16, 3=/32; latched on link_en rise
    input  wire [1:0]     cfg_miso_dly,     // MISO sample delay: sample k clk after each CLK1 falling edge, k = 1-3 (0 -> 1); latched on link_en rise
    input  wire [3:0]     cfg_tx_batch,     // TX batch threshold, 1-8 bytes (0 -> 1, >8 -> 8) (not latched)
    input  wire [7:0]     cfg_tx_age,       // Max wait in TX FIFO before sending below tx_batch, in MOSI byte times; 0 = send at once (not latched)
    input  wire [8*N-1:0] cfg_ack_every,    // Per-SM ACK byte-count threshold; 0 = no ACK at all for this SM (not latched)
    input  wire [8*N-1:0] cfg_ack_timeout,  // Per-SM ACK timeout in MOSI byte times since the last ACK sent; 0 means 256 (not latched)
    input  wire [N-1:0]   sm_rst,           // Per-SM link reset (CSR per-SM reset OR global soft reset)
    input  wire           clr_hdr_err,      // Single-cycle pulse: clear st_hdr_err
    input  wire [N-1:0]   clr_nack,         // Per-SM single-cycle pulse: clear st_nack_cnt[s]

    // ---------------- CSR status outputs ----------------
    output wire [7:0]     st_hdr_err,       // MISO format-error count, saturates at 255
    output wire [8*N-1:0] st_nack_cnt,      // Per-SM count of NACKs sent, saturating
    output wire [4*N-1:0] st_rx_level,      // RX FIFO[s] occupancy, 0-8 bytes
    output wire [4*N-1:0] st_tx_level       // TX FIFO[s] occupancy, 0-8 bytes
);

    // ---------------- Placeholder body: all outputs tied off ----------------

    assign sclk_rx    = 1'b0;
    assign sclk_tx    = 1'b0;
    assign mosi       = 1'b0;
    assign rx_data    = '0;
    assign rx_valid   = '0;
    assign tx_ready   = '0;
    assign st_hdr_err = '0;
    assign st_nack_cnt = '0;
    assign st_rx_level = '0;
    assign st_tx_level = '0;

    // Absorb every input so lint stays quiet while the stub is in place
    wire _unused = &{clk, rst_n, miso, rx_ready, tx_data, tx_valid,
                     cfg_link_en, cfg_mode, cfg_sclk_sel, cfg_miso_dly,
                     cfg_tx_batch, cfg_tx_age, cfg_ack_every, cfg_ack_timeout,
                     sm_rst, clr_hdr_err, clr_nack, 1'b0};

endmodule
/* verilator lint_on DECLFILENAME */

`default_nettype wire
