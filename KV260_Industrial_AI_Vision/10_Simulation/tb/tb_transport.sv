`timescale 1ns/1ps
// V21 主口独立单元回归。读引擎与写引擎同时工作，模拟内存按地址产生确定数据。
// 三种写通道顺序分别迫使 W 先到、AW 先到和随机相遇。每个突发单独检查地址、
// 长度、4 KiB 边界和 WLAST/RLAST，半字拍检查 WSTRB。主动注入响应故障并等排空。
// 所有信号在下降沿驱动，上升沿记录握手，避免非阻塞更新与测试程序竞争。
module tb_transport;
    reg clk=0,resetn=0,cmd_valid=0;
    always #5 clk=~clk;
    reg [31:0] cmd_addr=0,cmd_words=0;
    wire rd_ok,rd_done,rd_error;
    wire [31:0] d0,d1;
    wire pair,rd_valid;
    reg rd_ready=0;
    wire [31:0] araddr;
    wire [7:0] arlen;
    wire arvalid,rready;
    reg arready=0;
    reg [63:0] rdata=0;
    reg [1:0] rresp=0;
    reg rlast=0,rvalid=0;
    v18_reader rd(.clk(clk),.resetn(resetn),.cmd_valid(cmd_valid),.cmd_ready(rd_ok),
        .cmd_addr(cmd_addr),.cmd_words(cmd_words),.done(rd_done),.error(rd_error),
        .data(d0),.data_hi(d1),.pair(pair),.valid(rd_valid),.ready(rd_ready),
        .araddr(araddr),.arlen(arlen),.arvalid(arvalid),.arready(arready),
        .rdata(rdata),.rresp(rresp),.rlast(rlast),.rvalid(rvalid),.rready(rready));
    wire wr_ok,wr_done,wr_error,wr_ready;
    reg [31:0] din;
    reg wr_valid=0;
    wire [31:0] awaddr;
    wire [7:0] awlen;
    wire awvalid,wvalid,wlast,bready;
    wire [63:0] wdata;
    wire [7:0] wstrb;
    reg awready=0,wready=0,bvalid=0;
    reg [1:0] bresp=0;
    v18_writer wr(.clk(clk),.resetn(resetn),.cmd_valid(cmd_valid),.cmd_ready(wr_ok),
        .cmd_addr(cmd_addr),.cmd_words(cmd_words),.done(wr_done),.error(wr_error),
        .data(din),.valid(wr_valid),.ready(wr_ready),
        .awaddr(awaddr),.awlen(awlen),.awvalid(awvalid),.awready(awready),
        .wdata(wdata),.wvalid(wvalid),.wstrb(wstrb),.wlast(wlast),.wready(wready),
        .bresp(bresp),.bvalid(bvalid),.bready(bready));

    integer received=0,submitted=0,responses=0,sent=0;
    integer early_w=0,early_aw=0,ar_stall=0,aw_stall=0,w_stall=0,rd_stall=0,wr_stall=0;
    integer low=0,high=0,full=0,ncase=0,invalid=0,injected=0;
    integer cycles=0;
    reg [31:0] seed=32'h9d76af15;
    always @(posedge clk) begin
        seed<=seed^(seed<<13)^(seed>>17)^(seed<<5);
        cycles<=cycles+1;
        if(cycles>2000000) $fatal(1,"transport timeout");
    end
    function automatic [31:0] pattern(input [31:0] a);
        pattern=(a*32'h87236435)^32'hd5a8bf17;
    endfunction
    function automatic integer burst(input [31:0] start,input integer left);
        integer room;
        begin
            room=16-start[6:3];
            burst=left<room?left:room;
        end
    endfunction
    task automatic reject(input [31:0] a,input [31:0] n);
        begin
            @(negedge clk);cmd_addr=a;cmd_words=n;cmd_valid=1;
            @(posedge clk);if(!(wr_ok && rd_ok)) $fatal(1,"busy at rejection");
            @(negedge clk);cmd_valid=0;
            if(!rd_done || !rd_error || !wr_done || !wr_error) $fatal(1,"malformed command accepted");
            repeat(4) begin
                @(negedge clk);
                if(arvalid || awvalid || wvalid || rd_valid) $fatal(1,"invalid command issued");
            end
            invalid=invalid+1;
        end
    endtask
    // 故障选择 1 为读响应错误，2 为写响应错误，3 为错误 RLAST（数据仍完整送出）。
    task automatic drive(input [31:0] a,input integer n,input integer order,input integer fault);
        integer t,read_cmd,write_cmd,rb,wb,ar_count,aw_count,b_count,wlast_count;
        integer cons,prod,bound,beat_total;
        reg [31:0] address,first;
        reg [7:0] mask;
        reg [39:0] ar_ref,aw_ref;
        reg [72:0] w_ref;
        reg [64:0] d_ref;
        reg hold_ar,hold_aw,hold_w,hold_r,hold_b,hold_rd,hold_wr;
        reg fin_r,fin_w,test_last,two;
        begin
            t=0; read_cmd=0;write_cmd=0;rb=0;wb=0;ar_count=0;aw_count=0;b_count=0;wlast_count=0;
            cons=0;prod=0;fin_r=0;fin_w=0;
            hold_ar=0;hold_aw=0;hold_w=0;hold_r=0;hold_b=0;hold_rd=0;hold_wr=0;
            first={a[31:3],3'b000};
            beat_total=(n+1+a[2])>>1;
            @(negedge clk);cmd_addr=a;cmd_words=n;cmd_valid=1;
            @(posedge clk);if(!(wr_ok && rd_ok)) $fatal(1,"busy at launch");
            @(negedge clk);cmd_valid=0;
            while(!fin_r || !fin_w) begin
                // 前 300 拍停止下游读取，以验证读 FIFO 预留和写通道限流。
                arready=|seed[1:0];
                rd_ready=t>300 && |seed[3:2];
                if(!hold_r) begin
                    rvalid=(rb<read_cmd) && |seed[5:4];
                    address=first+8*rb;
                    rdata={pattern(address+4),pattern(address)};
                    test_last=address[6:3]==15 || rb+1==beat_total;
                    rlast=(fault==3 && rb==0)?!test_last:test_last;
                    rresp=(fault==1 && rb==0)?2'b10:0;
                end
                if(!hold_wr) begin
                    wr_valid=prod<n && |seed[7:6];
                    din=pattern(a+4*prod);
                end
                awready=(order!=1 || wb>0) && |seed[9:8];
                wready=(order!=2 || aw_count>0) && |seed[11:10] && (t>300 || order==1);
                if(!hold_b) begin
                    bvalid=b_count<aw_count && b_count<wlast_count && |seed[13:12];
                    bresp=(fault==2 && b_count==0)?2'b10:0;
                end
                @(posedge clk);
                if(hold_ar && (!arvalid || {araddr,arlen}!==ar_ref)) $fatal(1,"AR stall");
                if(hold_aw && (!awvalid || {awaddr,awlen}!==aw_ref)) $fatal(1,"AW stall");
                if(hold_w && (!wvalid || {wdata,wstrb,wlast}!==w_ref)) $fatal(1,"W stall");
                if(hold_rd && (!rd_valid || {d0,d1,pair}!==d_ref)) $fatal(1,"read stall");
                hold_ar=arvalid&&!arready;ar_ref={araddr,arlen};
                hold_aw=awvalid&&!awready;aw_ref={awaddr,awlen};
                hold_w=wvalid&&!wready;w_ref={wdata,wstrb,wlast};
                hold_rd=rd_valid&&!rd_ready;d_ref={d0,d1,pair};
                hold_wr=wr_valid&&!wr_ready;
                hold_r=rvalid&&!rready;
                hold_b=bvalid&&!bready;
                ar_stall=ar_stall+hold_ar; aw_stall=aw_stall+hold_aw; w_stall=w_stall+hold_w;
                rd_stall=rd_stall+hold_rd; wr_stall=wr_stall+hold_wr;
                if(arvalid && arready) begin
                    address=first+8*read_cmd;
                    bound=burst(address,beat_total-read_cmd);
                    if(bound<=0 || araddr!==address || arlen+1!==bound || araddr[11:0]+8*bound>4096)
                        $fatal(1,"AR range");
                    read_cmd=read_cmd+bound;ar_count=ar_count+1;
                end
                if(rvalid && rready) rb=rb+1;
                if(rd_valid && rd_ready) begin
                    address=a+cons*4;
                    two=!address[2] && cons+1<n;
                    if(cons>=n || pair!==two || d0!==pattern(address)) $fatal(1,"read low");
                    if(two && d1!==pattern(address+4)) $fatal(1,"read high");
                    cons=cons+(two?2:1);
                end
                if(wr_valid && wr_ready) prod=prod+1;
                if(awvalid && awready) begin
                    address=first+8*write_cmd;
                    bound=burst(address,beat_total-write_cmd);
                    if(bound<=0 || awaddr!==address || awlen+1!==bound || awaddr[11:0]+8*bound>4096)
                        $fatal(1,"AW range");
                    write_cmd=write_cmd+bound;
                    if(order==2 && !wb && !aw_count) early_aw=early_aw+1;
                    aw_count=aw_count+1;
                end
                if(wvalid && wready) begin
                    address=first+8*wb;
                    mask=(wb==0 && a[2])?8'hf0:((wb+1==beat_total && (n+a[2])%2)?8'h0f:8'hff);
                    if(wstrb!==mask) $fatal(1,"WSTRB");
                    if(mask[0] && wdata[31:0]!==pattern(address)) $fatal(1,"write low");
                    if(mask[4] && wdata[63:32]!==pattern(address+4)) $fatal(1,"write high");
                    if(mask==8'hf0) high=high+1;
                    else if(mask==8'h0f) low=low+1;
                    else full=full+1;
                    test_last=address[6:3]==15 || wb+1==beat_total;
                    if(wlast!==test_last) $fatal(1,"WLAST");
                    if(wlast) wlast_count=wlast_count+1;
                    if(order==1 && !wb && !aw_count) early_w=early_w+1;
                    wb=wb+1;
                end
                if(bvalid && bready) b_count=b_count+1;
                if(rd_done) begin
                    if(rd_error!==(fault==1 || fault==3) || cons!=n || rb!=beat_total || read_cmd!=rb)
                        $fatal(1,"read completion");
                    fin_r=1;
                end
                if(wr_done) begin
                    if(wr_error!==(fault==2) || prod!=n || b_count!=aw_count || wlast_count!=b_count ||
                       wb!=beat_total || write_cmd!=wb) $fatal(1,"write completion");
                    fin_w=1;
                end
                t=t+1;
                if(t>4*n+4000) $fatal(1,"command timeout a=%h n=%0d t=%0d",a,n,t);
                @(negedge clk);
            end
            arready=0;awready=0;wready=0;rvalid=0;bvalid=0;wr_valid=0;rd_ready=0;
            received=received+cons;submitted=submitted+prod;responses=responses+b_count;sent=sent+ar_count;
            ncase=ncase+1;
            if(fault!=0) injected=injected+1;
        end
    endtask
    integer j;
    initial begin
        repeat(5) @(negedge clk);resetn=1;
        reject(32'h00100001,1);reject(32'h00400000,0);
        reject(32'h00400000,65537);reject(32'hfffffffc,2);
        for(j=0;j<32;j=j+1)
            drive(32'h00400f80+j*4,(j*101)%257+1,j%3,0);
        drive(32'h00400ffc,1,1,0);
        drive(32'h00400000,1,2,0);
        drive(32'h00400000,4097,2,1);
        drive(32'h20000fc4,4097,1,2);
        drive(32'h10000044,257,0,3);
        drive(32'h00400ffc,65536,0,0);
        drive(32'hfffc0000,65536,2,0);
        if(!early_w || !early_aw || !ar_stall || !aw_stall || !w_stall || !rd_stall ||
           !wr_stall || !low || !high || !full || received!=submitted || sent!=responses)
            $fatal(1,"coverage holes");
        $display("PASS V21_TRANSPORT commands=%0d invalid=%0d faults=%0d words=%0d bursts=%0d W_first=%0d AW_first=%0d AR_pause=%0d AW_pause=%0d W_pause=%0d RD_pause=%0d WR_pause=%0d low=%0d high=%0d full=%0d",
          ncase,invalid,injected,received,sent,early_w,early_aw,ar_stall,aw_stall,w_stall,rd_stall,wr_stall,low,high,full);
        $finish;
    end
endmodule
