// -----------------------------------------------------------------------------
// pem_system.sv
// L1 top of the PEm system: reset and UART RX synchronizers, PEm engine, PEm Link and UART.
//
// Connectivity
//   * PHY pins        <-> pem_engine GPIO mapping table (i_phy_in / o_phy_out / o_phy_outen)
//   * SPI pins        <-> pem_link
//   * pem_link        <-> pem_engine core-array TX/RX FIFOs (direction swap, see below)
//   * pem_link_csr    <-> pem_engine Link CSR port (0x60-0x6F) and pem_link cfg_* / st_* ports
//   * pem_eth_frame   on the link -> core stream of one SM, set by ETH_CFG (0x6D, here)
//   * UART            -> uart_controller -> temp_uart_programmer (TEMPORARY) -> engine CSR/IMEM ports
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
    input  logic                        i_uart_rx,      // Raw pin (asynchronous to clk)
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

    // -------------------- UART RX synchronizer --------------------
    // Two-flop synchronizer, idle high. uart_controller uses its RX input in the state
    // machine directly, so it must not see the raw pin. Adds two clocks to a 434-clock bit.
    logic uart_rx_meta;
    logic uart_rx_sync;

    always_ff @(posedge clk) begin
        if (rst) begin
            uart_rx_meta <= 1'b1;
            uart_rx_sync <= 1'b1;
        end else begin
            uart_rx_meta <= i_uart_rx;
            uart_rx_sync <= uart_rx_meta;
        end
    end

    // -------------------- Internal signals --------------------

    // Engine programmer side (driven by the temporary programmer, u_prog)
    logic [15:0]                eng_csr_dout;
    logic                       eng_all_cores_halted;

    logic [7:0]                 prog_csr_addr;
    logic [15:0]                prog_csr_din;
    logic                       prog_csr_wren;
    logic [4:0]                 prog_imem_addr;
    logic [15:0]                prog_imem_din;
    logic                       prog_imem_wren;

    // UART TX request from the temporary programmer
    logic [7:0]                 prog_tx_data;
    logic                       prog_tx_en;

    // Engine core-array FIFOs (engine port names; the link side is swapped, see u_link)
    logic [NUM_CORES-1:0]       eng_tx_fifo_ready;
    logic [NUM_CORES-1:0]       eng_tx_fallback_event;
    logic [NUM_CORES*8-1:0]     eng_rx_fifo_data;
    logic [NUM_CORES-1:0]       eng_rx_fifo_valid;
    logic [NUM_CORES-1:0]       eng_rx_drop_event;

    logic                       soft_reset;

    // Engine Link CSR port <-> pem_link_csr
    logic [3:0]                 eng_link_csr_addr;
    logic [15:0]                eng_link_csr_din;
    logic                       eng_link_csr_wren;
    logic [15:0]                link_csr_dout;
    logic                       link_csr_error;

    // pem_link_csr -> pem_link configuration
    logic                       link_cfg_link_en;
    logic                       link_cfg_mode;
    logic [1:0]                 link_cfg_sclk_sel;
    logic [1:0]                 link_cfg_miso_dly;
    logic [3:0]                 link_cfg_tx_batch;
    logic [7:0]                 link_cfg_tx_age;
    logic [NUM_CORES*8-1:0]     link_cfg_ack_every;
    logic [NUM_CORES*8-1:0]     link_cfg_ack_timeout;
    logic [NUM_CORES-1:0]       link_sm_rst;
    logic                       link_clr_hdr_err;
    logic [NUM_CORES-1:0]       link_clr_nack;

    // PEm Link
    logic [NUM_CORES*8-1:0]     link_rx_data;     // link RX FIFO head bytes (link -> SM)
    logic [NUM_CORES-1:0]       link_rx_valid;
    logic [NUM_CORES-1:0]       link_tx_ready;    // link TX FIFO not full (SM -> link)
    logic [7:0]                 link_st_hdr_err;
    logic [NUM_CORES*8-1:0]     link_st_nack_cnt;
    logic [NUM_CORES*4-1:0]     link_st_rx_level;
    logic [NUM_CORES*4-1:0]     link_st_tx_level;

    // Ethernet frame builder and ETH_CFG (0x6D): [0] enable, [2:1] SM
    logic                       eth_en;
    logic [1:0]                 eth_sm;
    logic                       eth_csr_sel;
    logic [NUM_CORES*8-1:0]     core_tx_data;     // engine i_tx_fifo_*, after the builder
    logic [NUM_CORES-1:0]       core_tx_valid;
    logic [NUM_CORES-1:0]       link_rx_ready;
    logic [7:0]                 eth_out_data;
    logic                       eth_out_valid;
    logic                       eth_in_ready;

    // UART
    logic                       uart_tx_busy;
    logic [7:0]                 uart_rx_data;
    logic                       uart_rx_ready;

    // -------------------- PEm engine --------------------

    // Programmer CSR and IMEM ports are driven by the temporary UART programmer (u_prog).
    // The Link CSR port (0x60-0x6F) is served by u_link_csr.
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
        .i_tx_fifo_data       (core_tx_data),
        .i_tx_fifo_valid      (core_tx_valid),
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
        .i_link_csr_dout      (eth_csr_sel ? {13'd0, eth_sm, eth_en} : link_csr_dout),
        .i_link_csr_error     (link_csr_error),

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
        .rx_ready       (link_rx_ready),        // <- engine o_tx_fifo_ready, or the builder

        .tx_data        (eng_rx_fifo_data),     // <- engine o_rx_fifo_data
        .tx_valid       (eng_rx_fifo_valid),    // <- engine o_rx_fifo_valid
        .tx_ready       (link_tx_ready),        // -> engine i_rx_fifo_ready

        // Configuration, per-SM reset and clear strobes from u_link_csr
        .cfg_link_en    (link_cfg_link_en),
        .cfg_mode       (link_cfg_mode),
        .cfg_sclk_sel   (link_cfg_sclk_sel),
        .cfg_miso_dly   (link_cfg_miso_dly),
        .cfg_tx_batch   (link_cfg_tx_batch),
        .cfg_tx_age     (link_cfg_tx_age),
        .cfg_ack_every  (link_cfg_ack_every),
        .cfg_ack_timeout(link_cfg_ack_timeout),

        // LINK_SM_RST OR the 1024-clk stretch of the engine soft reset (see u_link_csr)
        .sm_rst         (link_sm_rst),
        .clr_hdr_err    (link_clr_hdr_err),
        .clr_nack       (link_clr_nack),

        .st_hdr_err     (link_st_hdr_err),
        .st_nack_cnt    (link_st_nack_cnt),
        .st_rx_level    (link_st_rx_level),
        .st_tx_level    (link_st_tx_level)
    );

    // -------------------- PEm Link CSR bank --------------------

    // Link registers at 0x60-0x6F (layout in L2_PEM_ENGINE.md). Also holds the LINK_DIAG
    // sticky bits fed by the engine's NOBLOCK fallback/drop pulses.
    pem_link_csr #(
        .N               (NUM_CORES),
        .SOFT_RST_CYCLES (1024)
    ) u_link_csr (
        .clk                (clk),
        .rst_n              (!rst),

        .csr_addr           (eng_link_csr_addr),
        .csr_din            (eng_link_csr_din),
        .csr_wren           (eng_link_csr_wren && !eth_csr_sel),
        .csr_dout           (link_csr_dout),
        .csr_error          (link_csr_error),

        .soft_reset         (soft_reset),
        .tx_fallback_event  (eng_tx_fallback_event),
        .rx_drop_event      (eng_rx_drop_event),

        .cfg_link_en        (link_cfg_link_en),
        .cfg_mode           (link_cfg_mode),
        .cfg_sclk_sel       (link_cfg_sclk_sel),
        .cfg_miso_dly       (link_cfg_miso_dly),
        .cfg_tx_batch       (link_cfg_tx_batch),
        .cfg_tx_age         (link_cfg_tx_age),
        .cfg_ack_every      (link_cfg_ack_every),
        .cfg_ack_timeout    (link_cfg_ack_timeout),
        .sm_rst             (link_sm_rst),
        .clr_hdr_err        (link_clr_hdr_err),
        .clr_nack           (link_clr_nack),

        .st_hdr_err         (link_st_hdr_err),
        .st_nack_cnt        (link_st_nack_cnt),
        .st_rx_level        (link_st_rx_level),
        .st_tx_level        (link_st_tx_level)
    );

    // -------------------- Ethernet frame builder --------------------

    // ETH_CFG takes the reserved Link address 0x6D: the Link CSR bank does not see its writes,
    // so they are not rejected. Kept over a soft reset, like the Link registers.
    assign eth_csr_sel = eng_link_csr_addr == 4'hD;

    always_ff @(posedge clk) begin
        if (rst) begin
            eth_en <= 1'b0;
            eth_sm <= 2'd0;
        end else if (eng_link_csr_wren && eth_csr_sel) begin
            eth_en <= eng_link_csr_din[0] && {30'd0, eng_link_csr_din[2:1]} < NUM_CORES;
            eth_sm <= eng_link_csr_din[2:1];
        end
    end

    // The builder sits on the stream of SM eth_sm; it is a wire while eth_en is low. The SM
    // reset of the Link (LINK_SM_RST, or the stretch of a soft reset) also resets the builder.
    pem_eth_frame u_eth_frame (
        .clk      (clk),
        .rst      (rst),
        .i_enable (eth_en),
        .i_clear  (link_sm_rst[eth_sm]),
        .i_data   (link_rx_data[eth_sm*8 +: 8]),
        .i_valid  (link_rx_valid[eth_sm]),
        .o_ready  (eth_in_ready),
        .o_data   (eth_out_data),
        .o_valid  (eth_out_valid),
        .i_ready  (eng_tx_fifo_ready[eth_sm])
    );

    always_comb begin
        core_tx_data  = link_rx_data;
        core_tx_valid = link_rx_valid;
        link_rx_ready = eng_tx_fifo_ready;
        if (eth_en) begin
            core_tx_data[eth_sm*8 +: 8] = eth_out_data;
            core_tx_valid[eth_sm]       = eth_out_valid;
            link_rx_ready[eth_sm]       = eth_in_ready;
        end
    end

    // -------------------- UART --------------------

    uart_controller #(
        .CLK_PER_BIT (434)                      // 50 MHz / 115200
    ) u_uart (
        .clk        (clk),
        .rst        (rst),
        .ares       (1'b0),

        .i_uart_rx  (uart_rx_sync),
        .o_uart_tx  (o_uart_tx),

        .i_tx_data  (prog_tx_data),
        .i_tx_en    (prog_tx_en),
        .o_tx_busy  (uart_tx_busy),

        .o_rx_data  (uart_rx_data),
        .o_rx_ready (uart_rx_ready)
    );

    // -------------------- Temporary programmer --------------------

    // TEMPORARY: UART byte protocol to engine CSR/IMEM accesses. It is a placeholder
    // until the programmer command framing is specified; see the module header in
    // L2-temp-programmer/temp_uart_programmer.sv.
    temp_uart_programmer u_prog (
        .clk         (clk),
        .rst         (rst),

        .i_rx_data   (uart_rx_data),
        .i_rx_ready  (uart_rx_ready),

        .o_tx_data   (prog_tx_data),
        .o_tx_en     (prog_tx_en),
        .i_tx_busy   (uart_tx_busy),

        .o_csr_addr  (prog_csr_addr),
        .o_csr_din   (prog_csr_din),
        .o_csr_wren  (prog_csr_wren),
        .i_csr_dout  (eng_csr_dout),

        .o_imem_addr (prog_imem_addr),
        .o_imem_din  (prog_imem_din),
        .o_imem_wren (prog_imem_wren)
    );

    // -------------------- Unused outputs --------------------

    wire _unused = &{eng_all_cores_halted, 1'b0};

endmodule

`default_nettype wire
