// S16 双读输入 SRAM 的自包含验证。不需要权重或业务数据。
// 先按 64 bit 写满 8 个 4096×32 bit 分区，再切换相邻字、跨区残差、单字三种读法。
// 32 bit 字内容由原始逻辑地址独立生成。将字映射到错误的分区或错误的行都会失败。
`timescale 1ns/1ps
module tb_ports;
    reg clk=0, resetn=0;
    always #5 clk=~clk;
    reg we=0, pair=0, re=0, re_b=0;
    reg [14:0] wa=0, ra=0, ra_b=0;
    reg [31:0] din=0, din_hi=0;
    wire [31:0] dout,dout_b;
    wire [287:0] taps;
    wire valid,issued_done;
    integer adjacent=0, skip=0, single=0, bubble=0, updates=0;
    integer i, a, b;
    reg [31:0] expected [0:32767];
    // 与计算核一致，提前一拍给写地址。读路径由 BRAM 在上升沿采样，同一拍寄存分区选择。
    v20_inputs #(.EARLY_WA(1)) dut(.clk(clk),.resetn(resetn),
        .we(we),.wa(wa),.pair(pair),.din(din),.din_hi(din_hi),
        .re(re),.ra(ra),.dout(dout),.re_b(re_b),.ra_b(ra_b),.dout_b(dout_b),
        .stem_layout(1'b0),.soft_reset(1'b0),.enable(1'b0),.room(1'b0),.oh(9'b0),
        .valid(valid),.issued_done(issued_done),.taps(taps));

    function automatic [31:0] value(input integer addr);
        value=32'h59a5448d ^ (addr*32'hd29f3e4b);
    endfunction

    // 在下降沿发地址，下一个下降沿检查。中间恰有一次上升沿，避免与 DUT 的非阻塞更新竞争。
    task automatic get_words(input integer loc, alt, input bit dual);
        begin
            ra=loc; ra_b=alt; re=1; re_b=dual;
            @(negedge clk);
            if (dout!==expected[loc] || (dual && dout_b!==expected[alt])) begin
                $display("PORT_FAIL a=%0d b=%0d dual=%b lo=%h exp=%h hi=%h exp=%h",
                         loc,alt,dual,dout,expected[loc],dout_b,expected[alt]);
                $fatal(1,"S16 SRAM data");
            end
            re=0; re_b=0;
        end
    endtask

    initial begin
        repeat (8) @(negedge clk);
        resetn=1;
        wa=0;
        @(negedge clk);
        for(i=0;i<32768;i=i+2)begin
            we=1; pair=1;
            din=value(i); din_hi=value(i+1);
            expected[i]=din; expected[i+1]=din_hi;
            wa=i+2;
            @(negedge clk);
        end
        we=0; pair=0;
        // 再用单字覆盖一部分地址。双字高半边不参与写入，相邻字必须不变。
        for(i=1;i<32768;i=i+31)begin
            wa=i;
            @(negedge clk);
            we=1; din=~value(i); din_hi=32'hdeadbeef;
            expected[i]=din;
            @(negedge clk);
            we=0; updates=updates+1;
        end
        // 两个奇数乘数对 2 的幂取模时是置换，遍历每个地址，并交错访问高位不同的行。
        for(i=0;i<32768;i=i+1)begin
            a=(i*2053+73)&32767;
            b=(((i*13+1307)&4095)<<3) | ((a&7)^4);
            get_words(a,b,1'b1);skip=skip+1;
            if((i&1)==0)begin
                get_words(i,i+1,1'b1);adjacent=adjacent+1;
            end
            if((i%17)==0)begin
                get_words(a,0,1'b0);single=single+1;
            end
            if((i%47)==0)begin
                @(negedge clk);bubble=bubble+1;
            end
        end
        if(adjacent!=16384 || skip!=32768 || single!=1928 || bubble!=698 || updates!=1057)
            $fatal(1,"S16 port coverage");
        $display("PASS V21_PORTS adjacent=%0d residual=%0d single=%0d idle=%0d single_updates=%0d",
                 adjacent,skip,single,bubble,updates);
        $finish;
    end
endmodule
