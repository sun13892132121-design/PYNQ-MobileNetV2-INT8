`timescale 1ns/1ps
// One frame per START. 387 private ROM entries drive the V24 unified core.
// Bit 31 tags local byte addresses. Only the two bus engines can access the PS.
module v18_sequencer(
    input wire clk,resetn,start, input wire [31:0] base_addr,arena_bytes,
    output reg busy,done,
    output reg [31:0] error_code,packet_count,cycles,read_words,write_words,run_cycles,stall_cycles,
    output wire rd_cmd_valid, input wire rd_cmd_ready, output wire [31:0] rd_cmd_addr,rd_cmd_words,
    input wire rd_four,input wire [63:0] rd_upper,output wire allow_four,
    input wire rd_done,rd_error, input wire [31:0] rd_data, rd_hi, input wire rd_pair, rd_valid,output wire rd_ready,
    output wire wr_cmd_valid, input wire wr_cmd_ready, output wire [31:0] wr_cmd_addr,wr_cmd_words,
    input wire wr_done,wr_error, output wire [31:0] wr_data,output wire wr_valid,input wire wr_ready
);
    localparam IDLE=0, CHECK=1, FETCH=2, CONFIGURE=3, ARM=4, ISSUE=5, STREAM=6,
               DRAIN=7, COMMIT=8, ABORTING=9, FINISH=10;
    reg [3:0] state;
    reg [31:0] base, request, src, dest, step, params_tail;
    reg [15:0] rows, width_words, tail, nwords, remaining;
    reg final_part, scattered, local_write;
    reg [22:0] watchdog;
    wire [223:0] rom;
    v18_plan program_rom(.clk(clk),.index(packet_count[8:0]),.row(rom));
    wire [31:0] constant_offset={8'b0,rom[23:0]};
    wire [15:0] constants=rom[39:24];
    wire [31:0] target=rom[167:136];
    wire has_rows=(rom[103:88]!=0);
    wire launch=(state==ARM);
    // V24 仅改内部传输顺序，DDR 权重与原 ROM 保持一致。
    // 首层输出按每通道组 128×128 紧凑存储，DW 在行缓存内补四边。
    wire stem_packet=packet_count<24;
    wire direct_dw=packet_count>=24 && packet_count<32;
    wire residual=rom[185:184]==0 && rom[103:88]==2 && constants==12;
    wire pool=packet_count==385;
    wire preamble=direct_dw || residual;
    wire [31:0] stem_row=(packet_count<8) ? 0 : (packet_count<16 ? 32'd32256 : 32'd64512);
    wire [31:0] compact=(32'h80000000 | {13'd0,packet_count[2:0],16'd0}) + stem_row;
    wire [31:0] residual_b=rom[71:40]+rom[135:104];
    // 固定计划里的投影结果按 CHW 物理地址旁路到独立的 128 KiB 循环缓存。
    // 最大一次跨层交接为 96 KiB。地址只在完全对齐的四字传输上推进。

    wire aborting=(state==ABORTING);
    wire local_read=request[31];
    wire [31:0] ram_data, ram_hi;
    wire [63:0] ram_upper;
    wire ram_four;
    // 冻结的 387 包计划中，32 号以后 mode=1 的片上输入行只服务于 PW 或 PW→DW。
    // 前面的首层和独立 DW 均按原宽度工作。权重、偏置、配置和残差都不改动。
    reg matrix_packet;
    reg first_part;
    reg [15:0] weight_words;
    // 头的第 3 个字给出 PW 的权重字数。仅最后一段的权重区可以四字直写。
    // V24 全部矩阵包共用同一阵列。头和非矩阵参数保持原有逐字顺序。
    assign allow_four=(matrix_packet && final_part && remaining<=weight_words);
    always @(posedge clk) begin
        if (!resetn || aborting) matrix_packet<=0;
        else if(state==CONFIGURE) matrix_packet<=(packet_count[8:0]>=9'd32 && rom[185:184]==2'd1);
    end
    wire ram_pair,ram_initialized;
    wire ram_valid,ram_done,ram_wr_done,ram_ready;
    wire [31:0] core_status,core_error,core_run,core_stall,core_tx;
    wire [31:0] m_data,m_hi,sc_hi;
    wire m_pair,sc_pair,m_four,sc_four;
    wire [63:0] m_upper,sc_upper;
    wire [3:0] m_keep;
    wire s_ready,m_valid,m_last,m_ready;
    wire sc_done,sc_error,sc_request,sc_accept,sc_valid,sc_ready;
    wire [31:0] sc_addr,sc_words,sc_data;
    wire in_stream=(state==STREAM);
    wire input_valid=in_stream && (local_read ? ram_valid : rd_valid);
    // V20 elastic width adapter. Keep both words stable across a stalled
    // consumer. A scalar acceptance of the low half retains TLAST for high.
    reg slot_valid, slot_last, slot_pair, slot_four;
    reg [63:0] slot_upper;
    wire next_four=local_read ? ram_four : rd_four;
    reg [31:0] slot_data, slot_hi;
    wire next_pair=local_read ? ram_pair : rd_pair;
    wire [15:0] next_words=next_four ? 16'd4 : (next_pair ? 16'd2 : 16'd1);
    wire use_pair;
    wire slot_ready=!slot_valid || (s_ready && (!slot_pair || use_pair));
    wire accept_low=slot_valid && s_ready && slot_pair && !use_pair;
    always @(posedge clk) begin
        if (!resetn || aborting || state==CONFIGURE) begin
            slot_valid<=0; slot_pair<=0; slot_last<=0; slot_four<=0;
        end else if (slot_ready) begin
            slot_valid<=input_valid;
            slot_four<=input_valid && next_four;
            slot_upper<=local_read ? ram_upper : rd_upper;
            slot_data<=local_read ? ram_data : rd_data;
            slot_hi<=local_read ? ram_hi : rd_hi;
            slot_pair<=next_pair;
            slot_last<=final_part && remaining==next_words;
        end else if(accept_low)begin
            slot_pair<=0;
            slot_data<=slot_hi;
        end
    end
    // synthesis translate_off
    always @(posedge clk) if(resetn && !aborting && in_stream) begin
        if(input_valid && slot_ready && remaining<next_words) $fatal(1,"W16 command underflow");
        if(slot_valid && s_ready && slot_four && !(slot_pair && use_pair)) $fatal(1,"W16 lost upper half");
    end
    // synthesis translate_on
    wire part_done=local_read ? ram_done : rd_done;
    wire [31:0] src_physical=src[31] ? src : base+src;
    // Stalled AXI commands hold their payload until the local master accepts.
    assign rd_cmd_valid=(state==ISSUE) && !local_read;
    assign rd_cmd_addr=request;
    assign rd_cmd_words={16'b0,nwords};
    assign rd_ready=aborting || (in_stream && !local_read && slot_ready);

    always @(posedge clk) begin
        if(!resetn || aborting) begin first_part<=0;weight_words<=0;end
        else if(state==CONFIGURE) begin
            first_part<=1;weight_words<=0;
        end else if(in_stream && first_part) begin
            if(input_valid && slot_ready && nwords-remaining==16'd2)
                weight_words<=rd_hi[15:0];
            if(part_done) first_part<=0;
        end
    end
    reg [12:0] tap_index;
    always @(posedge clk)begin
        if(sc_request && sc_accept)tap_index<=sc_addr[16:4];
        else if(sc_valid && sc_ready && sc_four)tap_index<=tap_index+1'b1;
    end
    v24_engine u_engine(
        .direct_dw(direct_dw),.residual(residual),.pool(pool),
        .tap_valid(sc_valid && sc_ready && local_write && sc_four && !residual),
        .tap_addr(tap_index),.tap_data({sc_upper,sc_hi,sc_data}),.b_base(residual_b[16:4]),
        .m_four(m_four),.m_upper(m_upper),
        .frame_out_words(rom[183:168]),
        .clk(clk),.resetn(resetn),.soft_reset(state==CONFIGURE || aborting),.arm(launch),
        .s_four(slot_four),.s_upper(slot_upper),
        .s_data(slot_data),.s_hi(slot_hi),.s_pair(slot_pair),.take_two(use_pair),.s_keep(4'hf),
        .s_last(slot_last && (!slot_pair || use_pair)),.s_valid(slot_valid),.s_ready(s_ready),
        .m_hi(m_hi),.m_pair(m_pair),.m_data(m_data),.m_keep(m_keep),.m_valid(m_valid),.m_ready(m_ready),.m_last(m_last),
        .status(core_status),.run_cycles(core_run),.stall_cycles(core_stall),
        .tx_words(core_tx),
        .error_code(core_error)
    );

    // Two slots break the reverse dependency from AXI write counters to
    // the arithmetic state machine. A full queue may bubble once on resume.
    // 两个弹性槽保持完整的 135 位，包括字数、TLAST 及新增的高 64 位。
    // [68:37] 为相邻的高 32 位字，bit69 指示高字是否有效。
    reg [134:0] oq0,oq1;
    reg [1:0] level;
    reg put_at,get_at;
    wire out_accept;
    wire [134:0] front=get_at ? oq1 : oq0;
    wire push=m_valid && m_ready;
    wire pop=out_accept && level!=0;
    assign m_ready=!level[1];
    always @(posedge clk) begin
        if (!resetn || aborting || state==CONFIGURE) begin
            level<=0; put_at<=0; get_at<=0;
        end else begin
            if(push) begin
                if(put_at) oq1<={m_four,m_upper,m_pair,m_hi,m_last,m_keep,m_data};
                else oq0<={m_four,m_upper,m_pair,m_hi,m_last,m_keep,m_data};
                put_at<=!put_at;
            end
            if(pop) get_at<=!get_at;
            if(push!=pop) level<=push ? level+1'b1 : level-1'b1;
        end
    end

    v18_scatter u_scatter(
        .clk(clk),.resetn(resetn && !aborting),.start(launch),
        .mode(stem_packet ? 2'd0 : rom[185:184]),.dst(dest),.words({16'b0,rom[183:168]}),
        .groups({12'b0,rom[189:186]}),.pixels({1'b0,rom[204:190]}),.pitch({17'b0,rom[219:205]}),
        .done(sc_done),.error(sc_error),.s_four(front[134]),.s_upper(front[133:70]),.s_pair(front[69]),.s_hi(front[68:37]),.s_data(front[31:0]),.s_keep(front[35:32]),.s_valid(level!=0),
        .s_ready(out_accept),.s_last(front[36]),.cmd_valid(sc_request),.cmd_ready(sc_accept),
        .cmd_addr(sc_addr),.cmd_words(sc_words),.wr_done(local_write ? ram_wr_done : wr_done),
        .wr_error(!local_write && wr_error),.data_four(sc_four),.data_upper(sc_upper),.data_hi(sc_hi),.data_pair(sc_pair),.data(sc_data),.valid(sc_valid),.ready(sc_ready)
    );
    assign sc_accept=!aborting && (sc_addr[31] || wr_cmd_ready);
    assign sc_ready=local_write ? ram_ready : wr_ready;
    assign wr_cmd_valid=!aborting && sc_request && !sc_addr[31];
    assign wr_cmd_addr=sc_addr;
    assign wr_cmd_words=sc_words;
    // On a fault only finish an already accepted bounded write. Such a frame
    // is always rejected. Never reset a bus master before the last response.
    // 成对写只在 CHW 到 URAM 路径生效。对外 HP0 仍使用原 32 位写接口。
    // synthesis translate_off
    always @(posedge clk)if(resetn && !aborting && sc_valid && sc_pair && !local_write)
        $fatal(1,"D16 high word forwarded to external writer");
    // synthesis translate_on
    assign wr_data=aborting ? 32'd0 : sc_data;
    assign wr_valid=aborting || (sc_valid && !local_write);
    v18_scratch u_sram(
        .initialized(ram_initialized),
        .clk(clk),.resetn(resetn && !aborting),.r_start(state==ISSUE && local_read),
        .r_more_rows(rows),.r_stride(step[20:2]),.r_wide(matrix_packet || preamble || pool),.r_upper(ram_upper),.r_four(ram_four),
        .r_index(request[20:2]),.r_words(nwords),.r_data(ram_data),.r_hi(ram_hi),.r_pair(ram_pair),.r_valid(ram_valid),
        .r_ready(slot_ready && in_stream && local_read),.r_done(ram_done),
        .w_start(sc_request && sc_accept && sc_addr[31]),.w_index(sc_addr[20:2]),
        .w_words(sc_words[15:0]),.w_four(sc_four),.w_upper(sc_upper),.w_hi(sc_hi),.w_pair(sc_pair),.w_data(sc_data),.w_valid(local_write && sc_valid),
        .w_ready(ram_ready),.w_done(ram_wr_done)
    );

    always @(posedge clk) begin
        if(!resetn) begin
            state<=IDLE; busy<=0; done<=0; error_code<=0; packet_count<=0;
            cycles<=0; read_words<=0; write_words<=0; run_cycles<=0; stall_cycles<=0;
            local_write<=0; scattered<=0; watchdog<=0;
            base<=0; request<=0; src<=0; dest<=0; step<=0; params_tail<=0;
            rows<=0; width_words<=0; tail<=0; nwords<=0; remaining<=0; final_part<=0;
        end else begin
            done<=0;
            if(busy) cycles<=cycles+1'b1;
            if(rd_valid && rd_ready) read_words<=read_words+(rd_four ? 3'd4 : (rd_pair ? 3'd2:3'd1));
            if(wr_valid && wr_ready) write_words<=write_words+1'b1;
            if(sc_request && sc_accept) local_write<=sc_addr[31];
            if(sc_done) scattered<=1;
            if(state>=ARM && state<=DRAIN) watchdog<=watchdog+1'b1;
            case(state)
                IDLE: if(start) begin
                    base<=base_addr; busy<=1; state<=CHECK;
                    cycles<=0; packet_count<=0; read_words<=0; write_words<=0;
                    run_cycles<=0; stall_cycles<=0; error_code<=0;
                end
                CHECK: begin
                    // V21: 8 MiB must end below 0x7ff00000 (PMU reserved from there).
                    // Bit 31 remains reserved for local SRAM, never AArch64 PA[31].
                    if(base[5:0]!=0 || base<32'h00100000 || base>32'h7f700000 ||
                       arena_bytes!=32'h00800000) begin
                        error_code<=1; state<=FINISH;
                    end else if(ram_initialized) state<=FETCH; // cold zero fill completes before the first request
                end
                FETCH: state<=CONFIGURE; // synchronous ROM latency
                CONFIGURE: begin
                    watchdog<=0; scattered<=0;
                    src<=direct_dw ? (32'h80000000 | {13'd0,packet_count[2:0],16'd0}) : rom[71:40];
                    width_words<=direct_dw ? 16'd16384 : rom[87:72];
                    // 残差的 B 支路已在投影写回时捕获，只需从主缓存读 A。
                    rows<=residual ? 16'd1 : rom[103:88];
                    step<=rom[135:104]; dest<=stem_packet ? compact : target[31]?target:base+target;
                    request<=base+constant_offset;
                    params_tail<=base+constant_offset+32'd64;
                    nwords<=(has_rows && !preamble) ? 16'd16 : constants+16'd16;
                    tail<=(has_rows && !preamble) ? constants : 16'd0;
                    final_part<=!has_rows;
                    state<=ARM;
                end
                ARM: state<=ISSUE;
                ISSUE: if(local_read || rd_cmd_ready) begin
                    remaining<=nwords; state<=STREAM;
                end
                STREAM: begin
                    // 矩阵读一次提交整块描述。每行仍独立核对字数，最后一行才退出。
                    if(input_valid && slot_ready) begin
                        if(local_read && matrix_packet && remaining==next_words && rows!=0) begin
                            rows<=rows-1'b1;
                            remaining<=width_words;
                        end else remaining<=remaining-next_words;
                    end
                    if(part_done) begin
                        if(remaining!=0) begin error_code<=2; state<=ABORTING; end
                        else if(rows!=0) begin
                            request<=src_physical; src<=src+step;
                            nwords<=width_words; rows<=rows-1'b1;
                            final_part<=(rows==1 && tail==0); state<=ISSUE;
                        end else if(tail!=0) begin
                            request<=params_tail; nwords<=tail;
                            tail<=0; final_part<=1; state<=ISSUE;
                        end else state<=DRAIN;
                    end
                end
                DRAIN: if(scattered && core_status[9]) state<=COMMIT;
                COMMIT: begin
                    if(core_tx!={16'd0,rom[183:168]}) begin
                        error_code<=3; state<=ABORTING;
                    end else begin
                        run_cycles<=run_cycles+core_run; stall_cycles<=stall_cycles+core_stall;
                        packet_count<=packet_count+1'b1;
                        state<=(packet_count==386) ? FINISH : FETCH;
                    end
                end
                ABORTING: if(rd_cmd_ready && wr_cmd_ready) state<=FINISH;
                FINISH: begin busy<=0; done<=1; state<=IDLE; end
                default: begin error_code<=4; state<=ABORTING; end
            endcase
            if(state>=ISSUE && state<=DRAIN) begin
                if(rd_error || wr_error || sc_error || core_status[10] || (&watchdog)) begin
                    error_code<={8'h18,3'b0,(&watchdog),sc_error,wr_error,rd_error,core_status[10],core_error[15:0]};
                    state<=ABORTING;
                end
            end
        end
    end
endmodule
