`timescale 1ns/1ps
// 检查 URAM 单元。地址、长度均用 32 位字计，测试 8 B 边界及物理深度上边界。
// 随机停顿不依赖测试图像，固定 xorshift 种子可重现 FIFO 满、空、换行和奇数尾拍。
module tb_uram;
    reg clk=0,resetn=0;
    always #5 clk=~clk;
    wire initialized;
    reg r_start=0, w_start=0, r_ready=0, w_valid=0;
    reg [18:0] r_index, w_index;
    reg [15:0] r_words, w_words;
    reg [31:0] w_data;
    wire [31:0] r_data, r_hi;
    wire r_pair, r_valid, r_done, w_ready, w_done;
    v18_scratch dut(.*);
    integer read_total=0,write_total=0,stalls=0,cycles=0,ninit=0,nmax=0;
    reg [31:0] rnd=32'h00121832;
    always @(posedge clk) begin
        cycles<=cycles+1;
        if(cycles>900000) $fatal(1,"timeout");
        if(resetn && !initialized) ninit<=ninit+1;
        if(resetn && dut.reserved>nmax) nmax<=dut.reserved;
        rnd<=rnd^(rnd<<13)^(rnd>>17)^(rnd<<5);
    end
    function [31:0] word(input integer addr);
        word=(addr*32'h75aac155)^32'h0000c3bd;
    endfunction

    task automatic fill(input integer a,input integer n);
        integer i;
        begin
            @(negedge clk);
            w_index=a; w_words=n; w_start=1;
            @(negedge clk); w_start=0;
            for(i=0;i<n;i=i+1) begin
                w_data=word(a+i);
                w_valid=1;
                if(!w_ready) $fatal(1,"write not accepted");
                @(negedge clk);
                if(w_done!==(i+1==n)) $fatal(1,"bad write done");
            end
            w_valid=0;
            write_total=write_total+n;
        end
    endtask

    task automatic consume(input integer a,input integer n,input integer zero_expected);
        integer i,again;
        reg [64:0] held;
        reg two;
        begin
            @(negedge clk);
            r_start=1; r_index=a; r_words=n;
            @(negedge clk); r_start=0;
            i=0; again=0;
            while(i<n) begin
                if(again && (!r_valid || {r_data,r_hi,r_pair}!==held)) $fatal(1,"lost stalled word");
                r_ready=rnd[1] && cycles%37>8;
                again=r_valid && !r_ready;
                if(again) begin
                    held={r_data,r_hi,r_pair};
                    stalls=stalls+1;
                end
                if(r_valid && r_ready) begin
                    two=!( (a+i)&1 ) && n-i>1;
                    if(r_pair!==two) $fatal(1,"pair mismatch");
                    if(r_data!==(zero_expected ? 32'd0 : word(a+i))) $fatal(1,"lo mismatch at %0d",a+i);
                    if(two && r_hi!==(zero_expected ? 32'd0 : word(a+i+1))) $fatal(1,"hi mismatch at %0d",a+i+1);
                    i=i+(two?2:1);
                end
                @(negedge clk);
                if(r_done!==(i==n)) $fatal(1,"bad read done");
            end
            r_ready=0;
            read_total=read_total+n;
        end
    endtask
    integer depth;
    initial begin
        depth=dut.BITS/32;
        repeat(4) @(negedge clk);
        resetn=1;
        wait(initialized===1);
        @(negedge clk);
        if(ninit!==(dut.CLEAR_STEM?67600:0)) $fatal(1,"wrong init count");
        if(dut.CLEAR_STEM) begin
            // 零化边界的首字和末字都必须为零。
            consume(0,257,1);
            consume(135200-259,259,1);
        end
        fill(9,4115);
        consume(9,4115,0);
        consume(10,1,0);
        consume(11,2,0);
        // 读写地址独立，读口在缓存深度末端，写口在较低位置。
        fill(depth-8827,8827);
        fork
            fill(32763,16009);
            consume(depth-8827,8827,0);
        join
        consume(32763,16009,0);
        if(stalls==0 || nmax!=8) $fatal(1,"no backpressure");
        $display("PASS V21_URAM bytes=%0d clear=%0d reads=%0d writes=%0d stalled=%0d max_reserved=%0d",
            depth*4,ninit,read_total,write_total,stalls,nmax);
        $finish;
    end
endmodule
