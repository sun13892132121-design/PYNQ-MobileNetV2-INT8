`timescale 1ns/1ps
// 人工残差向量，无需权重和图像。覆盖连续双字、单字、混合装载、停顿及两种串行回退。
// 期望值按 64 位有符号乘法计算，不引用被测模块内部的量化或舍入实现。
module tb_residual;
    reg clk = 0;
    always #5 clk = ~clk;
    reg rst = 0, soft_rst = 0, arm = 0;
    reg [15:0] out_len;
    reg [31:0] in_lo, in_hi;
    reg in_valid = 0, pair = 0, last = 0, out_ready = 0;
    wire input_ready, two, out_valid, out_last;
    wire [3:0] keep;
    wire [31:0] out_data, fault, status_i, count_rx, count_tx;
    cnn_axis_wrapper dut(
        .clk(clk), .resetn(rst), .soft_reset(soft_rst), .arm(arm),
        .frame_out_words(out_len), .s_data(in_lo), .s_hi(in_hi),
        .s_pair(pair), .take_two(two), .s_keep(4'hf), .s_last(last),
        .s_valid(in_valid), .s_ready(input_ready), .m_data(out_data),
        .m_valid(out_valid), .m_ready(out_ready), .m_last(out_last), .m_keep(keep),
        .status(status_i), .error_code(fault), .rx_words(count_rx), .tx_words(count_tx));

    reg [31:0] stimulus[0:32800], reference[0:16383];
    integer packet=0, sent=0, got=0, length=0, cycles=0;
    integer words=0, stalls=0, fast_words=0, fallback_words=0, bubbles=0;
    integer rounds=0, saturated=0, fast_count=0, slow_count=0;
    reg [31:0] random_data=32'h3b17_1b2d, random_bus=32'haf8d_b297;
    reg [36:0] saved;
    reg stalled=0;
    reg checking=0, expect_fast=0;
    function automatic integer scale(input integer x,m,s);
        longint signed p,v;
        begin
            p=x; p=p*m;
            v=(p<0) ? -p : p;
            v=(v+(64'd1<<(s-1)))>>s;
            scale=(p<0) ? -v : v;
        end
    endfunction
    task automatic fail(input string reason);
        begin
            $display("FAIL V21_RESIDUAL %s case=%0d tx=%0d rx=%0d length=%0d status=%h err=%h",
                     reason,packet,sent,got,length,status_i,fault);
            $fatal(1);
        end
    endtask

    // 所有检查都在上升沿握手之前读取。长时间反压必须保持数据、LAST 与 KEEP。
    always @(posedge clk) begin
        cycles=cycles+1;
        if(cycles>400000) fail("timeout");
        if(rst && checking) begin
            if(fault!==0) fail("wrapper fault");
            if(stalled && (!out_valid || {out_last,keep,out_data}!==saved)) fail("unstable data");
            stalled=out_valid&&!out_ready;
            if(stalled) begin stalls=stalls+1; saved={out_last,keep,out_data};end
            if(dut.vp && dut.fast_add!==expect_fast) fail("incorrect branch");
            if(dut.vread && dut.fast_add) fast_words=fast_words+1;
            if(out_valid && out_ready) begin
                if(got>=length || keep!==15 || out_last!==(got==length-1)) fail("invalid output extent");
                if(out_data!==reference[got]) begin
                    $display("mismatch %h expected %h",out_data,reference[got]);
                    fail("residual bytes");
                end
                got=got+1; words=words+1;
                if(!expect_fast) fallback_words=fallback_words+1;
            end
        end
    end
    task automatic run_case(input integer n, input bit q14, input integer style, input bit tie);
        integer i,l,u,v,z,tail;
        reg [31:0] word;
        begin
            packet=packet+1; length=n; sent=0; got=0;
            expect_fast=q14 && (n%8==0);
            if(expect_fast) fast_count=fast_count+1;else slow_count=slow_count+1;
            tail=16+n*2;
            for(i=0;i<16;i=i+1) stimulus[i]=0;
            stimulus[0]=32'h50414331; stimulus[1]=2; stimulus[2]=n*2;
            stimulus[4]=1; stimulus[5]=4;
            for(i=6;i<=11;i=i+1) stimulus[i]=1;
            stimulus[13]=n;
            for(i=16;i<tail;i=i+1) begin
                random_data=random_data*32'd1664525+32'd1013904223;
                stimulus[i]=random_data;
            end
            stimulus[16]=32'h807f00ff;
            stimulus[16+n]=32'h80017f01;
            for(i=0;i<4;i=i+1) stimulus[tail+i]=0;
            // 对半舍入时 M_A/2=16384，M_B/2=8192，每个奇数 B 都落在半整数边界。
            stimulus[tail+4]=tie ? 32768 : 49279;
            stimulus[tail+5]=tie ? 16384 : 131069;
            stimulus[tail+6]=q14 ? 1 : 3;
            stimulus[tail+7]=1;
            stimulus[tail+8]=tie ? 1 : 2;
            stimulus[tail+9]=tie ? 1 : 3;
            stimulus[tail+10]=14; stimulus[tail+11]=1;
            for(i=0;i<n;i=i+1)begin
                for(l=0;l<4;l=l+1)begin
                    u=$signed(stimulus[16+i][8*l+:8]);
                    v=$signed(stimulus[16+i+n][8*l+:8]);
                    z=scale(u,stimulus[tail+4],stimulus[tail+8])+scale(v,stimulus[tail+5],stimulus[tail+9]);
                    if((z&16383)==8192)rounds=rounds+1;
                    z=scale(z,stimulus[tail+6],14);
                    if(z < -127 || z>127)saturated=saturated+1;
                    word[8*l+:8]=(z < -127) ? 8'h81 : (z>127) ? 8'h7f : z[7:0];
                end
                reference[i]=word;
            end
            @(negedge clk);soft_rst=1; out_len=n; out_ready=0; pair=0; in_valid=0;
            @(negedge clk);soft_rst=0; arm=1;
            @(negedge clk);arm=0; checking=1;
            while(!status_i[9]) begin
                random_bus=random_bus*32'd1103515245+32'd12345;
                out_ready=(cycles%157>=51) && random_bus[28:26]!=0;
                // 从设备未接收时禁止修改已有效的数据。这里在新请求前等待 ready。
                if(sent<tail+12 && input_ready && random_bus[25:23]!=0)begin
                    in_lo=stimulus[sent]; in_hi=stimulus[sent+1]; in_valid=1;
                    pair=sent>=16 && sent<tail-1 && (style==1||(style==2 && random_bus[30]));
                    last=(sent==tail+11);
                end else begin
                    in_valid=0; pair=0; last=0;
                    if(sent<tail+12)bubbles=bubbles+1;
                end
                @(posedge clk);
                if(in_valid&&input_ready)sent=sent+(two?2:1);
                @(negedge clk);
            end
            checking=0;in_valid=0;out_ready=0;pair=0;
            if(sent!=tail+12 || got!=n || count_rx!=sent || count_tx!=got) fail("final counts");
        end
    endtask
    initial begin
        repeat(5) @(negedge clk); rst=1;
        run_case(1,1,0,1);run_case(2,0,2,0);run_case(3,1,1,0);
        run_case(7,1,1,1);run_case(8,1,1,1);run_case(9,0,1,0);run_case(15,1,2,0);
        run_case(16,0,1,1);run_case(24,1,0,0);run_case(256,1,1,1);
        run_case(257,1,2,1);run_case(512,0,2,0);run_case(1024,1,2,0);
        run_case(16384,1,1,1);
        if(fast_count!=5 || slow_count!=9 || fast_words!=17696 || fast_words+fallback_words!=words ||
           rounds==0 || saturated==0 || stalls==0 || bubbles==0) fail("coverage");
        $display("PASS V21_RESIDUAL cases=%0d fast=%0d slow=%0d parallel_words=%0d fallback_words=%0d stalls=%0d bubbles=%0d ties=%0d clips=%0d",
                 packet,fast_count,slow_count,fast_words,fallback_words,stalls,bubbles,rounds,saturated);
        $finish;
    end
endmodule
