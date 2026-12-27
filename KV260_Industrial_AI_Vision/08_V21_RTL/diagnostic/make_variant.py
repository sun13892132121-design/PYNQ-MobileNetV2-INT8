"""只在 08_V21_RTL/diagnostic/rtl 输出三个诊断版替换模块。不写正式 RTL。

固定层切片和环回适用于板级调试，没有任意源/目的物理地址寄存器。
若正式版本变动，先核对替换锚点再用新的目录重新生成，防止误改现有发布快照。
"""
from pathlib import Path
import argparse
import hashlib
import json

HERE=Path(__file__).resolve().parent
SRC=HERE.parent/'rtl'


def change(text,anchor,replacement,n=1):
    if text.count(anchor)!=n:
        raise ValueError('Unexpected RTL anchor: '+anchor)
    return text.replace(anchor,replacement)


def control(src):
    src=change(src,'    output reg         start,','''    output reg         start,
    // 诊断指令与 start 同拍锁存。禁止写入任意参数地址或替换 ROM。
    output reg  [2:0]  operation,''')
    src=change(src,'            active <= 0;\n            completed <= 0;','''            active <= 0;
            operation <= 0;
            completed <= 0;''')
    src=change(src,'1, 2: begin','''// 1 完整帧，2 清状态，4 固定拷贝，5/6/7 各运行一层。
                                1, 2, 4, 5, 6, 7: begin''')
    src=change(src,'if (command == 1) begin','''if (command != 2) begin
                                        operation <= command[2:0];''')
    src=change(src,"32'h0021_1113; // KV260 V21, PACB/IP ABI 0x0113","32'h0021_E113; // 只允许诊断驱动识别此 ID")
    return change(src,"12'h034: s_axi_rdata <= n_started;","""12'h034: s_axi_rdata <= n_started;
                    12'h038: s_axi_rdata <= {29'd0,operation}; // 最近一次受理的运行命令""")


def top(src):
    src=change(src,'    wire start, busy, done;','''    // 主接口与通路宽度均不变，operation 只在 PL 内部连接。
    wire [2:0] operation;
    wire start, busy, done;''')
    return change(src,'.start(start), .base_addr(base_addr)', '.operation(operation), .start(start), .base_addr(base_addr)',2)


def sequencer(src):
    src=change(src,'    input wire clk,resetn,start,','    input wire [2:0] operation,\n    input wire clk,resetn,start,')
    src=change(src,'FINISH=10;','''FINISH=10,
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
    reg [31:0] saved_hi;''')
    src=change(src,'.index(packet_count[8:0])','.index(rom_address)')
    src=change(src,'    wire in_stream=(state==STREAM);','''    wire in_stream=(state==STREAM);
    wire copy_issue=(state==COPY_ISSUE);
    wire copying=(state==COPY_STREAM);
    wire copy_read=copy_issue && !copy_rd_cmd;
    wire copy_write=copy_issue && !copy_wr_cmd;''')
    src=change(src,'''    assign rd_cmd_valid=(state==ISSUE) && !local_read;
    assign rd_cmd_addr=request;
    assign rd_cmd_words={16'b0,nwords};
    assign rd_ready=aborting || (in_stream && !local_read && slot_ready);''','''    assign rd_cmd_valid=copy_read || ((state==ISSUE) && !local_read);
    assign rd_cmd_addr=copy_issue ? base+COPY_SRC : request;
    assign rd_cmd_words=copy_issue ? COPY_WORDS : {16'b0,nwords};
    // 读端每拍最多 2 字，写端每拍 1 字。高半字待发送期间禁止继续读取。
    // 只有在写端接收当前低字的当拍才允许读端弹出。
    assign rd_ready=aborting || (copying && !pending_hi && wr_ready) ||
                    (in_stream && !local_read && slot_ready);''')
    src=change(src,'''    assign wr_cmd_valid=!aborting && sc_request && !sc_addr[31];
    assign wr_cmd_addr=sc_addr;
    assign wr_cmd_words=sc_words;''','''    assign wr_cmd_valid=copy_write || (!aborting && sc_request && !sc_addr[31]);
    assign wr_cmd_addr=copy_issue ? base+COPY_DST : sc_addr;
    assign wr_cmd_words=copy_issue ? COPY_WORDS : sc_words;''')
    src=change(src,'''    assign wr_data=aborting ? 32'd0 : sc_data;
    assign wr_valid=aborting || (sc_valid && !local_write);''','''    assign wr_data=aborting ? 32'd0 : copying ? (pending_hi ? saved_hi : rd_data) : sc_data;
    assign wr_valid=aborting || (copying ? (pending_hi || rd_valid) : (sc_valid && !local_write));''')
    src=change(src,'            state<=IDLE; busy<=0; done<=0;', '''            first_packet<=0; last_local<=386;
            copy_rd_cmd<=0; copy_wr_cmd<=0; copy_rd_done<=0; copy_wr_done<=0;
            pending_hi<=0; saved_hi<=0;
            state<=IDLE; busy<=0; done<=0;''')
    src=change(src,'            if(state>=ARM && state<=DRAIN) watchdog<=watchdog+1\'b1;', '''            if((state>=ARM && state<=DRAIN) || copy_issue || copying) watchdog<=watchdog+1'b1;''')
    src=change(src,'                    base<=base_addr; busy<=1; state<=CHECK;', '''                    watchdog<=0; pending_hi<=0;
                    copy_rd_cmd<=0; copy_wr_cmd<=0; copy_rd_done<=0; copy_wr_done<=0;
                    case(operation)
                        5: begin first_packet<=0;  last_local<=23; end // Stem
                        6: begin first_packet<=24; last_local<=7;  end // DW
                        7: begin first_packet<=32; last_local<=3;  end // PW
                        default: begin first_packet<=0; last_local<=386; end
                    endcase
                    base<=base_addr; busy<=1; state<=CHECK;''')
    src=change(src,'                    end else state<=FETCH;', '''                    end else if(operation==4) state<=COPY_ISSUE;
                    else state<=FETCH;''')
    src=change(src,'                FETCH: state<=CONFIGURE;', '''                COPY_ISSUE: begin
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
                FETCH: state<=CONFIGURE;''')
    src=change(src,'state<=(packet_count==386) ? FINISH : FETCH;',"state<=(packet_count=={23'b0,last_local}) ? FINISH : FETCH;")
    return change(src,'            if(state>=ISSUE && state<=DRAIN) begin','''            // 故障路径沿用原有 ABORTING，排空已提交事务，绝不在 AXI 半途发软件复位。
            if(copy_issue || copying) begin
                if(rd_error || wr_error || (&watchdog)) begin
                    error_code<={8'h21,3'b0,(&watchdog),1'b0,wr_error,rd_error,17'b0};
                    state<=ABORTING;
                end
            end
            if(state>=ISSUE && state<=DRAIN) begin''')


def main():
    ap=argparse.ArgumentParser(description=__doc__)
    ap.add_argument('--out',type=Path,required=True)
    args=ap.parse_args()
    rendered={}
    for name,fun in [('control',control),('top',top),('sequencer',sequencer)]:
        f=SRC/('v18_'+name+'.v')
        rendered[f.name]=fun(f.read_text(encoding='utf-8')).encode('utf-8')
    args.out.mkdir(parents=True,exist_ok=False)
    for name,data in rendered.items():
        (args.out/name).write_bytes(data)
        print(name,hashlib.sha256(data).hexdigest())


if __name__=='__main__':
    main()
