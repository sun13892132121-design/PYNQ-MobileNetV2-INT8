`timescale 1ns/1ps
// W16 独立 URAM 检查，所有数据由逻辑字地址和写入代次产生。
module tb_wide;
    reg clk=0,resetn=0;
    always #5 clk=~clk;
    wire initialized;
    reg r_start=0,w_start=0,r_ready=0,w_valid=0,w_pair=0,r_wide=0;
    reg [18:0] r_index=0,w_index=0;
    reg [15:0] r_words=0,w_words=0;
    reg [31:0] w_data=0,w_hi=0;
    wire [31:0] r_data,r_hi;
    wire [63:0] r_upper;
    wire r_pair,r_four,r_valid,r_done,w_ready,w_done;
    v18_scratch dut(.*);
    integer cycles=0,stopped=0,wide_beats=0,legacy_beats=0,commands=0,peak=0,depth;
    reg [31:0] state=32'h2dce1273;
    reg [31:0] expected[0:344063];
    always @(posedge clk) begin
        cycles<=cycles+1;
        if(cycles>750000)$fatal(1,"timeout");
        if(resetn && dut.reserved>peak) peak<=dut.reserved;
        state<=state^(state<<13)^(state>>17)^(state<<5);
    end

    function [31:0] value(input integer address,input integer version);
        value=32'he37a11c5*address ^ (32'h13579bdf*version);
    endfunction

    task automatic fill(input integer start,input integer count,input integer version,input bit dual);
        integer i,step;
        begin
            step=dual ? 2:1;
            @(negedge clk);
            w_index=start;w_words=count;w_start=1;w_pair=dual;
            @(negedge clk);w_start=0;
            for(i=0;i<count;i=i+step)begin
                w_valid=0;
                while(cycles%83<12)begin
                    if(w_done!==0)$fatal(1,"early done");
                    @(negedge clk);
                end
                expected[start+i]=value(start+i,version);w_data=expected[start+i];
                if(dual)begin
                    expected[start+i+1]=value(start+i+1,version);w_hi=expected[start+i+1];
                end
                w_valid=1;
                if(!w_ready)$fatal(1,"write not ready");
                @(negedge clk);
                if(w_done!==(i+step==count))$fatal(1,"write done");
            end
            w_valid=0;w_pair=0;
        end
    endtask

    task automatic fetch(input integer start,input integer count,input bit enable);
        integer i;
        reg [129:0] prior;
        bit frozen,quad,pair;
        begin
            @(negedge clk);
            r_start=1;r_index=start;r_words=count;r_wide=enable;
            @(negedge clk);
            r_start=0;r_wide=!enable; // 接收命令后，改变使能不应改变正在输出的一行。
            i=0;frozen=0;
            quad=enable && ((start&3)==0) && ((count&3)==0);
            while(i<count)begin
                if(frozen && (!r_valid || prior!=={r_upper,r_hi,r_data,r_four,r_pair}))$fatal(1,"unstable stalled data");
                r_ready=state[2] && (cycles%53>=17);
                frozen=r_valid && !r_ready;
                if(frozen)begin
                    prior={r_upper,r_hi,r_data,r_four,r_pair};
                    stopped=stopped+1;
                end
                if(r_valid && r_ready)begin
                    pair=(((start+i)&1)==0 && (count-i)>1);
                    if(r_four!==quad || r_pair!==pair)$fatal(1,"bad width %0d",start+i);
                    if(r_data!==expected[start+i])$fatal(1,"bad lane 0 at %0d",start+i);
                    if(pair && r_hi!==expected[start+i+1])$fatal(1,"bad lane 1 at %0d",start+i);
                    if(quad)begin
                        if(r_upper!=={expected[start+i+3],expected[start+i+2]})$fatal(1,"bad upper lanes");
                        wide_beats=wide_beats+1;
                    end else legacy_beats=legacy_beats+1;
                    i=i+(quad?4:pair?2:1);
                end
                @(negedge clk);
                if(r_done!==(i==count))$fatal(1,"bad read done");
            end
            commands=commands+1;r_ready=0;
        end
    endtask

    integer j;
    initial begin
        depth=dut.BITS/32;
        if(depth!=344064)$fatal(1,"wrong depth");
        repeat(4) @(negedge clk);
        resetn=1;
        wait(initialized===1);
        for(j=0;j<16;j=j+1)begin expected[j]=0;expected[135184+j]=0;end
        fetch(0,16,1);
        fetch(135184,16,1);
        fill(0,65532,1,1);
        fork
            fetch(0,65532,1);
            fill(depth-32768,32768,2,1);
        join
        // 修改低两位不同的四条单字，再覆盖上下两个半组，不允许破坏邻字。
        for(j=0;j<4;j=j+1)fill(16376+5*j,1,j+3,0);
        fill(32766,4,9,1);
        fetch(16368,64,1);
        fetch(32756,24,1);
        fetch(depth-32768,32768,1);
        fetch(depth-4,4,1);
        // 命令未对齐时须退回双字或单字，长度不足 4 时不得越界。
        fetch(1,1023,1);
        fetch(2,1024,1);
        fetch(12,31,1);
        fetch(16,1024,0);
        fetch(depth-1,1,1);
        if(wide_beats!=24606 || !legacy_beats || !stopped || peak!=8 || commands!=12)
            $fatal(1,"coverage quad=%0d legacy=%0d stalled=%0d peak=%0d commands=%0d",wide_beats,legacy_beats,stopped,peak,commands);
        $display("PASS V21_WIDE quad_beats=%0d legacy_beats=%0d stalled=%0d peak=%0d commands=%0d",wide_beats,legacy_beats,stopped,peak,commands);
        $finish;
    end
endmodule
