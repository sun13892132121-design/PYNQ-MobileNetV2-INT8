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
    input  wire        ready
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
    reg rd_valid, out_valid;

    wire live = (state != IDLE);
    wire direct_tx = raw_mode && (state == SEND);
    assign cmd_valid = (state == COMMAND);
    assign valid = out_valid && (!raw_mode || direct_tx);
    assign s_ready = resetn && live && left != 0 &&
                     (raw_mode ? (!out_valid || (direct_tx && ready)) : !full[producer]);
    wire take = s_ready && s_valid;
    wire final_word = left == 32'd1;
    wire end_plane = pixel_left == 16'd1;
    wire end_page = (&offset) || end_plane || final_word;
    // TLAST is checked on every accepted beat. Never let an early or
    // missing TLAST shorten an already authorised memory transaction.
    wire bad_beat = take && ((s_keep != 4'hf) || (s_last != final_word) ||
                    (!raw_mode && !row_mode && end_plane &&
                     ((group_left == 16'd1) != final_word)) ||
                    (!raw_mode && final_word && !end_plane));

    // Four pixels make one quartet. The read side sees one full word
    // per lane, ordered little-endian. Rows use the same RAM unmodified.
    wire [127:0] transposed;
    genvar k;
    generate for (k=0; k<4; k=k+1) begin : g_pack
        assign transposed[32*k+:32] = {s_data[8*k+:8],
            first_three[64+8*k+:8], first_three[32+8*k+:8],
            first_three[8*k+:8]};
    end endgenerate
    (* ram_style = "block" *) reg [127:0] pages [0:511];
    reg [127:0] rd_q;
    wire [8:0] write_index = {producer,offset[9:2]};
    wire [8:0] read_index = {consumer,row_mode ? {2'b0,rd_index[7:2]} : rd_index};
    wire out_move = !out_valid || ready;
    wire rd_move = !rd_valid || out_move;
    wire issue = (state == SEND) && !raw_mode && rd_move;
    always @(posedge clk) begin
        if (take && !raw_mode) begin
            first_three <= {s_data,first_three[95:32]};
            if (&offset[1:0]) pages[write_index] <=
                row_mode ? {s_data,first_three} : transposed;
        end
        if (issue) rd_q <= pages[read_index];
    end

    // Synchronous RAM read and a separate registered 4:1 lane mux.
    // Both pipeline stages hold their payload under writer backpressure.
    always @(posedge clk) begin
        if (!resetn || !live) begin
            rd_valid <= 0;
            out_valid <= 0;
        end else if (raw_mode) begin
            if (take) begin
                data <= s_data;
                out_valid <= 1;
            end else if (valid && ready)
                out_valid <= 0;
        end else begin
            if (rd_move) begin
                rd_valid <= issue;
                rd_lane <= row_mode ? rd_index[1:0] : channel;
            end
            if (out_move) begin
                out_valid <= rd_valid;
                case (rd_lane)
                    2'd0: data <= rd_q[31:0];
                    2'd1: data <= rd_q[63:32];
                    2'd2: data <= rd_q[95:64];
                    2'd3: data <= rd_q[127:96];
                endcase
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
        end else begin
            done <= 0;
            error <= 0;
            if (bad_beat || (wr_done && wr_error && live)) fault <= 1;
            if (take) begin
                left <= left - 1'b1;
                if (!raw_mode) begin
                    offset <= end_page ? 10'd0 : offset + 1'b1;
                    pixel_left <= end_plane ? plane_size : pixel_left - 1'b1;
                    if (end_plane && !row_mode) group_left <= group_left - 1'b1;
                    if (end_page) begin
                        full[producer] <= 1;
                        page_count[producer] <= {1'b0,offset} + 1'b1;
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
                        rd_index <= rd_index + 1'b1;
                        issue_left <= issue_left - 1'b1;
                        if (issue_left == 1) state <= RESPONSE;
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
endmodule
