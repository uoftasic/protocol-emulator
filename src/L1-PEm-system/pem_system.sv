// -----------------------------------------------------------------------------
// pem_system.sv
// L1 top of the PEm system: reset synchronizer, PEm engine, PEm Link and UART.
//
// Connectivity
//   * PHY pins        <-> pem_engine GPIO mapping table (i_phy_in / o_phy_out / o_phy_outen)
//   * SPI pins        <-> pem_link (stub until the PEm Link IP is delivered)
//   * pem_link        <-> pem_engine core-array TX/RX FIFOs (direction swap, see below)
//   * UART            -> uart_controller -> pem_programmer (u_prog) -> engine CSR/IMEM ports
//
// Resets
//   * i_rst_n is the raw Tiny Tapeout reset (active low, asynchronous to clk).
//   * rst is the synchronized, active-high reset used by every L2 block.
// -----------------------------------------------------------------------------

`default_nettype none

module pem_system #(
    parameter int                       NUM_CORES = 4,
    parameter int                       NUM_PHY   = 18,
    // Pin p uses bits [2p+1:2p]: 01 = input-only, 10 = output-only, 11 = bidirectional
    parameter logic [2 * NUM_PHY - 1:0] PHY_TYPES = { {8{2'b11}}, {4{2'b10}}, {6{2'b01}} }
) (
    // ---------------- System ----------------
    input  logic                        clk,
    input  logic                        i_rst_n,        // Raw reset, active low (asynchronous to clk)

    // ---------------- UART ----------------
    input  logic                        i_uart_rx,
    output logic                        o_uart_tx,

    // ---------------- PEm Link SPI pins ----------------
    input  logic                        i_spi_miso,
    output logic                        o_spi_sclk_rx,
    output logic                        o_spi_sclk_tx,
    output logic                        o_spi_mosi,

    // ---------------- PHY pins ----------------
    input  logic [NUM_PHY-1:0]          i_phy_in,
    output logic [NUM_PHY-1:0]          o_phy_out,
    output logic [NUM_PHY-1:0]          o_phy_outen
);

    // -------------------- Reset synchronizer --------------------
    // Two-flop synchronizer. rst_meta may go metastable; rst is the clean,
    // active-high, synchronous reset that L2 requires.
    logic rst_meta;
    logic rst;

    always_ff @(posedge clk) begin
        rst_meta <= !i_rst_n;
        rst      <= rst_meta;
    end

    // -------------------- Internal signals --------------------

    // Engine programmer side (driven by pem_programmer, u_prog)
    logic [15:0]                eng_csr_dout;
    logic                       eng_all_cores_halted;

    logic [7:0]                 prog_csr_addr;
    logic [15:0]                prog_csr_din;
    logic                       prog_csr_wren;
    logic                       prog_csr_re;       // unused: the engine has no read strobe
    logic [4:0]                 prog_imem_addr;
    logic [15:0]                prog_imem_din;
    logic                       prog_imem_wren;
    logic                       prog_pkt_timeout;  // debug pulse, unused
    logic                       prog_bad_cmd;      // debug pulse, unused

    // UART TX request from pem_programmer
    logic [7:0]                 prog_tx_data;
    logic                       prog_tx_en;

    // Engine core-array FIFOs (engine port names; the link side is swapped, see u_link)
    logic [NUM_CORES-1:0]       eng_tx_fifo_ready;
    logic [NUM_CORES-1:0]       eng_tx_fallback_event;
    logic [NUM_CORES*8-1:0]     eng_rx_fifo_data;
    logic [NUM_CORES-1:0]       eng_rx_fifo_valid;
    logic [NUM_CORES-1:0]       eng_rx_drop_event;

    logic                       soft_reset;

    // Engine link CSR bank (stubbed until the Link CSR bank arrives)
    logic [3:0]                 eng_link_csr_addr;
    logic [15:0]                eng_link_csr_din;
    logic                       eng_link_csr_wren;

    // PEm Link
    logic [NUM_CORES*8-1:0]     link_rx_data;     // link RX FIFO head bytes (link -> SM)
    logic [NUM_CORES-1:0]       link_rx_valid;
    logic [NUM_CORES-1:0]       link_tx_ready;    // link TX FIFO not full (SM -> link)
    logic [7:0]                 link_st_hdr_err;
    logic [NUM_CORES*8-1:0]     link_st_nack_cnt;
    logic [NUM_CORES*4-1:0]     link_st_rx_level;
    logic [NUM_CORES*4-1:0]     link_st_tx_level;

    // UART
    logic                       uart_tx_busy;
    logic [7:0]                 uart_rx_data;
    logic                       uart_rx_valid;     // one-clock pulse: uart_rx_data is valid

    // -------------------- PEm engine --------------------

    // Programmer CSR and IMEM ports are driven by pem_programmer (u_prog).
    // Link CSR bank is stubbed: i_link_csr_dout and i_link_csr_error are tied off.
    pem_engine #(
        .NUM_CORES (NUM_CORES),
        .NUM_PHY   (NUM_PHY),
        .PHY_TYPES (PHY_TYPES)
    ) u_engine (
        .clk                  (clk),
        .rst                  (rst),

        .i_csr_addr           (prog_csr_addr),
        .i_csr_din            (prog_csr_din),
        .i_csr_wren           (prog_csr_wren),
        .o_csr_dout           (eng_csr_dout),

        .o_all_cores_halted   (eng_all_cores_halted),

        .i_imem_addr          (prog_imem_addr),
        .i_imem_din           (prog_imem_din),
        .i_imem_wren          (prog_imem_wren),

        // Core-array FIFOs: the link drives the TX side, see the swap note at u_link
        .i_tx_fifo_data       (link_rx_data),
        .i_tx_fifo_valid      (link_rx_valid),
        .o_tx_fifo_ready      (eng_tx_fifo_ready),
        .o_tx_fallback_event  (eng_tx_fallback_event),
        .o_rx_fifo_data       (eng_rx_fifo_data),
        .o_rx_fifo_valid      (eng_rx_fifo_valid),
        .i_rx_fifo_ready      (link_tx_ready),
        .o_rx_drop_event      (eng_rx_drop_event),

        .o_soft_reset         (soft_reset),

        .o_link_csr_addr      (eng_link_csr_addr),
        .o_link_csr_din       (eng_link_csr_din),
        .o_link_csr_wren      (eng_link_csr_wren),
        .i_link_csr_dout      (16'd0),
        .i_link_csr_error     (1'b0),

        .i_phy_in             (i_phy_in),
        .o_phy_out            (o_phy_out),
        .o_phy_outen          (o_phy_outen)
    );

    // -------------------- PEm Link --------------------

    // Direction swap: the link's RX side (link -> SM) feeds the engine's i_tx_fifo_*
    // inputs, and the engine's o_rx_fifo_* outputs feed the link's TX side (SM -> link).
    // The engine keeps the core-array names, the link keeps its own.
    pem_link #(
        .N (NUM_CORES)
    ) u_link (
        .clk            (clk),
        .rst_n          (!rst),

        .sclk_rx        (o_spi_sclk_rx),
        .miso           (i_spi_miso),
        .sclk_tx        (o_spi_sclk_tx),
        .mosi           (o_spi_mosi),

        .rx_data        (link_rx_data),         // -> engine i_tx_fifo_data
        .rx_valid       (link_rx_valid),        // -> engine i_tx_fifo_valid
        .rx_ready       (eng_tx_fifo_ready),    // <- engine o_tx_fifo_ready

        .tx_data        (eng_rx_fifo_data),     // <- engine o_rx_fifo_data
        .tx_valid       (eng_rx_fifo_valid),    // <- engine o_rx_fifo_valid
        .tx_ready       (link_tx_ready),        // -> engine i_rx_fifo_ready

        // Config tied off: link stays disabled until the CSR bank is wired
        .cfg_link_en    (1'b0),
        .cfg_mode       (1'b0),
        .cfg_sclk_sel   (2'd0),
        .cfg_miso_dly   (2'd0),
        .cfg_tx_batch   (4'd0),
        .cfg_tx_age     (8'd0),
        .cfg_ack_every  ('0),
        .cfg_ack_timeout('0),

        // Per-SM link reset follows the engine soft reset. No 1024-cycle stretch yet,
        // and the LINK_DIAG sticky bits (o_tx_fallback_event / o_rx_drop_event) come
        // with the Link CSR bank.
        .sm_rst         ({NUM_CORES{soft_reset}}),
        .clr_hdr_err    (1'b0),
        .clr_nack       ('0),

        .st_hdr_err     (link_st_hdr_err),
        .st_nack_cnt    (link_st_nack_cnt),
        .st_rx_level    (link_st_rx_level),
        .st_tx_level    (link_st_tx_level)
    );

    // -------------------- UART --------------------

    uart_controller #(
        .CLK_PER_BIT (434)                      // 50 MHz / 115200
    ) u_uart (
        .clk        (clk),
        .rst        (rst),
        .ares       (1'b0),

        .i_uart_rx  (i_uart_rx),
        .o_uart_tx  (o_uart_tx),

        .i_tx_data  (prog_tx_data),
        .i_tx_en    (prog_tx_en),
        .o_tx_busy  (uart_tx_busy),

        .o_rx_data  (uart_rx_data),
        .o_rx_ready (uart_rx_valid)
    );

    // -------------------- Programmer --------------------

    // Host packets over the UART: CMD, ADDR, DATA_HI, DATA_LO, each answered with a
    // 4-byte reply. Protocol: L2-programmer/L2_PROGRAMMER.md. Default parameters.
    // soft_rst is tied off: the engine's soft reset must not flush the reply that
    // caused it. uart_rx_ready is left open. imem_dout is tied to 0 because the
    // engine has no IMEM read port, so IMEM_RD is NACKed.
    pem_programmer u_prog (
        .clk           (clk),
        .rst_n         (!rst),
        .soft_rst      (1'b0),

        .uart_rx_data  (uart_rx_data),
        .uart_rx_valid (uart_rx_valid),
        .uart_rx_ready (),

        .uart_tx_data  (prog_tx_data),
        .uart_tx_valid (prog_tx_en),
        .uart_tx_ready (!uart_tx_busy),

        .imem_addr     (prog_imem_addr),
        .imem_din      (prog_imem_din),
        .imem_we       (prog_imem_wren),
        .imem_dout     (16'd0),

        .csr_addr      (prog_csr_addr),
        .csr_din       (prog_csr_din),
        .csr_we        (prog_csr_wren),
        .csr_re        (prog_csr_re),
        .csr_dout      (eng_csr_dout),

        .pkt_timeout   (prog_pkt_timeout),
        .bad_cmd       (prog_bad_cmd)
    );

    // -------------------- Unused outputs --------------------

    wire _unused = &{eng_all_cores_halted,
                     eng_tx_fallback_event, eng_rx_drop_event,
                     eng_link_csr_addr, eng_link_csr_din, eng_link_csr_wren,
                     link_st_hdr_err, link_st_nack_cnt, link_st_rx_level, link_st_tx_level,
                     prog_csr_re, prog_pkt_timeout, prog_bad_cmd,
                     1'b0};

endmodule

`default_nettype wire
