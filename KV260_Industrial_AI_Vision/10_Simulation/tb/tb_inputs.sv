// 测试 V20 引入并在 V21 保留的首层窗口读法。独立参考直接从二维坐标生成，
// 不复用 DUT 的填充地址公式或循环旋转选择器。覆盖首行、最后一行、跨行写以及间歇停发。
`timescale 1ns/1ps
module tb_inputs;
    reg clk=0,we=0,pair=0,re=0,stem_layout=0,resetn=0,soft_reset=0,enable=0,room=0;
    reg [14:0] wa=0,ra=0;
    reg [31:0] din=0,din_hi=0;
    reg [8:0] oh=63;
    wire [31:0] dout;
    wire [287:0] taps;
    wire valid,issued_done;
    integer i,window,timeout,rr,cc,a,j,held,bubbles;
    reg [31:0] rnd=32'h21713741;
    v20_inputs #(.EARLY_WA(1)) dut(.*);
    always #5 clk=~clk;
    function [31:0] encode(input integer addr);
      begin encode=32'h9855a219 ^ (addr*32'h5a5b0001); end
    endfunction

    // EARLY_WA=1，在写数据的前一拍送入逻辑起点。每拍写 1 或 2 个 32 位字，
    // 最后一个孤立字关闭 pair，防止误写相邻位置。
    task automatic fill(input integer words,input bit padded);
      integer pos;
      begin
        @(negedge clk);stem_layout=padded;wa=0;
        for(pos=0;pos<words;pos=pos+2) begin
           @(negedge clk);we=1;pair=pos+1<words;
           din=encode(pos);din_hi=encode(pos+1);wa=pos+2;
        end
        @(negedge clk);we=0;pair=0;
      end
    endtask
    task automatic check_windows(input integer height);
      begin
        @(negedge clk);oh=height;enable=1;room=1;
        window=0; timeout=0; bubbles=0;
        while(window<128*height && timeout<30000)begin
           @(negedge clk);
           timeout=timeout+1;
           rnd=rnd^(rnd<<13);rnd=rnd^(rnd>>17);rnd=rnd^(rnd<<5);
           room=|rnd[1:0];
           if(!room) bubbles=bubbles+1;
           if(valid)begin
               for(j=0;j<9;j=j+1) begin
                   rr=2*(window/128)+j/3;
                   cc=2*(window%128)+j%3;
                   a=257*rr+cc;
                   if(taps[32*j+:32]!==encode(a))
                     $fatal(1,"window %0d tap=%0d at %0d,%0d mismatch",window,j,rr,cc);
               end
               window=window+1;
           end
        end
        if(!issued_done || window!=128*height || !bubbles)
           $fatal(1,"missing windows: %0d",window);
        repeat(6)begin @(negedge clk);if(valid)$fatal(1,"extra tap");end
        enable=0;room=0; @(negedge clk);
        if(issued_done||valid)$fatal(1,"restart not clean");
      end
    endtask
    initial begin
      repeat(4) @(negedge clk); resetn=1;
      // 普通布局为线性寻址，检查全部 8 个分区、每分区 4096 个字。
      fill(32768,0);
      for(i=0;i<32768;i=i+1) begin
        @(negedge clk);re=1;ra=i;
        @(posedge clk);#1;
        if(dout!==encode(i)) $fatal(1,"flat address %0d",i);
      end
      @(negedge clk);re=0;
      fill(127*257,1);
      check_windows(63); held=bubbles;
      // 最后一个块只有两个输出行。验证相同缓存重新启动时不继承上一块窗口。
      check_windows(2);
      $display("PASS V21_INPUTS linear_words=32768 windows=8320 comparisons=74880 throttle_cycles=%0d",held+bubbles);
      $finish;
    end
    initial begin #2000000; $fatal(1,"bank test timeout"); end
endmodule
