// 验证共用同一个 INT8 权重的双乘积。参考采用两个独立的 32 位有符号乘法，
// 不复制 DUT 的位打包或负数借位修正逻辑。遍历低字节与权重的全部组合，
// 高字节同时取 [-128,-1,0,1,127] 与高低组合；最后累加 320 项边界值。
`timescale 1ns/1ps
module tb_mac2;
   reg clk=0, first=0, valid=0;
   reg signed [7:0] lo=0,hi=0,wt=0;
   wire signed [31:0] sum0,sum1;
   v17_mac2 dut(.*);
   integer p[0:3], q[0:3];
   integer cyc=0,acc0=0,acc1=0,checked=0,held=0;
   integer i,j,k,h;
   // 该模块已经在并行通路之外延迟了控制信号。输入样本在第 4 个后继上升沿累加，
   // 因而 first / valid 必须对准 p[3]。有效间隙应冻结两个累加器。
   task automatic tick(input integer a,b,w,input bit keep,begin_sum);
      integer t;
      begin
         lo=a;hi=b;wt=w;valid=keep;first=begin_sum;
         #5 clk=1;
         if(keep) begin
            acc0=(begin_sum?0:acc0)+p[3];
            acc1=(begin_sum?0:acc1)+q[3];
            checked=checked+1;
         end else if(checked!=0) held=held+1;
         #1;
         if(checked && (sum0!==acc0 || sum1!==acc1))
            $fatal(1,"packed MAC mismatch cycle=%0d got=%0d/%0d expected=%0d/%0d",cyc,sum0,sum1,acc0,acc1);
         for(t=3;t>0;t=t-1)begin p[t]=p[t-1]; q[t]=q[t-1]; end
         p[0]=a*w; q[0]=b*w;
         #4 clk=0;
         cyc=cyc+1;
      end
   endtask
   initial begin
     for(k=0;k<6;k=k+1)begin
       for(i=-128;i<=127;i=i+1)begin
         for(j=-128;j<=127;j=j+1)begin
           case(k)
             0:h=-128;1:h=-1;2:h=0;3:h=1;4:h=127;
             5:h=((i*131+j*23)&255)-128;
           endcase
           tick(i,h,j,cyc>=4,1);
         end
       end
     end
     // 排出流水中的 4 组乘积，装载下一阶段的首批 -128 边界值。
     repeat(4) tick(-128,127,-128,1,1);
     for(i=0;i<320;i=i+1)begin
       if(i%13==0)tick(-128,127,-128,0,1);
       tick(-128,127,-128,1,i==0);
     end
     if(sum0!==5242880 || sum1!==-5201920 || checked!=393536)
       $fatal(1,"320-term accumulation bound or count mismatch");
     $display("PASS V21_MAC2 pairs=%0d held=%0d lane0=%0d lane1=%0d",checked,held,sum0,sum1);
     $finish;
   end
endmodule
