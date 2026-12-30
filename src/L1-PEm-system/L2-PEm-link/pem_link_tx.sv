`default_nettype none
module pem_link_tx #(
    parameter N = 4                         
) (
    input  wire           clk,              
    input  wire           rst_n,            
    output wire           mosi,             
    input  wire           mosi_load,        
    input  wire           mosi_shift,       
    input  wire           clk_idle,         
    input  wire [N-1:0]   sm_clr,           
    input  wire [8*N-1:0] tx_data,          
    input  wire [N-1:0]   tx_valid,         
    output wire [N-1:0]   tx_ready,         
    input  wire [N-1:0]   rx_pop,           
    input  wire [N-1:0]   nack_req,         
    input  wire [8*N-1:0] exp_pos,          
    input  wire [3:0]     cfg_tx_batch,     
    input  wire [7:0]     cfg_tx_age,       
    input  wire [8*N-1:0] cfg_ack_every,    
    input  wire [8*N-1:0] cfg_ack_timeout,  
    input  wire [N-1:0]   clr_nack,         
    output wire [8*N-1:0] st_nack_cnt,      
    output wire [4*N-1:0] st_tx_level       
);
    localparam SW = (N > 1) ? $clog2(N) : 1;
    typedef enum logic [1:0] {S_NONE, S_ACK2, S_NACK2, S_PAY} state_t;
    state_t        state;      
    logic [SW-1:0] cur_sm;     
    logic [3:0]    rem;        
    logic [7:0]    ack_val;    
    logic          killed;     
    logic [SW-1:0] rr_ptr;     
    logic [7:0]    shreg;      
    logic [7:0]   c_arr  [N];
    logic [N-1:0] nack_pend_v, ack_pend_v, tx_elig_v;
    logic [N-1:0] nack_start, ack_start, rec_start;
    logic [N-1:0] nack_load;    // NACK second byte (E[s]) loaded this cycle
    logic [7:0]   f_rd_data [N];
    logic [3:0]   f_level   [N];
    logic [N-1:0] f_full, f_empty, f_rd_en;
    wire [3:0] batch = (cfg_tx_batch == 4'd0) ? 4'd1 :
                       (cfg_tx_batch >  4'd8) ? 4'd8 : cfg_tx_batch;
    genvar s;
    generate
        for (s = 0; s < N; s++) begin : g_sm
            pem_link_fifo #(.DEPTH(8), .WIDTH(8)) u_fifo (
                .clk    (clk),
                .rst_n  (rst_n),
                .clr    (sm_clr[s]),
                .wr_en  (tx_valid[s]),
                .wr_data(tx_data[8*s +: 8]),
                .full   (f_full[s]),
                .rd_en  (f_rd_en[s]),
                .rd_data(f_rd_data[s]),
                .empty  (f_empty[s]),
                .level  (f_level[s])
            );
            assign tx_ready[s]             = ~f_full[s];
            assign st_tx_level[4*s +: 4]   = f_level[s];
            logic [7:0] c_cnt, last_rep, nack_cnt, age;
            logic [8:0] ack_timer;          
            logic       nack_pend;
            wire [7:0] every    = cfg_ack_every[8*s +: 8];
            wire [8:0] tmo      = (cfg_ack_timeout[8*s +: 8] == 8'd0) ? 9'd256
                                                                      : {1'b0, cfg_ack_timeout[8*s +: 8]};
            wire [7:0] unacked  = c_cnt - last_rep;
            assign ack_pend_v[s] = (every != 8'd0) &&
                                   ((unacked >= every) ||
                                    ((unacked != 8'd0) && (ack_timer >= tmo)));
            assign tx_elig_v[s]  = (f_level[s] != 4'd0) &&
                                   ((f_level[s] >= batch) || (age >= cfg_tx_age));
            assign nack_pend_v[s] = nack_pend;
            assign c_arr[s]       = c_cnt;
            assign st_nack_cnt[8*s +: 8] = nack_cnt;
            always_ff @(posedge clk or negedge rst_n) begin
                if (!rst_n) begin
                    c_cnt     <= 8'd0;
                    last_rep  <= 8'd0;
                    ack_timer <= 9'd0;
                    nack_pend <= 1'b0;
                    age       <= 8'd0;
                end else if (sm_clr[s]) begin
                    c_cnt     <= 8'd0;
                    last_rep  <= 8'd0;
                    ack_timer <= 9'd0;
                    nack_pend <= 1'b0;
                    age       <= 8'd0;
                end else begin
                    if (rx_pop[s])      c_cnt <= c_cnt + 8'd1;
                    if (ack_start[s])   last_rep <= c_cnt;
                    if (ack_start[s])                         ack_timer <= 9'd0;
                    else if (mosi_load && !ack_timer[8])      ack_timer <= ack_timer + 9'd1;
                    // Clear on the second-byte load, not on selection: a request before the
                    // load is absorbed, since that byte samples the latest E[s]. Set beats clear.
                    if (nack_req[s])          nack_pend <= 1'b1;
                    else if (nack_load[s])    nack_pend <= 1'b0;
                    if (f_empty[s] || rec_start[s])           age <= 8'd0;
                    else if (mosi_load && age != 8'hFF)       age <= age + 8'd1;
                end
            end
            always_ff @(posedge clk or negedge rst_n) begin
                if (!rst_n)                nack_cnt <= 8'd0;
                else if (clr_nack[s])      nack_cnt <= nack_start[s] ? 8'd1 : 8'd0;
                else if (nack_start[s] && nack_cnt != 8'hFF)
                                           nack_cnt <= nack_cnt + 8'd1;
            end
        end
    endgenerate
    logic          nack_found, ack_found, tx_found;
    logic [SW-1:0] nack_sm, ack_sm, tx_sm;
    always_comb begin
        integer i, idx;
        nack_found = 1'b0;  nack_sm = '0;
        ack_found  = 1'b0;  ack_sm  = '0;
        tx_found   = 1'b0;  tx_sm   = '0;

        for (i = 0; i < N; i++) begin
            if (!nack_found && nack_pend_v[i] && !sm_clr[i]) begin
                nack_found = 1'b1;  nack_sm = SW'(i);
            end
            if (!ack_found && ack_pend_v[i] && !sm_clr[i]) begin
                ack_found = 1'b1;   ack_sm = SW'(i);
            end
        end

        for (i = 0; i < N; i++) begin
            idx = int'(rr_ptr) + i;
            if (idx >= N) idx = idx - N;
            if (!tx_found && tx_elig_v[idx] && !sm_clr[idx]) begin
                tx_found = 1'b1;    tx_sm = SW'(idx);
            end
        end
    end
    wire do_sel = mosi_load && (state == S_NONE);
    always_comb begin
        nack_start = '0;
        ack_start  = '0;
        rec_start  = '0;
        if (do_sel) begin
            if      (nack_found) nack_start[nack_sm] = 1'b1;
            else if (ack_found)  ack_start[ack_sm]   = 1'b1;
            else if (tx_found)   rec_start[tx_sm]    = 1'b1;
        end
    end
    always_comb begin
        nack_load = '0;
        if (mosi_load && state == S_NACK2) nack_load[cur_sm] = 1'b1;
    end
    logic [7:0]   nxt_byte;
    logic [N-1:0] pop_en;
    logic         kill_now;

    always_comb begin
        nxt_byte = 8'h00;                       // idle / padding
        pop_en   = '0;
        kill_now = killed | sm_clr[cur_sm];

        case (state)
            S_NONE: begin
                if      (nack_found) nxt_byte = {6'b111000, 2'(nack_sm)};              // 0xE0 + s
                else if (ack_found)  nxt_byte = {6'b110100, 2'(ack_sm)};               // 0xD0 + s
                else if (tx_found)   nxt_byte = {2'b10, 2'(tx_sm),
                                                 4'(f_level[tx_sm] - 4'd1)};           // 10ss llll
            end
            S_ACK2:  nxt_byte = kill_now ? 8'h00 : ack_val;
            S_NACK2: nxt_byte = kill_now ? 8'h00 : exp_pos[8*cur_sm +: 8];
            S_PAY: begin
                if (!kill_now && !f_empty[cur_sm]) begin
                    nxt_byte         = f_rd_data[cur_sm];
                    pop_en[cur_sm]   = 1'b1;
                end
            end
            default: ;
        endcase
    end
    assign f_rd_en = pop_en & {N{mosi_load}};
    always_ff @(posedge clk or negedge rst_n) begin
        if (!rst_n) begin
            state  <= S_NONE;
            cur_sm <= '0;
            rem    <= 4'd0;
            ack_val<= 8'd0;
            killed <= 1'b0;
            rr_ptr <= '0;
            shreg  <= 8'd0;
        end else begin
            // Remember a clear that hits the SM whose item is in flight
            if (state != S_NONE && sm_clr[cur_sm]) killed <= 1'b1;

            if (mosi_load) begin
                shreg <= nxt_byte;
                case (state)
                    S_NONE: begin
                        killed <= 1'b0;
                        if (nack_found) begin
                            cur_sm <= nack_sm;
                            state  <= S_NACK2;
                        end else if (ack_found) begin
                            cur_sm  <= ack_sm;
                            ack_val <= c_arr[ack_sm];     
                            state   <= S_ACK2;
                        end else if (tx_found) begin
                            cur_sm <= tx_sm;
                            rem    <= f_level[tx_sm];
                            state  <= S_PAY;
                            rr_ptr <= (int'(tx_sm) == N-1) ? '0 : tx_sm + 1'b1;
                        end
                    end
                    S_ACK2, S_NACK2: state <= S_NONE;
                    S_PAY: begin
                        rem <= rem - 4'd1;
                        if (rem == 4'd1) state <= S_NONE;
                    end
                    default: state <= S_NONE;
                endcase
            end else begin
                if (mosi_shift) shreg <= {shreg[6:0], 1'b0};
                if (clk_idle) begin                         
                    shreg <= 8'd0;
                    state <= S_NONE;
                end
            end
        end
    end
    assign mosi = clk_idle ? 1'b0 : shreg[7];
endmodule
`default_nettype wire
