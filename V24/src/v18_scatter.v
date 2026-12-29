// V18 D4-compatible result scatter. Address and pitch are in BYTES;
// words and cmd_words count 32-bit beats. All controls stay stable from
// start through done. A valid descriptor has natural 4-byte alignment,
// no address wrap, and a pre-cleared halo around the stem (mode 2).
//
// Mode 0: one contiguous write, e.g. Add, GAP, classifier.
// Mode 1: groups x pixels x 4 int8 -> (4*groups) CHW planes.
// Mode 2: 128 HWC4 words per row, 130-word stride, dst is row 0 pixel 0.
//
// Data ownership crosses the two pages only at whole-page boundaries.
// A writer response, not acceptance of its command, releases a page.
`timescale 1ns/1ps
module v18_scatter(
    input  wire        clk,
    input  wire        resetn,
    input  wire        start,
    input  wire [1:0]  mode,
    input  wire [31:0] dst,
    input  wire [31:0] words,
    input  wire [15:0] groups,
    input  wire [15:0] pixels,
    input  wire [31:0] pitch,
    output reg         done,
    output reg         error,
    input  wire [31:0] s_data,
    // D16 成对输入的两项是连续两个 HWC4 像素。输出为同一通道的两个连续 CHW 字。
    input  wire [31:0] s_hi, input wire s_pair,
    output reg [31:0] data_hi, output wire data_pair,
    input  wire [3:0]  s_keep,
    input  wire        s_valid,
    input  wire        s_last,
    output wire        s_ready,
    output wire        cmd_valid,
    output reg  [31:0] cmd_addr,
    output reg  [31:0] cmd_words,
    input  wire        cmd_ready,
    input  wire        wr_done,
    input  wire        wr_error,
    output reg  [31:0] data,
    output wire        valid,
    input  wire        ready,
    // V24 四字包同时置位 s_pair、s_four，按低地址到高地址排列。
    input  wire        s_four,
    input  wire [63:0] s_upper,
    output wire        data_four,
    output reg  [63:0] data_upper
);
    localparam RAW = 2'd0, CHW = 2'd1, ROW = 2'd2;
    localparam IDLE = 3'd0, WAIT_PAGE = 3'd1, COMMAND = 3'd2,
               SEND = 3'd3, RESPONSE = 3'd4;
    reg [2:0] state;
    reg raw_mode, row_mode, fault;
    reg [31:0] left, stride;
    reg [15:0] group_left, pixel_left, plane_size;
    reg [9:0] offset;
    reg [1:0] full;
    reg producer, consumer;
    reg [10:0] page_count [0:1];
    reg [1:0] page_final, group_final;
    reg [1:0] channel;
    reg [31:0] group_base, page_base;
    reg [8:0] issue_left;
    reg [7:0] rd_index;
    reg [95:0] first_three;
    reg [1:0] rd_lane;
    reg rd_valid, mid_valid, out_valid;

    wire live = (state != IDLE);
    wire direct_tx = raw_mode && (state == SEND);
    assign cmd_valid = (state == COMMAND);
    assign valid = out_valid && (!raw_mode || direct_tx);
    assign s_ready = resetn && live && left != 0 &&
                     (raw_mode ? (!out_valid || (direct_tx && ready)) : !full[producer]);
    wire take = s_ready && s_valid;
    // 计数器的单位始终为 32 位字。输入宽度锁定在首个有效拍，输出允许退到双字。
    reg pair_mode, four_mode, have_mode, pair_allowed, four_aligned;
    reg out_pair, out_four;
    wire [2:0] take_words=s_four ? 3'd4 : (s_pair ? 3'd2 : 3'd1);
    wire emit_four=four_mode && four_aligned;
    wire [2:0] issue_words=emit_four ? 3'd4 : (pair_mode ? 3'd2 : 3'd1);
    assign data_pair=out_pair;
    assign data_four=out_four;
    wire final_word = left == take_words;
    wire end_plane = pixel_left == take_words;
    wire end_page = (s_four ? offset==10'd1020 : s_pair ? offset==10'd1022 : (&offset))
                    || end_plane || final_word;
    wire wrong_step = (have_mode && (s_pair!=pair_mode || s_four!=four_mode)) ||
                      (s_pair && !pair_allowed) || (s_four && (!s_pair || row_mode || (raw_mode && (cmd_addr[3:0]!=0 || cmd_words[1:0]!=0))));
    wire bad_beat = take && ((s_keep != 4'hf) || wrong_step || (s_last != final_word) ||
                    (!raw_mode && !row_mode && end_plane &&
                     ((group_left == 16'd1) != final_word)) ||
                    (!raw_mode && final_word && !end_plane));

    // 每 4 个空间位置形成 128 位块。低通道占 [31:0]，最左侧的像素位于 LSB。
    // 上一对的两个字保留在 first_three[95:32]，当前对的顺序为 s_hi、s_data。
    wire [127:0] quartet=s_four ? {s_upper,s_hi,s_data} :
                          s_pair ? {s_hi,s_data,first_three[95:32]} : {s_data,first_three};
    wire [127:0] transposed;
    genvar k;
    generate for (k=0; k<4; k=k+1) begin : g_pack
        assign transposed[32*k+:32]={quartet[96+8*k+:8],quartet[64+8*k+:8],
                                     quartet[32+8*k+:8],quartet[8*k+:8]};
    end endgenerate
    // 两页容量仍为 2×256×128 位。CHW 按四元组编号低两位分四个存储体，
    // 因而每拍可读出同一通道的四个连续字。ROW 每页只有 32 个四元组，单独使用存储体 0。
    (* ram_style="block" *) reg [127:0] pages0 [0:127], pages1 [0:127],
                                        pages2 [0:127], pages3 [0:127];
    reg [127:0] q0,q1,q2,q3;
    wire [6:0] write_index={producer,row_mode ? {1'b0,offset[6:2]} : offset[9:4]};
    wire [6:0] read_index={consumer,row_mode ? {1'b0,rd_index[6:2]} : rd_index[7:2]};
    wire [1:0] write_bank=row_mode ? 2'd0 : offset[3:2];
    wire [127:0] page_data=row_mode ? quartet : transposed;
    wire write_quad=take && !raw_mode && (s_four || (s_pair ? offset[1] : &offset[1:0]));
    wire out_move = !out_valid || ready;
    wire mid_move = !mid_valid || out_move;
    wire rd_move = !rd_valid || mid_move;
    wire issue = (state == SEND) && !raw_mode && rd_move;
    // 130 字步长的首层输出从奇数字开始。先发第一个字，然后将每对的高字
    // 暂存至下一拍与新低字组合。第 65 拍只发末尾保留字，不覆盖左右零边框。
    wire row_shift=row_mode && pair_mode && cmd_addr[2];
    wire tail_only=row_shift && issue_left==0;
    wire issue_last=row_shift ? tail_only : issue_left==issue_words;
    always @(posedge clk) begin
        if(take && !raw_mode) first_three<=quartet[127:32];
        if(write_quad) begin
            case(write_bank)
                2'd0: pages0[write_index]<=page_data;
                2'd1: pages1[write_index]<=page_data;
                2'd2: pages2[write_index]<=page_data;
                2'd3: pages3[write_index]<=page_data;
            endcase
        end
        if(issue && !tail_only) begin
            q0<=pages0[read_index];
            q1<=pages1[read_index];
            q2<=pages2[read_index];
            q3<=pages3[read_index];
        end
    end

    // BRAM、通道选择、输出对齐各一级。每一级在反压时独立保存数据和配套宽度。
    reg [1:0] rd_bank,mid_bank;
    reg rd_pair,rd_four,rd_shift,rd_carry;
    reg mid_pair,mid_four,mid_shift,mid_carry;
    reg [31:0] m0,m1,m2,m3,row_upper,carry;
    always @(posedge clk) begin
        if(!resetn || !live) begin
            rd_valid<=0;
            mid_valid<=0;
            out_valid<=0;
            out_pair<=0;
            out_four<=0;
        end else if(raw_mode) begin
            if(take) begin
                // V24 首层直接写入一对像素，残差四字写回，外部 AXI 仍仅单字。
                out_pair<=s_pair; out_four<=s_four;
                data_hi<=s_hi; data_upper<=s_upper;
                data<=s_data;
                out_valid<=1;
            end else if(valid && ready) out_valid<=0;
        end else begin
            if(rd_move) begin
                rd_valid<=issue;
                rd_lane<=row_mode ? rd_index[1:0] : channel;
                rd_bank<=row_mode ? 2'd0 : rd_index[1:0];
                rd_shift<=row_shift;
                rd_carry<=row_shift && rd_index!=0;
                rd_pair<=pair_mode && (!row_shift || (rd_index!=0 && !tail_only));
                rd_four<=emit_four;
            end
            if(mid_move) begin
                mid_valid<=rd_valid;
                mid_bank<=rd_bank;
                mid_pair<=rd_pair;
                mid_four<=rd_four;
                mid_shift<=rd_shift;
                mid_carry<=rd_carry;
                m0<=q0[rd_lane*32+:32];
                m1<=q1[rd_lane*32+:32];
                m2<=q2[rd_lane*32+:32];
                m3<=q3[rd_lane*32+:32];
                row_upper<=rd_lane[1] ? q0[127:96] : q0[63:32];
            end
            if(out_move) begin
                out_valid<=mid_valid;
                out_pair<=mid_pair;
                out_four<=mid_four;
                if(mid_valid && mid_shift) carry<=row_upper;
                case(mid_bank)
                    2'd0: data<=mid_carry ? carry : m0;
                    2'd1: data<=m1;
                    2'd2: data<=m2;
                    2'd3: data<=m3;
                endcase
                data_hi<=row_mode ? (mid_shift ? m0 : row_upper) : (mid_bank[1] ? m3 : m1);
                data_upper<={m3,m2};
            end
        end
    end

    wire invalid_start = mode == 2'd3 || words == 0 || dst[1:0] != 0 ||
            (mode == RAW && words > 32'd65536) ||
            (mode == ROW && words[6:0] != 0) ||
            (mode == CHW && (pixels == 0 || groups == 0 || pixels[1:0] != 0 ||
             words[1:0] != 0 || pitch[1:0] != 0 || pitch < {16'b0,pixels}));
    wire [10:0] queued = page_count[consumer];
    wire [31:0] next_group = group_base + {stride[29:0],2'b00};
    wire [31:0] next_chunk = page_base + {21'd0,queued};
    wire [31:0] next_row = page_base + 32'd520;
    always @(posedge clk) begin
        if (!resetn) begin
            state <= IDLE;
            done <= 0;
            error <= 0;
            fault <= 0;
            full <= 0;
            left <= 0;
            raw_mode <= 0;
            row_mode <= 0;
            consumer <= 0;
            producer <= 0;
            pair_mode<=0;four_mode<=0;have_mode<=0;pair_allowed<=0;four_aligned<=0;
        end else begin
            done <= 0;
            error <= 0;
            if (bad_beat || (wr_done && wr_error && live)) fault <= 1;
            if (take) begin
                if (!have_mode) begin have_mode<=1; pair_mode<=s_pair; four_mode<=s_four; end
                left <= left - take_words;
                if (!raw_mode) begin
                    offset <= end_page ? 10'd0 : offset + take_words;
                    pixel_left <= end_plane ? plane_size : pixel_left - take_words;
                    if (end_plane && !row_mode) group_left <= group_left - 1'b1;
                    if (end_page) begin
                        full[producer] <= 1;
                        page_count[producer] <= {1'b0,offset} + take_words;
                        page_final[producer] <= final_word;
                        group_final[producer] <= end_plane;
                        producer <= !producer;
                    end
                end
            end
            case (state)
                IDLE: if (start) begin
                    done <= invalid_start;
                    error <= invalid_start;
                    state <= invalid_start ? IDLE : WAIT_PAGE;
                    fault <= 0;
                    full <= 0;
                    consumer <= 0;
                    pair_mode<=0; four_mode<=0; have_mode<=0;
                    pair_allowed<=dst[31] && (mode==ROW || (mode==RAW && dst[2:0]==0 && !words[0]) ||
                                  (mode==CHW && dst[2:0]==0 && pitch[2:0]==0 &&
                                   pixels[2:0]==0 && words[2:0]==0));
                    four_aligned<=mode==CHW && dst[31] && dst[3:0]==0 &&
                                  pitch[3:0]==0 && pixels[3:0]==0 && words[3:0]==0;
                    producer <= 0;
                    raw_mode <= mode == RAW;
                    row_mode <= mode == ROW;
                    left <= words;
                    pixel_left <= mode == ROW ? 16'd128 : pixels;
                    plane_size <= mode == ROW ? 16'd128 : pixels;
                    group_left <= groups;
                    offset <= 0;
                    stride <= pitch;
                    page_base <= dst;
                    group_base <= dst;
                    cmd_addr <= dst;
                    cmd_words <= words;
                end
                WAIT_PAGE: begin
                    channel <= 0;
                    if (raw_mode) begin
                        // Wait for data before reserving the AXI write channel.
                        if (out_valid) state <= COMMAND;
                    end else if (full[consumer]) begin
                        cmd_addr <= page_base;
                        cmd_words <= row_mode ? 32'd128 : {23'd0,queued[10:2]};
                        state <= COMMAND;
                    end
                end
                COMMAND: if (cmd_ready) begin
                    issue_left <= cmd_words[8:0];
                    rd_index <= 0;
                    state <= SEND;
                end
                SEND: begin
                    if (raw_mode) begin
                        if (valid && ready && left == 0) state <= RESPONSE;
                    end else if (issue) begin
                        if (!tail_only) begin
                            rd_index <= rd_index + issue_words;
                            issue_left <= issue_left - issue_words;
                        end
                        if (issue_last) state <= RESPONSE;
                    end
                end
                RESPONSE: if (wr_done) begin
                    if (!raw_mode && !row_mode && channel != 3) begin
                        channel <= channel + 1'b1;
                        cmd_addr <= cmd_addr + stride;
                        state <= COMMAND;
                    end else begin
                        full[consumer] <= 0;
                        consumer <= !consumer;
                        if (raw_mode || page_final[consumer]) begin
                            done <= 1;
                            error <= fault || wr_error;
                            state <= IDLE;
                        end else begin
                            if (row_mode)
                                page_base <= next_row;
                            else if (group_final[consumer]) begin
                                group_base <= next_group;
                                page_base <= next_group;
                            end else
                                page_base <= next_chunk;
                            state <= WAIT_PAGE;
                        end
                    end
                end
                default: state <= IDLE;
            endcase
        end
    end
    // synthesis translate_off
    always @(posedge clk) if(resetn && live)begin
        if(take && wrong_step) $fatal(1,"D16 illegal CHW pair");
        if(issue && pair_mode && (rd_index[0] || issue_left[0]))$fatal(1,"V24 split pair read");
        if(issue && emit_four && (rd_index[1:0]!=0 || issue_left[1:0]!=0))
            $fatal(1,"V24 split quad read");
        if(pair_mode && !row_mode && cmd_valid && (cmd_addr[2:0]!=0 || cmd_words[0]))
            $fatal(1,"D16 unaligned write");
        if(emit_four && cmd_valid && (cmd_addr[3:0]!=0 || cmd_words[1:0]!=0))
            $fatal(1,"V24 unaligned quad write");
        if(valid && data_four && !data_pair)$fatal(1,"V24 missing pair marker");
        if(take && !raw_mode && issue && producer==consumer)$fatal(1,"D16 page ownership");
    end
    // synthesis translate_on
endmodule
