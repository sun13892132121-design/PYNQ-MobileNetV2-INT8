`timescale 1ns/1ps
// V21 专用激活缓存，1344 KiB。只存中间特征，参数与 19 个分数仍走 DDR。
// 内部虚拟地址的 bit31 是片上标记。上层取原字节地址的 [20:2] 作为 32 位字序号，
// 容量由静态描述表决定。32 位数据只是原样搬运，INT8、有符号数由计算核解释。
// W16 只对选定的连续 16 字节对齐激活行启用四字读。其他命令沿用原单/双字接口。
// V24 支持连续跨行读及四字写，保留单字和双字协议。地址、长度和步长均以 32 位字计。
module v18_scratch(
    input wire clk, resetn, output wire initialized,
    input wire r_wide, output wire r_four, output wire [63:0] r_upper,
    input wire r_start, input wire [18:0] r_index, input wire [15:0] r_words,
    output wire [31:0] r_data, r_hi, output wire r_pair, r_valid, input wire r_ready, output reg r_done,
    input wire w_start, input wire [18:0] w_index, input wire [15:0] w_words,
    input wire w_pair, input wire [31:0] w_hi, w_data, input wire w_valid, output wire w_ready, output reg w_done,
    input wire w_four, input wire [63:0] w_upper,
    input wire [15:0] r_more_rows, input wire [18:0] r_stride
);
    // 一个 URAM288 的 4096 个地址各使用 64 个有效位，无 ECC。每片对应 32 KiB。
    // 4 级读流水给级联和高位地址选择留出布线空间。regceb 常开，飞行中的数据会返回，
    // 因此必须预留完整响应队列。不能只在接收端 READY 变低时关 enb。
    localparam integer BITS=1344*8192, P=4, AW=$clog2(BITS/128);
    localparam integer CLEAR_STEM=1;
    reg clearing;
    reg [17:0] clear_addr;
    assign initialized=!clearing;

    // V24 紧凑存储首层，边框由窗口生成。保留冷启动清零，帧间无额外清零。
    always @(posedge clk) begin
        if(!resetn) begin
            clearing <= CLEAR_STEM != 0;
            clear_addr <= 0;
        end else if(clearing) begin
            clear_addr <= clear_addr+1'b1;
            if(clear_addr==17'd67599) clearing<=0;
        end
    end

    reg [18:0] ra, wa;
    reg [15:0] pending, remain;
    // r_more_rows 不含当前行。始终提前保存下一行首地址，避免列尾经加法器再发地址。
    // 同一命令所有行共享 8 个响应信用，只有最后一行的尾拍写入 last。
    reg [15:0] more_rows, line_words;
    reg [18:0] next_line, line_stride;
    reg wide_row;
    wire quad_next=wide_row && !ra[1] && !ra[0] && pending>=4;
    wire pair_next=!ra[0] && pending>1;
    wire [2:0] advance=quad_next ? 3'd4 : (pair_next ? 3'd2 : 3'd1);
    wire final_next=(pending=={13'd0,advance});
    reg [3:0] issued, returned, retired;
    wire [3:0] reserved=issued-retired;
    wire fetch=resetn && initialized && pending!=0 && reserved<8;
    wire put=w_valid && w_ready;
    assign w_ready=resetn && initialized && remain!=0;
    wire [2:0] w_step=w_four ? 3'd4 : (w_pair ? 3'd2 : 3'd1);
    wire [7:0] half_mask=w_pair ? 8'hff : (wa[0] ? 8'hf0 : 8'h0f);
    wire [15:0] mask=(clearing || w_four) ? 16'hffff : (wa[1] ? {half_mask,8'd0} : {8'd0,half_mask});
    wire [63:0] wr_half={(w_pair ? w_hi : w_data),w_data};
    // 四字写只涉及一个对齐的 128 位地址。首层奇数起点由 scatter 在行首、行尾拆单。
    wire [127:0] wr_data={w_four ? w_upper : wr_half,wr_half};
    wire [127:0] q;
    wire [AW-1:0] read_addr=ra[AW+1:2];
    wire [AW-1:0] write_addr=clearing ? clear_addr[AW:1] : wa[AW+1:2];
    xpm_memory_sdpram #(
        .MEMORY_SIZE(BITS), .MEMORY_PRIMITIVE("ultra"),
        .CLOCKING_MODE("common_clock"), .CASCADE_HEIGHT(3),
        .ADDR_WIDTH_A(AW), .ADDR_WIDTH_B(AW), .USE_MEM_INIT(0),
        .WRITE_DATA_WIDTH_A(128), .BYTE_WRITE_WIDTH_A(8),
        .READ_DATA_WIDTH_B(128), .READ_LATENCY_B(P),
        .WRITE_MODE_B("read_first"), .SIM_ASSERT_CHK(1)
    ) data_store (
        .clka(clk), .ena(resetn && (clearing || put)), .wea(mask),
        .addra(write_addr), .dina(clearing ? 128'd0 : wr_data),
        .clkb(clk), .enb(fetch), .regceb(1'b1), .rstb(1'b0),
        .addrb(read_addr), .doutb(q), .sleep(1'b0),
        .injectsbiterra(1'b0), .injectdbiterra(1'b0), .sbiterrb(), .dbiterrb()
    );

    // 拍 n 发地址，拍 n+P 将数据与随行的 last/pair/odd 一起入队。
    // 低 3 位寻址 8 槽，第 4 位区分满/空。reserved 同时计入流水线内和已入队的拍。
    // 当 r_valid=1 且 r_ready=0 时，读指针不动，输出的低字、高字和 pair 均保持。
    reg [P-1:0] valid_pipe, last_pipe, pair_pipe, odd_pipe, half_pipe, quad_pipe;
    wire [63:0] half_data=half_pipe[P-1] ? q[127:64] : q[63:0];
    (* ram_style="distributed" *) reg [130:0] fifo [0:7];
    wire [130:0] front=fifo[retired[2:0]];
    assign r_valid=returned!=retired;
    assign r_four=front[130];
    assign r_upper=front[129:66];
    assign r_pair=front[64];
    assign r_hi=front[63:32];
    assign r_data=front[31:0];
    always @(posedge clk) begin
        if(valid_pipe[P-1])
            fifo[returned[2:0]] <= {quad_pipe[P-1],q[127:64],last_pipe[P-1],pair_pipe[P-1],
                                    half_data[63:32],odd_pipe[P-1] ? half_data[63:32] : half_data[31:0]};
    end
    always @(posedge clk) begin
        if(!resetn) begin
            ra<=0; wa<=0; pending<=0; remain<=0; r_done<=0; w_done<=0;
            issued<=0; returned<=0; retired<=0;
            more_rows<=0; line_words<=0; next_line<=0; line_stride<=0;
            half_pipe<=0; quad_pipe<=0; wide_row<=0;
            valid_pipe<=0; last_pipe<=0; pair_pipe<=0; odd_pipe<=0;
        end else begin
            r_done<=0;
            w_done<=0;
            valid_pipe<={valid_pipe[P-2:0],fetch};
            last_pipe<={last_pipe[P-2:0],final_next && more_rows==0};
            pair_pipe<={pair_pipe[P-2:0],pair_next};
            odd_pipe<={odd_pipe[P-2:0],ra[0]};
            half_pipe<={half_pipe[P-2:0],ra[1]};
            quad_pipe<={quad_pipe[P-2:0],quad_next};
            if(r_start) begin
                // 不支持整行四字时，整条命令保持旧协议，避免单个字跨越命令边界。
                wide_row<=r_wide && r_index[1:0]==0 && r_words[1:0]==0 &&
                          (r_more_rows==0 || r_stride[1:0]==0);
                more_rows<=r_wide ? r_more_rows : 16'd0;
                next_line<=r_index+r_stride;
                line_stride<=r_stride;
                line_words<=r_words;
                ra<=r_index;
                pending<=r_words;
            end else if(fetch) begin
                if(final_next && more_rows!=0) begin
                    ra<=next_line;
                    pending<=line_words;
                    next_line<=next_line+line_stride;
                    more_rows<=more_rows-1'b1;
                end else begin
                    ra<=ra+advance;
                    pending<=pending-advance;
                end
                issued<=issued+1'b1;
            end
            if(valid_pipe[P-1]) returned<=returned+1'b1;
            if(r_valid && r_ready) begin
                retired<=retired+1'b1;
                r_done<=front[65];
            end
            if(w_start) begin
                wa<=w_index;
                remain<=w_words;
            end else if(put) begin
                wa<=wa+w_step;
                remain<=remain-w_step;
                w_done<=remain==w_step;
            end
        end
    end

    // 仅在仿真中把越界、溢出或生命周期错误提前定位到片上端口。
    // synthesis translate_off
    always @(posedge clk) if(resetn) begin
        if(fetch && ra>=BITS/32) $fatal(1,"V24 read outside scratch");
        if(put && w_four && (!w_pair || wa[1:0]!=0 || remain[1:0]!=0))
            $fatal(1,"V24 unaligned URAM quad");
        if(fetch && wide_row && !quad_next) $fatal(1,"W16 unaligned prefetch");
        if(r_valid && r_four && !r_pair) $fatal(1,"W16 four-lane marker");
        if(reserved>8) $fatal(1,"response FIFO overflow");
        if(r_start && (reserved!=0 || pending!=0 || !initialized || r_words==0 ||
                      r_index+r_words>BITS/32)) $fatal(1,"scratch read command");
        if(w_start && (remain!=0 || !initialized || w_words==0 ||
                      w_index+w_words>BITS/32)) $fatal(1,"scratch write command");
        // 奇数起点行的首字单发后，剩余字数为奇数，最后一字仍须单发。
        if(put && w_pair && (wa[0] || remain<2)) $fatal(1,"D16 URAM write pair");
        if(fetch && put && read_addr==write_addr) $fatal(1,"scratch collision");
    end
    // synthesis translate_on
endmodule
