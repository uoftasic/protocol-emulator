`default_nettype none

module pem_engine #(
    parameter int                          NUM_CORES = 4,
    parameter int                          NUM_PHY   = 18,
    parameter logic [2 * NUM_PHY - 1:0]    PHY_TYPES = '0
) (
    input  logic                           clk,
    input  logic                           rst,

    input  logic [7:0]                     i_csr_addr,
    input  logic [15:0]                    i_csr_din,
    input  logic                           i_csr_wren,
    output logic [15:0]                    o_csr_dout,

    output logic                           o_all_cores_halted,

    input  logic [4:0]                     i_imem_addr,
    input  logic [15:0]                    i_imem_din,
    input  logic                           i_imem_wren,

    input  logic [NUM_CORES*8-1:0]         i_tx_fifo_data,
    input  logic [NUM_CORES-1:0]           i_tx_fifo_valid,
    output logic [NUM_CORES-1:0]           o_tx_fifo_ready,
    output logic [NUM_CORES-1:0]           o_tx_fallback_event,
    output logic [NUM_CORES*8-1:0]         o_rx_fifo_data,
    output logic [NUM_CORES-1:0]           o_rx_fifo_valid,
    input  logic [NUM_CORES-1:0]           i_rx_fifo_ready,
    output logic [NUM_CORES-1:0]           o_rx_drop_event,

    output logic                           o_soft_reset,

    output logic [3:0]                     o_link_csr_addr,
    output logic [15:0]                    o_link_csr_din,
    output logic                           o_link_csr_wren,
    input  logic [15:0]                    i_link_csr_dout,
    input  logic                           i_link_csr_error,

    input  logic [NUM_PHY-1:0]             i_phy_in,
    output logic [NUM_PHY-1:0]             o_phy_out,
    output logic [NUM_PHY-1:0]             o_phy_outen
);

    // -------------------- Parameters and address map --------------------

    localparam int CORE_FIELD = NUM_CORES - 1;
    localparam int PHY_FIELD  = NUM_PHY - 1;

    localparam logic [15:0] CAPABILITIES = {4'd0, 3'd7, PHY_FIELD[4:0], CORE_FIELD[3:0]};

    localparam logic [7:0] CSR_CAPABILITIES = 8'h00;
    localparam logic [7:0] CSR_CORE_CTRL    = 8'h01;
    localparam logic [7:0] CSR_CORE_STATUS  = 8'h02;
    localparam logic [7:0] CSR_SYNC_LAST    = 8'h06;
    localparam logic [7:0] CSR_SYNC_SET     = 8'h04;
    localparam logic [7:0] CSR_SYNC_CLEAR   = 8'h05;
    localparam logic [7:0] CSR_GMT_LAST     = 8'h1E;
    localparam logic [7:0] CSR_RESERVED     = 8'h1F;
    localparam logic [7:0] CSR_CORE_FIRST   = 8'h20;
    localparam logic [7:0] CSR_CORE_LAST    = 8'h5F;
    localparam logic [7:0] CSR_LINK_FIRST   = 8'h60;
    localparam logic [7:0] CSR_LINK_LAST    = 8'h6F;

    localparam logic [3:0] CORE_SM_STATUS_INDEX = 4'h1;
    localparam int         SM_RUNNING_BIT       = 0;
    localparam int         SM_STALLED_BIT       = 1;
    localparam int         SM_SAFE_IDLE_BIT     = 4;
    localparam int         SM_FROZEN_IDLE_BIT   = 8;
    localparam int         SM_FROZEN_RETAINED_BIT = 9;

    typedef enum logic [2:0] {
        TARGET_GLOBAL,
        TARGET_SYNC,
        TARGET_GMT,
        TARGET_CORE,
        TARGET_RESERVED,
        TARGET_LINK,
        TARGET_NONE
    } target_t;

    // -------------------- Parameter checks --------------------

    generate
        if (NUM_CORES < 1 || NUM_CORES > 4) begin : g_invalid_num_cores
            initial begin
                $fatal(1, "CAPABILITIES[3:0] encodes NUM_CORES-1 and the CSR map has four core banks (0x20-0x5F); NUM_CORES must be 1-4 (got %0d)", NUM_CORES);
            end
        end

        if (NUM_PHY < 1 || NUM_PHY > 20) begin : g_invalid_num_phy
            initial begin
                $fatal(1, "NUM_PHY must be in the range 1-20 (got %0d)", NUM_PHY);
            end
        end
    endgenerate

    // -------------------- Registers and internal state --------------------

    target_t                 target;
    logic [1:0]              core_bank;
    logic                    core_bank_ok;
    logic                    write_req;
    logic                    sync_mask_write;
    logic                    reject_write;
    logic                    status_clear;
    logic                    new_error;
    logic                    freeze_q;
    logic                    sticky_q;
    logic [15:0]             global_dout;
    logic [15:0]             core_dout;
    logic [NUM_CORES-1:0]    core_running;
    logic [NUM_CORES-1:0]    core_stalled;
    logic [NUM_CORES-1:0]    core_safe_idle;
    logic [NUM_CORES-1:0]    core_frozen_idle;
    logic [NUM_CORES-1:0]    core_frozen_retained;
    logic                    writes_safe_halt;
    logic                    gmt_write_allowed;
    logic                    core_bank_selected;
    logic                    any_stalled;
    logic                    all_halted;

    logic [NUM_CORES*5-1:0]  core_imem_addr;
    logic [NUM_CORES*16-1:0] core_imem_dout;

    logic [3:0]              core_csr_addr;
    logic [NUM_CORES-1:0]    core_csr_wren;
    logic [NUM_CORES*16-1:0] core_csr_dout;
    logic [NUM_CORES-1:0]    core_csr_error;
    logic                    soft_reset_req;
    logic [NUM_CORES-1:0]    soft_reset;
    logic [NUM_CORES-1:0]    halt_req;

    logic [1:0]              sync_csr_addr;
    logic                    sync_csr_wren;
    logic [15:0]             sync_csr_dout;
    logic                    sync_csr_error;

    logic [4:0]              gmt_csr_addr;
    logic                    gmt_csr_wren;
    logic [15:0]             gmt_csr_dout;
    // GMT errors stay in GMT_STATUS and do not set CORE_STATUS[2] (spec: GMT section).
    /* verilator lint_off UNUSEDSIGNAL */
    logic                    gmt_csr_error;
    /* verilator lint_on UNUSEDSIGNAL */
    logic                    gmt_hold;

    logic [NUM_CORES*8-1:0]  virt_to_gmt;
    logic [NUM_CORES*8-1:0]  virt_outen_to_gmt;
    logic [NUM_CORES*8-1:0]  gmt_to_virt;     // GMT o_virt_in, combinational from key/enable and the synchronizers
    logic [NUM_CORES*8-1:0]  virt_in_q;       // gmt_to_virt registered once, drives the core array

    // -------------------- Address decode --------------------

    // Address map:
    //   0x00 CAPABILITIES, 0x01 CORE_CTRL, 0x02 CORE_STATUS
    //   0x03-0x06 sync, 0x07-0x1E GMT, 0x1F reserved
    //   0x20-0x5F core banks 0-3, 0x60-0x6F forwarded to Link CSR port
    //   0x70-0xFF unassigned (reads 0, writes rejected)
    assign core_bank    = 2'((i_csr_addr - CSR_CORE_FIRST) >> 4);
    assign core_bank_ok = ({30'd0, core_bank} < NUM_CORES);
    assign write_req    = i_csr_wren && !rst;

    always_comb begin
        target = TARGET_NONE;

        if (i_csr_addr <= CSR_CORE_STATUS) begin
            target = TARGET_GLOBAL;
        end else if (i_csr_addr <= CSR_SYNC_LAST) begin
            target = TARGET_SYNC;
        end else if (i_csr_addr <= CSR_GMT_LAST) begin
            target = TARGET_GMT;
        end else if (i_csr_addr == CSR_RESERVED) begin
            target = TARGET_RESERVED;
        end else if (i_csr_addr >= CSR_CORE_FIRST && i_csr_addr <= CSR_CORE_LAST && core_bank_ok) begin
            target = TARGET_CORE;
        end else if (i_csr_addr >= CSR_LINK_FIRST && i_csr_addr <= CSR_LINK_LAST) begin
            target = TARGET_LINK;
        end
    end

    // -------------------- Core status aggregation --------------------

    // Aggregates are valid only while no core bank is addressed (core bus parked on SM_STATUS);
    // every consumer (sync, GMT, IMEM writes) is qualified by such a cycle.
    always_comb begin
        for (int core = 0; core < NUM_CORES; core++) begin
            core_running[core]   = core_csr_dout[core*16 + SM_RUNNING_BIT];
            core_stalled[core]   = core_csr_dout[core*16 + SM_STALLED_BIT];
            core_safe_idle[core] = core_csr_dout[core*16 + SM_SAFE_IDLE_BIT];
            core_frozen_idle[core] = core_csr_dout[core*16 + SM_FROZEN_IDLE_BIT];
            core_frozen_retained[core] = core_csr_dout[core*16 + SM_FROZEN_RETAINED_BIT];
        end
    end

    assign all_halted         = !(|core_running);
    assign any_stalled        = |core_stalled;
    assign o_all_cores_halted = all_halted;

    // Write gate for sync, GMT, and IMEM writes. Under freeze FROZEN_IDLE is used, otherwise
    // SAFE_IDLE; both ignore i_halt_req, so the GMT hold cannot satisfy its own gate.
    assign writes_safe_halt   = freeze_q ? &core_frozen_idle : &core_safe_idle;
    // GMT writes also require no retained (frozen) instruction in any core; IMEM and sync writes do not.
    assign gmt_write_allowed  = writes_safe_halt && !(|core_frozen_retained);
    assign core_bank_selected = target == TARGET_CORE;

    // -------------------- Outbound routing --------------------

    assign core_csr_addr = (target == TARGET_CORE) ? i_csr_addr[3:0] : CORE_SM_STATUS_INDEX;

    always_comb begin
        for (int core = 0; core < NUM_CORES; core++) begin
            core_csr_wren[core] = write_req && target == TARGET_CORE && ({30'd0, core_bank} == core);
        end
    end

    assign soft_reset_req = write_req && target == TARGET_GLOBAL &&
                            i_csr_addr == CSR_CORE_CTRL && i_csr_din[0];
    assign soft_reset     = {NUM_CORES{soft_reset_req}};
    assign o_soft_reset   = soft_reset_req;

    assign sync_csr_addr   = i_csr_addr[1:0] + 2'd1;
    assign sync_mask_write = i_csr_addr == CSR_SYNC_SET || i_csr_addr == CSR_SYNC_CLEAR;
    assign sync_csr_wren   = write_req && target == TARGET_SYNC &&
                             (!sync_mask_write || writes_safe_halt);

    assign gmt_csr_addr = i_csr_addr[4:0];
    assign gmt_csr_wren = write_req && target == TARGET_GMT;

    assign halt_req = {NUM_CORES{freeze_q || gmt_hold}};

    // -------------------- Link CSR forwarding --------------------

    // Link CSR writes are not gated by core state. The Link CSR owner validates 0x60-0x6F
    // addresses and values and reports rejects on i_link_csr_error.
    assign o_link_csr_addr = i_csr_addr[3:0];
    assign o_link_csr_din  = i_csr_din;
    assign o_link_csr_wren = write_req && target == TARGET_LINK;

    // -------------------- Write rejection and sticky status --------------------

    always_comb begin
        reject_write = 1'b0;

        if (write_req) begin
            unique case (target)
                TARGET_GLOBAL: begin
                    reject_write = i_csr_addr == CSR_CAPABILITIES;
                end
                TARGET_SYNC: begin
                    reject_write = sync_mask_write && !writes_safe_halt;
                end
                TARGET_NONE: begin
                    reject_write = 1'b1;
                end
                default: begin
                end
            endcase
        end
    end

    assign status_clear = write_req && target == TARGET_GLOBAL &&
                          i_csr_addr == CSR_CORE_STATUS && i_csr_din[2];
    assign new_error    = reject_write || (|core_csr_error) ||
                          sync_csr_error || i_link_csr_error;

    // -------------------- Virtual input register --------------------

    // The mapped virtual inputs are registered once before the core array. Without this
    // stage, both the GMT mapping registers (key_q/enable_q) and the pad synchronizers
    // reached core state (WAIT, IN, pin-direction updates) through the GMT routing mux and
    // the core logic in one clock; gds #98 and #100 failed setup at the slow corner on
    // that path. A pad change now reaches the cores 3 clocks after it is sampled instead
    // of 2 (two synchronizer stages plus this one). Mapping changes reach the cores one
    // clock later too; every core is held or safe-idle across a mapping write, so this
    // changes no core behaviour. Reset value 0 matches the GMT output in and after reset
    // (synchronizers and enables reset to 0). Not cleared by soft reset, like the GMT.
    always_ff @(posedge clk) begin
        if (rst) begin
            virt_in_q <= '0;
        end else begin
            virt_in_q <= gmt_to_virt;
        end
    end

    // -------------------- Global register updates --------------------

    always_ff @(posedge clk) begin
        if (rst) begin
            freeze_q <= 1'b0;
            sticky_q <= 1'b0;
        end else begin
            if (write_req && target == TARGET_GLOBAL && i_csr_addr == CSR_CORE_CTRL) begin
                freeze_q <= i_csr_din[1];
            end

            sticky_q <= new_error || (sticky_q && !status_clear);
        end
    end

    // -------------------- Readback --------------------

    always_comb begin
        unique case (i_csr_addr)
            CSR_CAPABILITIES: begin
                global_dout = CAPABILITIES;
            end
            CSR_CORE_CTRL: begin
                global_dout = {14'd0, freeze_q, 1'b0};
            end
            CSR_CORE_STATUS: begin
                global_dout = {13'd0, sticky_q, any_stalled, all_halted};
            end
            default: begin
                global_dout = 16'd0;
            end
        endcase
    end

    always_comb begin
        core_dout = 16'd0;

        for (int core = 0; core < NUM_CORES; core++) begin
            if (target == TARGET_CORE && ({30'd0, core_bank} == core)) begin
                core_dout = core_csr_dout[core*16 +: 16];
            end
        end
    end

    always_comb begin
        unique case (target)
            TARGET_GLOBAL: begin
                o_csr_dout = global_dout;
            end
            TARGET_SYNC: begin
                o_csr_dout = sync_csr_dout;
            end
            TARGET_GMT: begin
                o_csr_dout = gmt_csr_dout;
            end
            TARGET_CORE: begin
                o_csr_dout = core_dout;
            end
            TARGET_LINK: begin
                o_csr_dout = i_link_csr_dout;
            end
            default: begin
                o_csr_dout = 16'd0;
            end
        endcase
    end

    // -------------------- Submodules --------------------

    pem_core_array #(
        .NUM_CORES      (NUM_CORES),
        .NUM_SYNC_FLAGS (8)
    ) u_core_array (
        .clk                 (clk),
        .rst                 (rst),
        .i_soft_reset        (soft_reset),
        .i_halt_req          (halt_req),
        .i_csr_addr          (core_csr_addr),
        .i_csr_din           (i_csr_din),
        .i_csr_wren          (core_csr_wren),
        .o_csr_dout          (core_csr_dout),
        .o_csr_error         (core_csr_error),
        .o_imem_addr         (core_imem_addr),
        .i_imem_din          (core_imem_dout),
        .i_tx_fifo_data      (i_tx_fifo_data),
        .i_tx_fifo_valid     (i_tx_fifo_valid),
        .o_tx_fifo_ready     (o_tx_fifo_ready),
        .o_tx_fallback_event (o_tx_fallback_event),
        .o_rx_fifo_data      (o_rx_fifo_data),
        .o_rx_fifo_valid     (o_rx_fifo_valid),
        .i_rx_fifo_ready     (i_rx_fifo_ready),
        .o_rx_drop_event     (o_rx_drop_event),
        .i_virt_in           (virt_in_q),
        .o_virt_out          (virt_to_gmt),
        .o_virt_outen        (virt_outen_to_gmt),
        .i_sync_csr_addr     (sync_csr_addr),
        .i_sync_csr_din      (i_csr_din),
        .i_sync_csr_wren     (sync_csr_wren),
        .o_sync_csr_dout     (sync_csr_dout),
        .o_sync_csr_error    (sync_csr_error)
    );

    pem_imem #(
        .NUM_CORES (NUM_CORES)
    ) u_imem (
        .clk             (clk),
        .rst             (rst),
        .i_write_allowed (writes_safe_halt && !core_bank_selected),
        .i_wr_addr       (i_imem_addr),
        .i_wr_din        (i_imem_din),
        .i_wr_en         (i_imem_wren),
        .i_rd_addr       (core_imem_addr),
        .o_rd_dout       (core_imem_dout)
    );

    gpio_mapping_table #(
        .NUM_CORES (NUM_CORES),
        .NUM_PHY   (NUM_PHY),
        .PHY_TYPES (PHY_TYPES)
    ) u_gpio_mapping_table (
        .clk                 (clk),
        .rst                 (rst),
        .i_csr_addr          (gmt_csr_addr),
        .i_csr_din           (i_csr_din),
        .i_csr_wren          (gmt_csr_wren),
        .o_csr_dout          (gmt_csr_dout),
        .o_csr_error         (gmt_csr_error),
        .i_map_write_allowed (gmt_write_allowed),
        .o_mapping_hold      (gmt_hold),
        .i_phy_in            (i_phy_in),
        .o_phy_out           (o_phy_out),
        .o_phy_outen         (o_phy_outen),
        .i_virt_out          (virt_to_gmt),
        .i_virt_outen        (virt_outen_to_gmt),
        .o_virt_in           (gmt_to_virt)
    );

endmodule

`default_nettype wire

