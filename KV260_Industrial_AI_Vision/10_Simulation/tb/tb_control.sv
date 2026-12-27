// 当前文件单测 v18_control 的 AXI4-Lite 从口，用模拟 done 代替一整帧。
// VALID 必须保持到对方 READY；把各通道分开，不能用 AW 与 W 同拍的假设掩盖错误。
// 所有主机信号在下降沿改变，模拟上升沿采样，#1 后检查非阻塞赋值结果。
`timescale 1ns/1ps
module tb_control;
    `include "ports.svh"
    wire start;
    wire [31:0] base_addr, arena_bytes;
    reg busy=0, done=0;
    reg [31:0] error_code=0, packet_count=0, cycles=0, read_words=0;
    reg [31:0] write_words=0, run_cycles=0, stall_cycles=0;
    v18_control dut(.clk(aclk), .resetn(aresetn), .*);
    always #5 aclk=~aclk;
    integer launched=0, n_read=0, n_write=0, wait_b=0, wait_r=0;
    always @(posedge aclk) if(start) launched=launched+1;
    initial begin #100000; $fatal(1,"AXI-Lite timeout"); end

    task automatic send_aw(input [11:0] a);
      begin
        @(negedge aclk); s_axi_awaddr=a; s_axi_awvalid=1;
        do @(posedge aclk); while(!s_axi_awready);
        @(negedge aclk); s_axi_awvalid=0; s_axi_awaddr='x;
      end
    endtask
    task automatic send_w(input [31:0] d,input [3:0] strobe);
      begin
        @(negedge aclk); s_axi_wdata=d; s_axi_wstrb=strobe; s_axi_wvalid=1;
        do @(posedge aclk); while(!s_axi_wready);
        @(negedge aclk); s_axi_wvalid=0; s_axi_wdata='x; s_axi_wstrb='x;
      end
    endtask
    task automatic expect_b(input [1:0] resp);
      begin
        wait(s_axi_bvalid===1'b1);
        repeat(5) begin
          @(negedge aclk);
          if(s_axi_bvalid!==1 || s_axi_bresp!==resp || s_axi_awready || s_axi_wready)
            $fatal(1,"write response changed while stalled");
          wait_b=wait_b+1;
        end
        s_axi_bready=1; @(negedge aclk); s_axi_bready=0; n_write=n_write+1;
      end
    endtask
    task automatic wr(input [11:0] a,input [31:0] d,input [3:0] strobe,input [1:0] resp);
      begin
        // address first、data first 和同时到达三种顺序交替。
        case(n_write%3)
          0: begin send_aw(a); repeat(4) @(negedge aclk); send_w(d,strobe); end
          1: begin send_w(d,strobe); repeat(4) @(negedge aclk); send_aw(a); end
          2: fork send_w(d,strobe); send_aw(a); join
        endcase
        expect_b(resp);
      end
    endtask
    task automatic rd(input [11:0] a,input [31:0] d,input [1:0] resp);
      begin
        @(negedge aclk); s_axi_araddr=a; s_axi_arvalid=1;
        do @(posedge aclk); while(!s_axi_arready);
        @(negedge aclk); s_axi_arvalid=0; s_axi_araddr='x;
        repeat(7) begin
          if(s_axi_rvalid!==1 || s_axi_rresp!==resp || s_axi_rdata!==d || s_axi_arready)
            $fatal(1,"read offset=%h got=%h resp=%b expected=%h resp=%b",a,s_axi_rdata,s_axi_rresp,d,resp);
          wait_r=wait_r+1; @(negedge aclk);
        end
        s_axi_rready=1; @(negedge aclk); s_axi_rready=0; n_read=n_read+1;
      end
    endtask
    task automatic complete(input [31:0] err);
      begin
        @(negedge aclk); done=1; busy=0; error_code=err;
        packet_count=387; cycles=12345; read_words=111; write_words=222; run_cycles=333; stall_cycles=444;
        @(negedge aclk); done=0; error_code=0; packet_count=0; cycles=0;
        read_words=0; write_words=0; run_cycles=0; stall_cycles=0;
      end
    endtask

    initial begin
      repeat(5) @(negedge aclk); aresetn=1;
      rd('h30,32'h00211113,0); rd(4,0,0);
      wr(8,32'h12345678,'hf,0); wr(8,32'hccddeeff,4'b0101,0);
      rd(8,32'h12dd56ff,0); wr(8,32'hffffff00,0,0); rd(8,32'h12dd56ff,0);
      wr(12,'h800000,'hf,0); rd(12,'h800000,0);
      wr(0,1,4'b1110,0); rd(4,0,0); // 低字节未选中，不能触发 START。
      wr('h30,0,'hf,2); rd('h3fc,0,2); rd(4,8,0); wr(0,2,1,0); rd(4,0,0);
      wr(0,32'hffff0001,4'hf,0); rd(4,8,0); // 非法命令设置 REJECTED。
      wr(0,1,1,0); rd(4,1,0); busy=1;
      wr(8,'h77777777,'hf,0); rd(8,32'h12dd56ff,0); rd(4,9,0);
      // AW 在忙时接受；后半笔数据在 done 后到达，不能成为新的 START。
      send_aw(0); complete(32'h18020000); send_w(1,1); expect_b(0);
      rd(4,14,0); rd('h10,32'h18020000,0); rd('h14,387,0); rd('h18,12345,0);
      rd('h1c,111,0); rd('h20,222,0); rd('h24,333,0); rd('h28,444,0);
      rd('h2c,1,0); rd('h34,1,0); wr(0,2,1,0); rd(4,0,0);
      // 反向检查。先收 W，期间锁存的 RDATA 要跨越 done 仍保持旧状态。
      wr(0,1,1,0); busy=1; send_w(1,1);
      fork
        rd(4,1,0);
        begin repeat(3) @(negedge aclk); complete(0); end
      join
      send_aw(0); expect_b(0); rd(4,10,0); wr(0,2,1,0); rd(4,0,0);
      rd('h2c,2,0); rd('h34,2,0);
      if(launched!=2 || base_addr!==32'h12dd56ff || arena_bytes!=='h800000)
        $fatal(1,"unexpected deferred command");
      $display("PASS V21_CONTROL launches=%0d reads=%0d writes=%0d R_stall=%0d B_stall=%0d",launched,n_read,n_write,wait_r,wait_b);
      $finish;
    end
endmodule
