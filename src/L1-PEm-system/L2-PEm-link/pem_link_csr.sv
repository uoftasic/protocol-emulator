// pem_link_csr -- Link CSR bank (0x60-0x6F) between pem_engine and pem_link
//
// Implements the register layout in L2_PEM_ENGINE.md, "Link CSR layout". The engine forwards
// every 0x60-0x6F access on its Link CSR port with the low address nibble; this block decodes it.
//
//   0x0      LINK_CTRL          RW      [0] link_en; [1] mode; [3:2] sclk_sel; [5:4] miso_dly. Reset 0x0020.
//   0x1      LINK_TX_CFG        RW      [3:0] tx_batch; [11:4] tx_age. Reset 0x0104.
//   0x2      LINK_HDR_ERR       RO      [7:0] st_hdr_err. Write bit 0 = 1 pulses clr_hdr_err.
//   0x3      LINK_SM_RST        RW      [N-1:0] per-SM link reset level. Reset 0.
//   0x4+s    LINK_SM_CFG[s]     RW      [7:0] ack_every; [15:8] ack_timeout. Reset 0x2004.
//   0x8+s    LINK_SM_STATUS[s]  RO      [7:0] st_nack_cnt; [11:8] st_rx_level; [15:12] st_tx_level.
//                                       Write bit 0 = 1 pulses clr_nack[s].
//   0xC      LINK_DIAG          RW1C    [N-1:0] TX fallback sticky; [4+s] RX drop sticky.
//   0xD-0xF  Reserved                   Read 0; writes rejected.
//
// Port timing (engine contract): csr_dout is combinational on csr_addr. csr_error is a registered
// one-cycle pulse, one clk after a write to 0xD-0xF or to an SM block s >= N; such writes change
// nothing and those addresses read 0. Field bits not listed above read 0 and are ignored on write.
//
// To pem_link: cfg_* come straight from registers. clr_hdr_err and clr_nack are one-cycle pulses,
// registered, one clk after the write. sm_rst is LINK_SM_RST OR the soft-reset stretch: the engine's
// one-clk soft_reset strobe holds every SM in link reset for SOFT_RST_CYCLES clk, longer than one
// MISO byte time (256 clk at /32), as pem-link_documentation.md section 7 requires. A new strobe
// restarts the stretch; rst_n clears it. Soft reset does not change any register.
//
// LINK_DIAG: tx_fallback_event / rx_drop_event pulses from the engine set the sticky bits. Writing 1
// clears a bit; an event in the same cycle as the clear wins. Not an error; does not set csr_error.

`default_nettype none

module pem_link_csr #(
    parameter N               = 4,      // Number of SMs (1-4); equals the engine's NUM_CORES
    parameter SOFT_RST_CYCLES = 1024    // sm_rst hold after soft_reset, in clk; must exceed one MISO byte time
) (
    input  wire            clk,                // System clock
    input  wire            rst_n,              // Asynchronous reset, active low

    // ---- Engine Link CSR port ----
    input  wire  [3:0]     csr_addr,           // Local index of a 0x60-0x6F access
    input  wire  [15:0]    csr_din,            // Write data
    input  wire            csr_wren,           // Write strobe
    output logic [15:0]    csr_dout,           // Readback, combinational on csr_addr
    output logic           csr_error,          // Registered one-cycle pulse: write rejected

    // ---- Engine events ----
    input  wire            soft_reset,         // One-clk global soft reset strobe
    input  wire  [N-1:0]   tx_fallback_event,  // Per-SM pulse: NOBLOCK PULL found no TX byte
    input  wire  [N-1:0]   rx_drop_event,      // Per-SM pulse: NOBLOCK PUSH dropped its byte

    // ---- To pem_link ----
    output logic           cfg_link_en,
    output logic           cfg_mode,
    output logic [1:0]     cfg_sclk_sel,
    output logic [1:0]     cfg_miso_dly,
    output logic [3:0]     cfg_tx_batch,
    output logic [7:0]     cfg_tx_age,
    output logic [8*N-1:0] cfg_ack_every,
    output logic [8*N-1:0] cfg_ack_timeout,
    output logic [N-1:0]   sm_rst,
    output logic           clr_hdr_err,
    output logic [N-1:0]   clr_nack,

    // ---- From pem_link ----
    input  wire  [7:0]     st_hdr_err,
    input  wire  [8*N-1:0] st_nack_cnt,
    input  wire  [4*N-1:0] st_rx_level,
    input  wire  [4*N-1:0] st_tx_level
);

    // Elaboration-time range check on N: instantiate a non-existent module when out of range
    generate
        if (N < 1 || N > 4) begin : g_bad_n
            pem_link_csr_N_must_be_1_to_4 u_bad_n ();
        end
    endgenerate

    localparam logic [3:0] A_CTRL    = 4'h0;
    localparam logic [3:0] A_TX_CFG  = 4'h1;
    localparam logic [3:0] A_HDR_ERR = 4'h2;
    localparam logic [3:0] A_SM_RST  = 4'h3;
    localparam logic [3:0] A_DIAG    = 4'hC;

    localparam int                SRST_W    = $clog2(SOFT_RST_CYCLES + 1);
    localparam logic [SRST_W-1:0] SRST_LOAD = SOFT_RST_CYCLES;

    // -------------------- Address decode --------------------

    wire  [1:0]   sm_idx    = csr_addr[1:0];
    wire          sm_ok     = ({30'd0, sm_idx} < N);       // SM block s exists
    wire          in_sm_cfg = (csr_addr[3:2] == 2'b01);    // 0x4-0x7
    wire          in_sm_st  = (csr_addr[3:2] == 2'b10);    // 0x8-0xB
    wire          reserved  = (csr_addr[3:2] == 2'b11) && (csr_addr != A_DIAG);
    wire  [3:0]   sm_dec    = 4'b0001 << sm_idx;
    wire  [N-1:0] sm_onehot = sm_dec[N-1:0];

    wire wr_ctrl    = csr_wren && (csr_addr == A_CTRL);
    wire wr_tx_cfg  = csr_wren && (csr_addr == A_TX_CFG);
    wire wr_hdr_err = csr_wren && (csr_addr == A_HDR_ERR);
    wire wr_sm_rst  = csr_wren && (csr_addr == A_SM_RST);
    wire wr_sm_cfg  = csr_wren && in_sm_cfg && sm_ok;
    wire wr_sm_st   = csr_wren && in_sm_st && sm_ok;
    wire wr_diag    = csr_wren && (csr_addr == A_DIAG);
    wire reject     = csr_wren && (reserved || ((in_sm_cfg || in_sm_st) && !sm_ok));

    // -------------------- Registers --------------------

    logic [N-1:0]      sm_rst_q;     // LINK_SM_RST
    logic [N-1:0]      diag_fb_q;    // LINK_DIAG TX fallback sticky
    logic [N-1:0]      diag_drop_q;  // LINK_DIAG RX drop sticky
    logic [SRST_W-1:0] srst_cnt;     // Soft-reset stretch: clk left, 0 = idle

    always_ff @(posedge clk or negedge rst_n) begin
        if (!rst_n) begin
            cfg_link_en  <= 1'b0;
            cfg_mode     <= 1'b0;
            cfg_sclk_sel <= 2'd0;
            cfg_miso_dly <= 2'd2;
            cfg_tx_batch <= 4'd4;
            cfg_tx_age   <= 8'd16;
            sm_rst_q     <= '0;
            clr_hdr_err  <= 1'b0;
            clr_nack     <= '0;
            csr_error    <= 1'b0;
            diag_fb_q    <= '0;
            diag_drop_q  <= '0;
            srst_cnt     <= '0;
        end else begin
            if (wr_ctrl) begin
                {cfg_miso_dly, cfg_sclk_sel, cfg_mode, cfg_link_en} <= csr_din[5:0];
            end
            if (wr_tx_cfg) begin
                {cfg_tx_age, cfg_tx_batch} <= csr_din[11:0];
            end
            if (wr_sm_rst) begin
                sm_rst_q <= csr_din[N-1:0];
            end

            clr_hdr_err <= wr_hdr_err && csr_din[0];
            clr_nack    <= sm_onehot & {N{wr_sm_st && csr_din[0]}};
            csr_error   <= reject;

            diag_fb_q   <= tx_fallback_event | (diag_fb_q   & ~({N{wr_diag}} & csr_din[N-1:0]));
            diag_drop_q <= rx_drop_event     | (diag_drop_q & ~({N{wr_diag}} & csr_din[4 +: N]));

            if (soft_reset) begin
                srst_cnt <= SRST_LOAD;
            end else if (srst_cnt != '0) begin
                srst_cnt <= srst_cnt - 1'b1;
            end
        end
    end

    // LINK_SM_CFG[s]
    always_ff @(posedge clk or negedge rst_n) begin
        if (!rst_n) begin
            cfg_ack_every   <= {N{8'd4}};
            cfg_ack_timeout <= {N{8'd32}};
        end else if (wr_sm_cfg) begin
            for (int s = 0; s < N; s++) begin
                if (sm_onehot[s]) begin
                    cfg_ack_every[8*s +: 8]   <= csr_din[7:0];
                    cfg_ack_timeout[8*s +: 8] <= csr_din[15:8];
                end
            end
        end
    end

    assign sm_rst = sm_rst_q | {N{srst_cnt != '0}};

    // -------------------- Readback --------------------

    always_comb begin
        csr_dout = 16'd0;

        unique case (csr_addr[3:2])
            2'b00: begin
                unique case (csr_addr[1:0])
                    2'd0: csr_dout[5:0]   = {cfg_miso_dly, cfg_sclk_sel, cfg_mode, cfg_link_en};
                    2'd1: csr_dout[11:0]  = {cfg_tx_age, cfg_tx_batch};
                    2'd2: csr_dout[7:0]   = st_hdr_err;
                    2'd3: csr_dout[N-1:0] = sm_rst_q;
                endcase
            end
            2'b01: begin
                if (sm_ok) begin
                    csr_dout = {cfg_ack_timeout[8*sm_idx +: 8], cfg_ack_every[8*sm_idx +: 8]};
                end
            end
            2'b10: begin
                if (sm_ok) begin
                    csr_dout = {st_tx_level[4*sm_idx +: 4], st_rx_level[4*sm_idx +: 4],
                                st_nack_cnt[8*sm_idx +: 8]};
                end
            end
            2'b11: begin
                if (csr_addr == A_DIAG) begin
                    csr_dout[N-1:0]  = diag_fb_q;
                    csr_dout[4 +: N] = diag_drop_q;
                end
            end
        endcase
    end

endmodule

`default_nettype wire
