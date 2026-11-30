`default_nettype none

module gpio_mapping_table #(
    parameter int                          NUM_CORES = 4,
    parameter int                          NUM_PHY   = 18,
    parameter logic [2 * NUM_PHY - 1:0]    PHY_TYPES = '0
) (
    input  logic                           clk,
    input  logic                           rst,

    input  logic [4:0]                     i_csr_addr,
    input  logic [15:0]                    i_csr_din,
    input  logic                           i_csr_wren,
    output logic [15:0]                    o_csr_dout,
    output logic                           o_csr_error,

    input  logic                           i_map_write_allowed,
    output logic                           o_mapping_hold,

    input  logic [NUM_PHY - 1:0]           i_phy_in,
    output logic [NUM_PHY - 1:0]           o_phy_out,
    output logic [NUM_PHY - 1:0]           o_phy_outen,

    input  logic [NUM_CORES * 8 - 1:0]     i_virt_out,
    input  logic [NUM_CORES * 8 - 1:0]     i_virt_outen,
    output logic [NUM_CORES * 8 - 1:0]     o_virt_in
);

    // -------------------- Registers and state --------------------

    localparam int CORE_ID_W    = (NUM_CORES > 1) ? $clog2(NUM_CORES) : 1;
    localparam int PHY_INDEX_W  = (NUM_PHY > 1) ? $clog2(NUM_PHY) : 1;
    localparam int KEY_W        = CORE_ID_W + 3;
    localparam int VIRT_INDEX_W = (NUM_CORES > 1) ? KEY_W : 3;
    localparam int VIRT_WIDTH   = (NUM_CORES > 0) ? NUM_CORES * 8 : 1;
    localparam int MAP_READ_W   = 1 << $clog2(KEY_W + 1);

    localparam logic [4:0] CSR_STATUS = 5'h07;

    localparam logic [3:0] ERROR_DUPLICATE = 4'b0001;
    localparam logic [3:0] ERROR_SELECTION = 4'b0010;
    localparam logic [3:0] ERROR_RUNNING   = 4'b0100;
    localparam logic [3:0] ERROR_BUSY      = 4'b1000;

    typedef enum logic [1:0] {
        PHY_ABSENT        = 2'b00,
        PHY_INPUT_ONLY    = 2'b01,
        PHY_OUTPUT_ONLY   = 2'b10,
        PHY_BIDIRECTIONAL = 2'b11
    } phy_type_t;

    typedef enum logic {
        STATE_IDLE,
        STATE_VALIDATE
    } validator_state_t;

    validator_state_t                  state_q;
    validator_state_t                  state_d;
    logic [NUM_PHY * KEY_W - 1:0]      map_key;
    logic [NUM_PHY * MAP_READ_W - 1:0] map_read_words;
    logic [NUM_PHY - 1:0]              map_enable;
    logic [NUM_PHY - 1:0]              synchronized_input;
    logic [PHY_INDEX_W - 1:0]          pending_target;
    logic [KEY_W - 1:0]                candidate_key;
    logic [PHY_INDEX_W - 1:0]          scan_index;
    logic                              duplicate_seen;
    logic [3:0]                        errors;

    logic               busy;
    logic               map_address;
    logic               accept_map_write;
    logic               accept_enable;
    logic               scan_final;
    logic               scan_hit;
    logic               scan_duplicate;
    logic [KEY_W - 1:0] scan_key;
    logic               scan_enabled;
    logic [3:0]         request_errors;
    logic [3:0]         new_errors;
    logic [3:0]         clear_errors;
    int unsigned        physical_index;

    generate
        if (NUM_CORES < 1 || NUM_CORES > 256) begin : g_invalid_num_cores
            initial begin
                $fatal(1, "NUM_CORES must be in the range 1-256 (got %0d)", NUM_CORES);
            end
        end

        if (NUM_PHY < 1 || NUM_PHY > 20) begin : g_invalid_num_phy
            initial begin
                $fatal(1, "NUM_PHY must be in the range 1-20 (got %0d)", NUM_PHY);
            end
        end
    endgenerate

    // -------------------- Physical mapping registers --------------------

    generate
        for (genvar pin = 0; pin < NUM_PHY; pin++) begin : g_mapping
            localparam logic [1:0] PIN_TYPE = PHY_TYPES[2 * pin +: 2];

            assign map_read_words[pin * MAP_READ_W +: MAP_READ_W] = {
                {(MAP_READ_W - KEY_W - 1){1'b0}},
                map_enable[pin], map_key[pin * KEY_W +: KEY_W]
            };

            if (PIN_TYPE != PHY_ABSENT) begin : g_present
                logic [KEY_W - 1:0] key_q;
                logic               enable_q;

                assign map_key[pin * KEY_W +: KEY_W] = key_q;
                assign map_enable[pin]              = enable_q;

                always_ff @(posedge clk) begin
                    if (rst) begin
                        key_q    <= '0;
                        enable_q <= 1'b0;
                    end else if (accept_map_write && !i_csr_din[KEY_W] &&
                                 physical_index == pin) begin
                        enable_q <= 1'b0;
                    end else if (scan_final && !scan_duplicate &&
                                 pending_target == PHY_INDEX_W'(pin)) begin
                        key_q    <= candidate_key;
                        enable_q <= 1'b1;
                    end
                end
            end else begin : g_absent
                assign map_key[pin * KEY_W +: KEY_W] = '0;
                assign map_enable[pin]              = 1'b0;
            end
        end
    endgenerate

    // -------------------- Physical input synchronizers --------------------

    generate
        for (genvar pin = 0; pin < NUM_PHY; pin++) begin : g_input
            localparam logic [1:0] PIN_TYPE = PHY_TYPES[2 * pin +: 2];

            if (PIN_TYPE == PHY_INPUT_ONLY || PIN_TYPE == PHY_BIDIRECTIONAL) begin : g_sampling
                logic first_stage;
                logic second_stage;

                always_ff @(posedge clk) begin
                    if (rst) begin
                        first_stage  <= 1'b0;
                        second_stage <= 1'b0;
                    end else begin
                        first_stage  <= i_phy_in[pin];
                        second_stage <= first_stage;
                    end
                end

                assign synchronized_input[pin] = second_stage;
            end else begin : g_no_input
                assign synchronized_input[pin] = 1'b0;
            end
        end
    endgenerate

    // -------------------- CSR read and request decode --------------------

    assign busy           = state_q == STATE_VALIDATE;
    assign map_address    = i_csr_addr >= 5'h08 && i_csr_addr <= 5'h1b;
    assign physical_index = {27'd0, i_csr_addr} - 32'd8;

    always_comb begin
        o_csr_dout = 16'd0;

        if (i_csr_addr == CSR_STATUS) begin
            o_csr_dout = {11'd0, errors, busy};
        end else if (map_address) begin
            if (physical_index < NUM_PHY) begin
                o_csr_dout[KEY_W:0] = map_read_words[
                    physical_index[PHY_INDEX_W - 1:0] * MAP_READ_W +: KEY_W + 1
                ];
            end
        end else begin
            for (int pin = 0; pin < NUM_PHY; pin++) begin
                if (i_csr_addr == 5'(28 + pin / 8)) begin
                    o_csr_dout[2 * (pin % 8) +: 2] = PHY_TYPES[2 * pin +: 2];
                end
            end
        end
    end

    always_comb begin
        accept_map_write = 1'b0;
        request_errors   = 4'd0;

        if (i_csr_wren && !rst) begin
            if (map_address) begin
                if (busy) begin
                    request_errors = ERROR_BUSY;
                end else if (!i_map_write_allowed) begin
                    request_errors = ERROR_RUNNING;
                end else if (physical_index >= NUM_PHY) begin
                    request_errors = ERROR_SELECTION;
                end else if (PHY_TYPES[2 * physical_index +: 2] == PHY_ABSENT) begin
                    request_errors = ERROR_SELECTION;
                end else if (!i_csr_din[KEY_W]) begin
                    accept_map_write = 1'b1;
                end else if (32'(i_csr_din[KEY_W - 1:3]) >= NUM_CORES) begin
                    request_errors = ERROR_SELECTION;
                end else begin
                    accept_map_write = 1'b1;
                end
            end else if (i_csr_addr != CSR_STATUS) begin
                request_errors = ERROR_SELECTION;
            end
        end
    end

    assign accept_enable  = accept_map_write && i_csr_din[KEY_W];
    assign o_mapping_hold = !rst && (busy || accept_map_write);

    // -------------------- Serial validator --------------------

    always_comb begin
        scan_key     = '0;
        scan_enabled = 1'b0;

        if (32'(scan_index) < NUM_PHY) begin
            {scan_enabled, scan_key} = map_read_words[
                scan_index * MAP_READ_W +: KEY_W + 1
            ];
        end
    end

    assign scan_final     = busy && 32'(scan_index) == NUM_PHY - 1;
    assign scan_hit       = busy && scan_index != pending_target &&
                            scan_enabled && scan_key == candidate_key;
    assign scan_duplicate = duplicate_seen || scan_hit;

    always_comb begin
        state_d = state_q;

        case (state_q)
            STATE_IDLE: begin
                if (accept_enable) begin
                    state_d = STATE_VALIDATE;
                end
            end

            STATE_VALIDATE: begin
                if (scan_final) begin
                    state_d = STATE_IDLE;
                end
            end

            default: begin
                state_d = STATE_IDLE;
            end
        endcase
    end

    always_ff @(posedge clk) begin
        if (rst) begin
            state_q        <= STATE_IDLE;
            pending_target <= '0;
            candidate_key  <= '0;
            scan_index     <= '0;
            duplicate_seen <= 1'b0;
        end else begin
            state_q <= state_d;

            if (accept_enable) begin
                pending_target <= physical_index[PHY_INDEX_W - 1:0];
                candidate_key  <= i_csr_din[KEY_W - 1:0];
                scan_index     <= '0;
                duplicate_seen <= 1'b0;
            end else if (busy) begin
                if (scan_final) begin
                    pending_target <= '0;
                    candidate_key  <= '0;
                    scan_index     <= '0;
                    duplicate_seen <= 1'b0;
                end else begin
                    scan_index     <= scan_index + 1'b1;
                    duplicate_seen <= scan_duplicate;
                end
            end
        end
    end

    // -------------------- Status and error arbitration --------------------

    always_comb begin
        new_errors = request_errors;

        if (scan_final && scan_duplicate) begin
            new_errors = new_errors | ERROR_DUPLICATE;
        end

        clear_errors = 4'd0;

        if (i_csr_wren && i_csr_addr == CSR_STATUS) begin
            clear_errors = i_csr_din[4:1];
        end
    end

    always_ff @(posedge clk) begin
        if (rst) begin
            errors      <= 4'd0;
            o_csr_error <= 1'b0;
        end else begin
            errors      <= (errors & ~clear_errors) | new_errors;
            o_csr_error <= |new_errors;
        end
    end

    // -------------------- Physical and virtual routing --------------------

    always_comb begin
        o_virt_in   = '0;
        o_phy_out   = '0;
        o_phy_outen = '0;

        for (int pin = 0; pin < NUM_PHY; pin++) begin
            case (PHY_TYPES[2 * pin +: 2])
                PHY_INPUT_ONLY: begin
                    o_virt_in = o_virt_in | (
                        VIRT_WIDTH'(map_enable[pin] && synchronized_input[pin] &&
                                    32'(map_key[pin * KEY_W +: KEY_W]) < VIRT_WIDTH) <<
                        VIRT_INDEX_W'(map_key[pin * KEY_W +: KEY_W])
                    );
                end

                PHY_OUTPUT_ONLY: begin
                    o_phy_outen[pin] = 1'b1;

                    if (map_enable[pin] && 32'(map_key[pin * KEY_W +: KEY_W]) < VIRT_WIDTH) begin
                        o_phy_out[pin] = i_virt_out[VIRT_INDEX_W'(map_key[pin * KEY_W +: KEY_W])];
                    end
                end

                PHY_BIDIRECTIONAL: begin
                    o_virt_in = o_virt_in | (
                        VIRT_WIDTH'(map_enable[pin] && synchronized_input[pin] &&
                                    32'(map_key[pin * KEY_W +: KEY_W]) < VIRT_WIDTH) <<
                        VIRT_INDEX_W'(map_key[pin * KEY_W +: KEY_W])
                    );

                    if (map_enable[pin] && 32'(map_key[pin * KEY_W +: KEY_W]) < VIRT_WIDTH) begin
                        o_phy_outen[pin] = i_virt_outen[VIRT_INDEX_W'(map_key[pin * KEY_W +: KEY_W])];

                        if (i_virt_outen[VIRT_INDEX_W'(map_key[pin * KEY_W +: KEY_W])]) begin
                            o_phy_out[pin] = i_virt_out[VIRT_INDEX_W'(map_key[pin * KEY_W +: KEY_W])];
                        end
                    end
                end

                default: begin
                end
            endcase
        end
    end

endmodule

`default_nettype wire

