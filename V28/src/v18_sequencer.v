`timescale 1ns/1ps
// One frame per START. 387 private ROM entries drive the V28 unified core.
// Bit 31 tags local byte addresses. Only the two bus engines can access the PS.
module v18_sequencer(
    input wire clk,resetn,start,raw300, input wire [31:0] base_addr,arena_bytes,
    output reg busy,done,output reg [31:0] resize_cycles,
    output reg [31:0] error_code,packet_count,cycles,read_words,write_words,run_cycles,stall_cycles,
    output wire rd_cmd_valid, input wire rd_cmd_ready, output wire [31:0] rd_cmd_addr,rd_cmd_words,
    input wire rd_four,input wire [63:0] rd_upper,output wire allow_four,
    input wire rd_done,rd_error, input wire [31:0] rd_data, rd_hi, input wire rd_pair, rd_valid,output wire rd_ready,
    output wire wr_cmd_valid, input wire wr_cmd_ready, output wire [31:0] wr_cmd_addr,wr_cmd_words,
    input wire wr_done,wr_error, output wire [31:0] wr_data,output wire wr_valid,input wire wr_ready
);
    localparam IDLE=0, CHECK=1, FETCH=2, CONFIGURE=3, ARM=4, ISSUE=5, STREAM=6,
               DRAIN=7, COMMIT=8, ABORTING=9, FINISH=10, RAW_REQ=11, RAW_DATA=12;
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
    wire has_rows=(rom[103:88]!=0) && !(raw300 && packet_count<24);
    wire launch=(state==ARM);
    // V28 仅改内部传输顺序，DDR 权重与原 ROM 保持一致。
    // 首层输出按每通道组 128×128 紧凑存储，DW 在行缓存内补四边。
    wire stem_packet=packet_count<24;
    wire direct_dw=packet_count>=24 && packet_count<32;
    wire residual=rom[185:184]==0 && rom[103:88]==2 && constants==12;
    wire pool=packet_count==385;
    wire classifier=packet_count==386;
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
    wire [383:0] ram_extra;
    wire ram_four;
    // 冻结的 387 包计划中，32 号以后 mode=1 的片上输入行只服务于 PW 或 PW→DW。
    // 前面的首层和独立 DW 均按原宽度工作。权重、偏置、配置和残差都不改动。
    reg matrix_packet;
    // 仅改变固定 PW 包的片上读取顺序。每组含四通道，组内每通道每拍四字。
    // 已分行的描述直接使用原通道跨距。连续描述按原分辨率展开，层内
    // 发生步长二下采样时须使用下采样前的跨度。所有选择均来自只读计划。
    wire pw_matrix=packet_count>=9'd32 && rom[185:184]==2'd1;
    wire pw_transfer=pw_matrix && has_rows;
    wire [15:0] original_words=rom[87:72];
    wire [15:0] original_rows=rom[103:88];
    wire tiled=original_rows>1;
    wire [15:0] flat_stride=packet_count<=67 ? 16'd4096 :
                            packet_count<=92 ? 16'd1024 :
                            packet_count<=210 ? 16'd256 : 16'd64;
    wire [15:0] flat_groups=packet_count<=67 ? (original_words>>12) :
                            packet_count<=92 ? (original_words>>10) :
                            packet_count<=210 ? (original_words>>8) : (original_words>>6);
    // 每组字数 = 每通道字节数。分块时仅截取一部分像素。
    wire [15:0] group_words=tiled ? (original_words<<2) : flat_stride;
    wire [15:0] pw_groups=tiled ? (original_rows>>2) : flat_groups;
    wire [31:0] pw_stride=tiled ? rom[135:104] : {16'b0,flat_stride};
    reg first_part;
    wire use_cache=packet_count>=32 && packet_count<=384;
    wire meta_read=use_cache && !local_read;
    wire pref_issue,pref_ready,pref_finished,pref_error;
    wire [31:0] pref_addr,pref_words;
    wire meta_valid,meta_last,meta_pop,w_fire,w_available,retire;
    wire [8:0] meta_id,w_addr,w_rbase;
    wire [5:0] retire_lines;
    wire [3:0] w_bank;
    wire [127:0] meta_data,w_data;
    reg meta_half,meta_done;
    wire meta_four=matrix_packet && final_part;
    wire [63:0] meta_pair=meta_half ? meta_data[127:64] : meta_data[63:0];
    // 只读段在计算当前包时就能读后续包，内部特征仍按原来的依赖顺序取出。
    v28_prefetch prefetch(
        .clk(clk),.resetn(resetn && !aborting),.start(state==CONFIGURE && packet_count==32),
        .base(base),.cmd_valid(pref_issue),.cmd_ready(rd_cmd_ready),
        .cmd_addr(pref_addr),.cmd_words(pref_words),
        .valid(rd_valid && use_cache),.four(rd_four),.done(rd_done && use_cache),
        .data({rd_upper,rd_hi,rd_data}),.ready(pref_ready),
        .meta_valid(meta_valid),.meta_data(meta_data),.meta_last(meta_last),
        .meta_id(meta_id),.meta_pop(meta_pop),
  .w_fire(w_fire),.w_available(w_available),.w_addr(w_addr),.w_rbase(w_rbase),
  .w_bank(w_bank),.w_data(w_data),.retire(retire),.retire_lines(retire_lines),
        .finished(pref_finished),.error(pref_error));
    // 16 个头字仍逐字解码。矩阵首组系数与后面的权重使用同一 128 位通道。
    // 首层输入允许未对齐的首尾半拍。末层 FC 边收权重边累加。
    assign allow_four=state==RAW_DATA || use_cache ||
                      (stem_packet && !first_part && !final_part) ||
                      (classifier && final_part && !first_part);
    always @(posedge clk) begin
        if (!resetn || aborting) matrix_packet<=0;
        else if(state==CONFIGURE) matrix_packet<=pw_matrix;
    end
    wire ram_pair,ram_initialized;
    wire ram_valid,ram_done,ram_wr_done,ram_ready;
    wire [31:0] core_status,core_error,core_run,core_stall,core_tx;
    wire [31:0] m_data,m_hi,sc_hi;
    wire m_pair,sc_pair,m_four,sc_four,m_eight;
    wire [127:0] m_ext;
    wire tile_valid;
    wire [18:0] tile_addr,tile_stride;
    wire [511:0] tile_data;
    wire [63:0] m_upper,sc_upper;
    wire [3:0] m_keep;
    wire s_ready,m_valid,m_last,m_ready;
    wire sc_done,sc_error,sc_request,sc_accept,sc_valid,sc_ready;
    wire [31:0] sc_addr,sc_words,sc_data;
    wire in_stream=(state==STREAM);
    // 缩放的输出直达首层三行存储体。预处理计数只涵盖原图 DMA 和缩放阶段。
    wire raw_ready,gray_complete,gray_we;
    wire [1:0] gray_bank;
    wire [6:0] gray_row;
    wire [4:0] gray_col;
    wire [63:0] gray_value;
    always @(posedge clk)begin
        if(!resetn || (state==IDLE && start))resize_cycles<=0;
        else if(state==RAW_REQ || state==RAW_DATA)resize_cycles<=resize_cycles+1'b1;
    end
    reg raw_received;
    wire input_valid=in_stream && (local_read ? ram_valid : meta_read ? (meta_valid && !meta_done) : rd_valid);
    // V20 elastic width adapter. Keep both words stable across a stalled
    // consumer. A scalar acceptance of the low half retains TLAST for high.
    reg slot_valid, slot_last, slot_pair, slot_four;
    reg slot_planes,slot_eight;
    reg [383:0] slot_extra;
    reg [63:0] slot_upper;
    wire next_four=local_read ? ram_four : meta_read ? meta_four : rd_four;
    reg [31:0] slot_data, slot_hi;
    wire next_pair=local_read ? ram_pair : meta_read ? 1'b1 : rd_pair;
    wire parallel_act=matrix_packet && local_read;
    wire octet=local_read && direct_dw;
    wire [15:0] next_words=parallel_act ? 16'd16 : octet ? 16'd8 : next_four ? 16'd4 : (next_pair ? 16'd2 : 16'd1);
    wire use_pair;
    wire slot_ready=!slot_valid || (s_ready && (!slot_pair || use_pair));
    wire accept_low=slot_valid && s_ready && slot_pair && !use_pair;
    // 头字和残差每次先发两个字，矩阵参数一次发四个。只有整拍被接收才弹出。
    wire meta_take=meta_read && input_valid && slot_ready;
    assign meta_pop=meta_take && (meta_half || meta_four);
    wire meta_bad=meta_take && ((meta_id!=packet_count[8:0]) || (remaining<next_words) ||
                 (meta_pop && (meta_last!=((remaining==next_words) && (!matrix_packet || final_part)))));
    always @(posedge clk)begin
        if(!resetn || aborting || state==CONFIGURE)begin meta_half<=0;meta_done<=0;end
        else begin
            meta_done<=meta_take && remaining==next_words;
            if(meta_take)meta_half<=!meta_four && !meta_half;
        end
    end
    v28_resize resize(
        .clk(clk),.resetn(resetn&&!aborting),.begin_frame(state==RAW_REQ && rd_cmd_ready),
        .data({rd_upper,rd_hi,rd_data}),.valid(state==RAW_DATA && rd_valid),
        .ready(raw_ready),.complete(gray_complete),
        .gray_we(gray_we),.gray_bank(gray_bank),.gray_row(gray_row),
        .gray_col(gray_col),.gray_value(gray_value));
    always @(posedge clk)begin
        if(!resetn || state==RAW_REQ)raw_received<=0;
        else if(state==RAW_DATA && rd_done)raw_received<=1;
    end
    always @(posedge clk) begin
        if (!resetn || aborting || state==CONFIGURE) begin
            slot_valid<=0; slot_pair<=0; slot_last<=0; slot_four<=0;
            slot_planes<=0;slot_eight<=0;
        end else if (slot_ready) begin
            slot_valid<=input_valid;
            slot_planes<=input_valid && parallel_act;
            slot_eight<=input_valid && octet;
            if(input_valid && (parallel_act||octet))slot_extra<=ram_extra;
            slot_four<=input_valid && next_four;
            slot_upper<=local_read ? ram_upper : meta_read ? meta_data[127:64] : rd_upper;
            slot_data<=local_read ? ram_data : meta_read ? meta_pair[31:0] : rd_data;
            slot_hi<=local_read ? ram_hi : meta_read ? meta_pair[63:32] : rd_hi;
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
        if(input_valid && (parallel_act||octet) && !(ram_four && ram_pair))$fatal(1,"V28 incomplete input group");
    end
    always @(posedge clk)if(resetn && state==CONFIGURE && pw_transfer)begin
        if(!(rom[71] && pw_groups>0 && group_words[3:0]==0 &&
           (group_words*pw_groups)==(original_words*original_rows)))$fatal(1,"V28 invalid grouped length");
    end
    // synthesis translate_on
    wire part_done=local_read ? ram_done : meta_read ? meta_done : rd_done;
    wire [31:0] src_physical=src[31] ? src : base+src;
    // Stalled AXI commands hold their payload until the local master accepts.
    assign rd_cmd_valid=use_cache ? (!aborting && pref_issue) : state==RAW_REQ || (state==ISSUE && !local_read);
    assign rd_cmd_addr=use_cache ? pref_addr : state==RAW_REQ ? base : request;
    assign rd_cmd_words=use_cache ? pref_words : state==RAW_REQ ? 32'd22500 : {16'b0,nwords};
    assign rd_ready=aborting || (use_cache ? pref_ready : ((state==RAW_DATA && raw_ready) ||
                    (in_stream && !local_read && slot_ready)));

    always @(posedge clk) begin
        if(!resetn || aborting)first_part<=0;
        else if(state==CONFIGURE)first_part<=1;
        else if(in_stream && part_done)first_part<=0;
    end
    v28_engine u_engine(
        .raw300(raw300),.band(packet_count[4:3]),.gray_we(gray_we),.gray_bank(gray_bank),
        .gray_row(gray_row),.gray_col(gray_col),.gray_value(gray_value),
  .w_fire(w_fire),.w_available(w_available),.w_addr(w_addr),.w_rbase(w_rbase),
  .w_bank(w_bank),.w_data(w_data),.retire(retire),.retire_lines(retire_lines),
        .stem(stem_packet),.fc(classifier),.s_eight(slot_eight),.m_eight(m_eight),.m_ext(m_ext),
        .direct_dw(direct_dw),.residual(residual),.pool(pool),
        .tap_valid(tile_valid),.tap_addr(tile_addr[14:2]),.tap_step(tile_stride[14:2]),
        .tap_data(tile_data),.b_base(residual_b[16:4]),
        .m_four(m_four),.m_upper(m_upper),
        .frame_out_words(rom[183:168]),
        .clk(clk),.resetn(resetn),.soft_reset(state==CONFIGURE || aborting),.arm(launch),
        .s_four(slot_four),.s_upper(slot_upper),
        .s_planes(slot_planes),.s_extra(slot_extra),
        .s_data(slot_data),.s_hi(slot_hi),.s_pair(slot_pair),.take_two(use_pair),.s_keep(4'hf),
        .s_last(slot_last && (!slot_pair || use_pair)),.s_valid(slot_valid),.s_ready(s_ready),
        .m_hi(m_hi),.m_pair(m_pair),.m_data(m_data),.m_keep(m_keep),.m_valid(m_valid),.m_ready(m_ready),.m_last(m_last),
        .status(core_status),.run_cycles(core_run),.stall_cycles(core_stall),
        .tx_words(core_tx),
        .error_code(core_error)
    );

    // Two slots break the reverse dependency from AXI write counters to
    // the arithmetic state machine. A full queue may bubble once on resume.
    // 两个弹性槽保存完整的八像素输出、握手标记及 TLAST。
    // [68:37] 为相邻的高 32 位字，bit69 指示高字是否有效。
    reg [263:0] oq0,oq1;
    reg [1:0] level;
    reg put_at,get_at;
    wire out_accept;
    wire [263:0] front=get_at ? oq1 : oq0;
    wire push=m_valid && m_ready;
    wire pop=out_accept && level!=0;
    assign m_ready=!level[1];
    always @(posedge clk) begin
        if (!resetn || aborting || state==CONFIGURE) begin
            level<=0; put_at<=0; get_at<=0;
        end else begin
            if(push) begin
                if(put_at) oq1<={m_eight,m_ext,m_four,m_upper,m_pair,m_hi,m_last,m_keep,m_data};
                else oq0<={m_eight,m_ext,m_four,m_upper,m_pair,m_hi,m_last,m_keep,m_data};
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
        .tile_valid(tile_valid),.tile_addr(tile_addr),.tile_stride(tile_stride),.tile_data(tile_data),
        .s_eight(front[263]),.s_ext(front[262:135]),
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
        .tile_valid(tile_valid),.tile_addr(tile_addr),.tile_stride(tile_stride),.tile_data(tile_data),
        .r_planes(matrix_packet),.r_octet(direct_dw),.r_extra(ram_extra),
        .r_more_rows(rows),.r_stride(step[20:2]),.r_wide(matrix_packet || preamble || pool || classifier),.r_upper(ram_upper),.r_four(ram_four),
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
                    end else if(ram_initialized)begin
                        watchdog<=0;
                        state<=raw300 ? RAW_REQ : FETCH;
                    end
                end
                RAW_REQ: if(rd_cmd_ready) state<=RAW_DATA;
                RAW_DATA: begin
                    watchdog<=watchdog+1'b1;
                    if(rd_error || (rd_valid && rd_ready && !rd_four) || (&watchdog))begin
                        error_code<=32'h1800_0027;state<=ABORTING;
                    end else if(raw_received && gray_complete)begin
                        if(read_words!=22500)begin error_code<=32'h1800_0028;state<=ABORTING;end
                        else state<=FETCH;
                    end
                end
                FETCH: state<=CONFIGURE; // synchronous ROM latency
                CONFIGURE: begin
                    watchdog<=0; scattered<=0;
                    src<=direct_dw ? (32'h80000000 | {13'd0,packet_count[2:0],16'd0}) : rom[71:40];
                    width_words<=direct_dw ? 16'd16384 : pw_transfer ? group_words : original_words;
                    // 残差的 B 支路已在投影写回时捕获，只需从主缓存读 A。
                    rows<=!has_rows ? 16'd0 : residual ? 16'd1 : pw_transfer ? pw_groups : original_rows;
                    step<=pw_transfer ? pw_stride : rom[135:104];
                    dest<=stem_packet ? compact : target[31]?target:base+target;
                    request<=base+constant_offset;
                    params_tail<=base+constant_offset+32'd64;
                    nwords<=(pw_matrix || (has_rows && !preamble)) ? 16'd16 : constants+16'd16;
                    tail<=(has_rows && !preamble) ? constants : 16'd0;
                    final_part<=!has_rows && !pw_matrix;
                    state<=ARM;
                end
                ARM: state<=ISSUE;
                ISSUE: if(local_read || meta_read || rd_cmd_ready) begin
                    remaining<=nwords; state<=STREAM;
                end
                STREAM: begin
                    // 第 4 个头字是权重数。权重走独立写口，主数据流只接收余下的参数。
                    if(meta_take && matrix_packet && first_part && remaining==14)
                        tail<=constants-meta_pair[47:32];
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
                DRAIN: if(scattered && core_status[9] && (packet_count!=384 || pref_finished)) state<=COMMIT;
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
            if(use_cache && state>=FETCH && state<=COMMIT && (rd_error || pref_error || meta_bad)) begin
                error_code<=32'h1800_0029;state<=ABORTING;
            end
            if(state>=ISSUE && state<=DRAIN) begin
                if(rd_error || wr_error || sc_error || core_status[10] || (&watchdog)) begin
                    error_code<={8'h18,3'b0,(&watchdog),sc_error,wr_error,rd_error,core_status[10],core_error[15:0]};
                    state<=ABORTING;
                end
            end
        end
    end
endmodule
