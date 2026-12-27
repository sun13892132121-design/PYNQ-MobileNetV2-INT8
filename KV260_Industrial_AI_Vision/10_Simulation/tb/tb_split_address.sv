`timescale 1ns/1ps
// 验证送入地址寄存器的每一个 15 位逻辑索引。关闭 RAM 写入，避免影响存储内容。
// 把 PAD、线性和残差翻转放在相邻拍，防止无意中多加或少加一级寄存器。
module tb_split_address;
    reg clk=0;
    always #5 clk=~clk;
    reg resetn=0;
    reg [14:0] address=0;
    reg stem=0,flip=0;
    integer i,m,active,total=0;
    v20_inputs #(.EARLY_WA(1)) dut(
        .clk(clk),.resetn(resetn),.soft_reset(1'b0),.enable(1'b0),.room(1'b0),
        .stem_layout(stem),.swap_write_bit(flip),.oh(9'b0),
        .we(1'b0),.wa(address),.din(32'b0),.pair(1'b0),.din_hi(32'b0),
        .re(1'b0),.re_b(1'b0),.ra(15'b0),.ra_b(15'b0));
    function automatic [14:0] original(input integer n,input integer mode,input integer lane);
        integer raw;
        begin
            raw=(n ^ (mode==1 ? 4 : 0))|lane;
            original=mode==2 ? raw+raw/257 : raw;
        end
    endfunction
    initial begin
        repeat(4) @(negedge clk);
        resetn=1;
        for(i=0;i<32768;i=i+1)begin
            for(m=0;m<3;m=m+1)begin
                address=i; stem=m==2; flip=m==1;
                @(negedge clk);
                if(dut.lo!==original(i,m,0) || dut.hi!==original(i,m,1))
                    $fatal(1,"split mapping n=%0d mode=%0d lo=%h hi=%h",i,m,dut.lo,dut.hi);
                total=total+2;
            end
        end
        if(total!=196608)$fatal(1,"address coverage");
        $display("PASS V21_SPLIT_ADDRESS checks=%0d indexes=32768 modes=3 lanes=2",total);
        $finish;
    end
endmodule
