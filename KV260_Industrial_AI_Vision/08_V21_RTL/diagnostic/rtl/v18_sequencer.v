`timescale 1ns/1ps
// One frame per START. 387 private ROM entries drive the V20 dual-word core.
// Bit 31 tags local byte addresses. Only the two bus engines can access the PS.
module v18_sequencer(
    input wire [2:0] operation,
    input wire clk,resetn,start, input wire [31:0] base_addr,arena_bytes,
    output reg busy,done,
    output reg [31:0] error_code,packet_count,cycles,read_words,write_words,run_cycles,stall_cycles,
    output wire rd_cmd_valid, input wire rd_cmd_ready, output wire [31:0] rd_cmd_addr,rd_cmd_words,
    input wire rd_done,rd_error, input wire [31:0] rd_data, rd_hi, input wire rd_pair, rd_valid,output wire rd_ready,
    output wire wr_cmd_valid, input wire wr_cmd_ready, output wire [31:0] wr_cmd_addr,wr_cmd_words,
    input wire wr_done,wr_error, output wire [31:0] wr_data,output wire wr_valid,input wire wr_ready
);
    localparam IDLE=0, CHECK=1, FETCH=2, CONFIGURE=3, ARM=4, ISSUE=5, STREAM=6,
               DRAIN=7, COMMIT=8, ABORTING=9, FINISH=10,
               COPY_ISSUE=11, COPY_STREAM=12;
    // 命令 5、6、7 仅改变 ROM 起止索引；读写地址、头部、系数与算术通路不变。
    // packet_count 为本次完成包数，不能直接把绝对 ROM 索引当作软件计数器。
    reg [8:0] first_packet, last_local;
    wire [8:0] rom_address=first_packet+packet_count[8:0];
    // 只开放固定的 4097 个字，覆盖 4 KiB 边界与末拍低 4 字节写入。
    // 最高合法基址下写区仍在 2 GiB 以内，读写区域互不重叠。
    localparam [31:0] COPY_SRC=32'h00600040, COPY_DST=32'h00701fc0, COPY_WORDS=32'd4097;
    reg copy_rd_cmd, copy_wr_cmd, copy_rd_done, copy_wr_done;
    reg pending_hi;
    reg [31:0] saved_hi;
    reg [3:0] state;
    reg [31:0] base, request, src, dest, step, params_tail;
    reg [15:0] rows, width_words, tail, nwords, remaining;
    reg final_part, scattered, local_write;
    reg [22:0] watchdog;
    wire [223:0] rom;
    v18_plan program_rom(.clk(clk),.index(rom_address),.row(rom));
    wire [31:0] constant_offset={8'b0,rom[23:0]};
    wire [15:0] constants=rom[39:24];
    wire [31:0] target=rom[167:136];
    wire has_rows=(rom[103:88]!=0);
    wire launch=(state==ARM);
    wire aborting=(state==ABORTING);
    wire local_read=request[31];
    wire [31:0] ram_data, ram_hi;
    wire ram_pair;
    wire ram_valid,ram_done,ram_wr_done,ram_ready;
    wire [31:0] core_status,core_error,core_run,core_stall,core_tx;
    wire [31:0] m_data;
    wire [3:0] m_keep;
    wire s_ready,m_valid,m_last,m_ready;
    wire sc_done,sc_error,sc_request,sc_accept,sc_valid,sc_ready;
    wire [31:0] sc_addr,sc_words,sc_data;
    wire in_stream=(state==STREAM);
    wire copy_issue=(state==COPY_ISSUE);
    wire copying=(state==COPY_STREAM);
    wire copy_read=copy_issue && !copy_rd_cmd;
    wire copy_write=copy_issue && !copy_wr_cmd;
    wire input_valid=in_stream && (local_read ? ram_valid : rd_valid);
    // V20 elastic width adapter. Keep both words stable across a stalled
    // consumer. A scalar acceptance of the low half retains TLAST for high.
    reg slot_valid, slot_last, slot_pair;
    reg [31:0] slot_data, slot_hi;
    wire next_pair=local_read ? ram_pair : rd_pair;
    wire use_pair;
    wire slot_ready=!slot_valid || (s_ready && (!slot_pair || use_pair));
    wire accept_low=slot_valid && s_ready && slot_pair && !use_pair;
    always @(posedge clk) begin
        if (!resetn || aborting || state==CONFIGURE) begin
            slot_valid<=0; slot_pair<=0; slot_last<=0;
        end else if (slot_ready) begin
            slot_valid<=input_valid;
            slot_data<=local_read ? ram_data : rd_data;
            slot_hi<=local_read ? ram_hi : rd_hi;
            slot_pair<=next_pair;
            slot_last<=final_part && remaining==(next_pair?16'd2:16'd1);
        end else if(accept_low)begin
            slot_pair<=0;
            slot_data<=slot_hi;
        end
    end
    wire part_done=local_read ? ram_done : rd_done;
    wire [31:0] src_physical=src[31] ? src : base+src;
    // Stalled AXI commands hold their payload until the local master accepts.
    assign rd_cmd_valid=copy_read || ((state==ISSUE) && !local_read);
    assign rd_cmd_addr=copy_issue ? base+COPY_SRC : request;
    assign rd_cmd_words=copy_issue ? COPY_WORDS : {16'b0,nwords};
    // 读端每拍最多 2 字，写端每拍 1 字。高半字待发送期间禁止继续读取。
    // 只有在写端接收当前低字的当拍才允许读端弹出。
    assign rd_ready=aborting || (copying && !pending_hi && wr_ready) ||
                    (in_stream && !local_read && slot_ready);

    cnn_axis_wrapper u_engine(
        .frame_out_words(rom[183:168]),
        .clk(clk),.resetn(resetn),.soft_reset(state==CONFIGURE || aborting),.arm(launch),
        .s_data(slot_data),.s_hi(slot_hi),.s_pair(slot_pair),.take_two(use_pair),.s_keep(4'hf),
        .s_last(slot_last && (!slot_pair || use_pair)),.s_valid(slot_valid),.s_ready(s_ready),
        .m_data(m_data),.m_keep(m_keep),.m_valid(m_valid),.m_ready(m_ready),.m_last(m_last),
        .status(core_status),.core_cycles(),.run_cycles(core_run),.stall_cycles(core_stall),
        .load_cycles(),.tx_cycles(),.rx_words(),.tx_words(core_tx),.argmax(),
        .error_code(core_error),.job_count()
    );

    // Two slots break the reverse dependency from AXI write counters to
    // the arithmetic state machine. A full queue may bubble once on resume.
    reg [36:0] oq0,oq1;
    reg [1:0] level;
    reg put_at,get_at;
    wire out_accept;
    wire [36:0] front=get_at ? oq1 : oq0;
    wire push=m_valid && m_ready;
    wire pop=out_accept && level!=0;
    assign m_ready=!level[1];
    always @(posedge clk) begin
        if (!resetn || aborting || state==CONFIGURE) begin
            level<=0; put_at<=0; get_at<=0;
        end else begin
            if(push) begin
                if(put_at) oq1<={m_last,m_keep,m_data};
                else oq0<={m_last,m_keep,m_data};
                put_at<=!put_at;
            end
            if(pop) get_at<=!get_at;
            if(push!=pop) level<=push ? level+1'b1 : level-1'b1;
        end
    end

    v18_scatter u_scatter(
        .clk(clk),.resetn(resetn && !aborting),.start(launch),
        .mode(rom[185:184]),.dst(dest),.words({16'b0,rom[183:168]}),
        .groups({12'b0,rom[189:186]}),.pixels({1'b0,rom[204:190]}),.pitch({17'b0,rom[219:205]}),
        .done(sc_done),.error(sc_error),.s_data(front[31:0]),.s_keep(front[35:32]),.s_valid(level!=0),
        .s_ready(out_accept),.s_last(front[36]),.cmd_valid(sc_request),.cmd_ready(sc_accept),
        .cmd_addr(sc_addr),.cmd_words(sc_words),.wr_done(local_write ? ram_wr_done : wr_done),
        .wr_error(!local_write && wr_error),.data(sc_data),.valid(sc_valid),.ready(sc_ready)
    );
    assign sc_accept=!aborting && (sc_addr[31] || wr_cmd_ready);
    assign sc_ready=local_write ? ram_ready : wr_ready;
    assign wr_cmd_valid=copy_write || (!aborting && sc_request && !sc_addr[31]);
    assign wr_cmd_addr=copy_issue ? base+COPY_DST : sc_addr;
    assign wr_cmd_words=copy_issue ? COPY_WORDS : sc_words;
    // On a fault only finish an already accepted bounded write. Such a frame
    // is always rejected. Never reset a bus master before the last response.
    assign wr_data=aborting ? 32'd0 : copying ? (pending_hi ? saved_hi : rd_data) : sc_data;
    assign wr_valid=aborting || (copying ? (pending_hi || rd_valid) : (sc_valid && !local_write));
    v18_scratch u_sram(
        .clk(clk),.resetn(resetn && !aborting),.r_start(state==ISSUE && local_read),
        .r_index(request[16:2]),.r_words(nwords),.r_data(ram_data),.r_hi(ram_hi),.r_pair(ram_pair),.r_valid(ram_valid),
        .r_ready(slot_ready && in_stream && local_read),.r_done(ram_done),
        .w_start(sc_request && sc_accept && sc_addr[31]),.w_index(sc_addr[16:2]),
        .w_words(sc_words[15:0]),.w_data(sc_data),.w_valid(local_write && sc_valid),
        .w_ready(ram_ready),.w_done(ram_wr_done)
    );

    always @(posedge clk) begin
        if(!resetn) begin
            first_packet<=0; last_local<=386;
            copy_rd_cmd<=0; copy_wr_cmd<=0; copy_rd_done<=0; copy_wr_done<=0;
            pending_hi<=0; saved_hi<=0;
            state<=IDLE; busy<=0; done<=0; error_code<=0; packet_count<=0;
            cycles<=0; read_words<=0; write_words<=0; run_cycles<=0; stall_cycles<=0;
            local_write<=0; scattered<=0; watchdog<=0;
            base<=0; request<=0; src<=0; dest<=0; step<=0; params_tail<=0;
            rows<=0; width_words<=0; tail<=0; nwords<=0; remaining<=0; final_part<=0;
        end else begin
            done<=0;
            if(busy) cycles<=cycles+1'b1;
            if(rd_valid && rd_ready) read_words<=read_words+(rd_pair ? 2'd2:2'd1);
            if(wr_valid && wr_ready) write_words<=write_words+1'b1;
            if(sc_request && sc_accept) local_write<=sc_addr[31];
            if(sc_done) scattered<=1;
            if((state>=ARM && state<=DRAIN) || copy_issue || copying) watchdog<=watchdog+1'b1;
            case(state)
                IDLE: if(start) begin
                    watchdog<=0; pending_hi<=0;
                    copy_rd_cmd<=0; copy_wr_cmd<=0; copy_rd_done<=0; copy_wr_done<=0;
                    case(operation)
                        5: begin first_packet<=0;  last_local<=23; end // Stem
                        6: begin first_packet<=24; last_local<=7;  end // DW
                        7: begin first_packet<=32; last_local<=3;  end // PW
                        default: begin first_packet<=0; last_local<=386; end
                    endcase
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
                    end else if(operation==4) state<=COPY_ISSUE;
                    else state<=FETCH;
                end
                COPY_ISSUE: begin
                    // 两个内部命令口独立握手。已经受理的一侧不允许重复提交。
                    if(rd_cmd_valid && rd_cmd_ready) copy_rd_cmd<=1;
                    if(wr_cmd_valid && wr_cmd_ready) copy_wr_cmd<=1;
                    if((copy_rd_cmd || rd_cmd_ready) && (copy_wr_cmd || wr_cmd_ready))
                        state<=COPY_STREAM;
                end
                COPY_STREAM: begin
                    if(wr_valid && wr_ready) begin
                        if(pending_hi) pending_hi<=0;
                        else begin pending_hi<=rd_pair; saved_hi<=rd_hi; end
                    end
                    if(rd_done) copy_rd_done<=1;
                    if(wr_done) copy_wr_done<=1;
                    // 最后一个写响应到达才准许软件重新接管 DDR。读写计数另行互检。
                    if(copy_rd_done && copy_wr_done) begin
                        if(read_words!=COPY_WORDS || write_words!=COPY_WORDS || pending_hi)
                            error_code<=32'h21000004;
                        state<=FINISH;
                    end
                end
                FETCH: state<=CONFIGURE; // synchronous ROM latency
                CONFIGURE: begin
                    watchdog<=0; scattered<=0;
                    src<=rom[71:40]; width_words<=rom[87:72]; rows<=rom[103:88];
                    step<=rom[135:104]; dest<=target[31]?target:base+target;
                    request<=base+constant_offset;
                    params_tail<=base+constant_offset+32'd64;
                    nwords<=has_rows ? 16'd16 : constants+16'd16;
                    tail<=has_rows ? constants : 16'd0;
                    final_part<=!has_rows;
                    state<=ARM;
                end
                ARM: state<=ISSUE;
                ISSUE: if(local_read || rd_cmd_ready) begin
                    remaining<=nwords; state<=STREAM;
                end
                STREAM: begin
                    if(input_valid && slot_ready) remaining<=remaining-(next_pair?2'd2:2'd1);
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
                        state<=(packet_count=={23'b0,last_local}) ? FINISH : FETCH;
                    end
                end
                ABORTING: if(rd_cmd_ready && wr_cmd_ready) state<=FINISH;
                FINISH: begin busy<=0; done<=1; state<=IDLE; end
                default: begin error_code<=4; state<=ABORTING; end
            endcase
            // 故障路径沿用原有 ABORTING，排空已提交事务，绝不在 AXI 半途发软件复位。
            if(copy_issue || copying) begin
                if(rd_error || wr_error || (&watchdog)) begin
                    error_code<={8'h21,3'b0,(&watchdog),1'b0,wr_error,rd_error,17'b0};
                    state<=ABORTING;
                end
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
