// 地址限制必须在读参数或写特征图之前执行。此测试不连接 RAM，
// 错误基址、错误长度均不得发出任何 AR、AW、W。最后一次使用合法下界，
// 让 ARREADY 持续为 0，确认主端在下游停顿时保持首个有效地址。
`timescale 1ns/1ps
module tb_guard;
   `include "ports.svh"
   `V21_DUT dut(.*);
   always #5 aclk=~aclk;
   reg allow=0;
   integer rejected=0;
   always @(posedge aclk) if(aresetn && !allow && (m_axi_arvalid!==0 || m_axi_awvalid!==0 || m_axi_wvalid!==0))
      $fatal(1,"invalid range generated AXI request");
   task automatic wr(input [11:0] a,input [31:0] v);
     begin
       @(negedge aclk);
       if(!s_axi_awready || !s_axi_wready)$fatal(1,"write channel busy");
       s_axi_awaddr=a;s_axi_wdata=v;s_axi_wstrb=15;s_axi_awvalid=1;s_axi_wvalid=1;
       @(negedge aclk);s_axi_awvalid=0;s_axi_wvalid=0;s_axi_bready=1;
       do @(posedge aclk);while(!s_axi_bvalid);
       if(s_axi_bresp!==0)$fatal(1,"bad write response");
       @(negedge aclk);s_axi_bready=0;
     end
   endtask
   task automatic rd(input [11:0] a,input [31:0] v);
     begin
       @(negedge aclk);s_axi_araddr=a;s_axi_arvalid=1;
       do @(posedge aclk);while(!s_axi_arready);
       @(negedge aclk);s_axi_arvalid=0;s_axi_rready=1;
       do @(posedge aclk);while(!s_axi_rvalid);
       if(s_axi_rresp!==0 || s_axi_rdata!==v)$fatal(1,"register %h got %h expected %h",a,s_axi_rdata,v);
       @(negedge aclk);s_axi_rready=0;
     end
   endtask
   task automatic bad(input [31:0] base,sz);
     begin
       wr(8,base);wr(12,sz);wr(0,1);rejected=rejected+1;
       repeat(15) @(negedge aclk);
       rd(4,6);rd('h10,1);rd('h14,0);rd('h2c,rejected);rd('h34,rejected);
       wr(0,2);rd(4,0);
     end
   endtask
   initial begin
     repeat(5) @(negedge aclk);aresetn=1;
     bad('h00000000,'h800000);bad('h000fffc0,'h800000);
     bad('h00100004,'h800000);bad('h7f800040,'h800000);
     bad('h7f700040,'h800000);bad('h7f800000,'h800000); // 拒绝与 PMU 保留区相交的窗口。
     bad('h80000000,'h800000);bad('hffc00000,'h800000);
     bad('h00100000,'h7fffc0);bad('h00100000,'h800040);
     bad('h00100000,0);bad('h00100000,'hffffffff);
     allow=1;wr(8,'h00100000);wr(12,'h800000);wr(0,1);
     wait(m_axi_arvalid===1);
     repeat(80) begin
       @(negedge aclk);
       if(!m_axi_arvalid || m_axi_araddr!==32'h00142000 || m_axi_arlen!==7 ||
          m_axi_arsize!==3 || m_axi_arburst!==1 || m_axi_arprot!==2 || m_axi_arcache!==2)
          $fatal(1,"AR payload while stalled");
     end
     $display("PASS V21_GUARD rejected=%0d min_address=00100000 AR_hold_cycles=80",rejected);
     $finish;
   end
   initial begin #150000; $fatal(1,"guard test timeout"); end
endmodule
