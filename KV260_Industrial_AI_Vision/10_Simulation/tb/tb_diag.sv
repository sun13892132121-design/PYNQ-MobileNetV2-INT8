// 单独诊断位流的仿真。复用 tb_system 的 AXI 存储器和 TX/RX 逐字记分板，
// 但一条命令只运行一个固定集合。这里是物理地址模拟，绝不使用底板的真实 DDR。
`timescale 1ns/1ps
module tb_diag;
    `include "diag_bus.svh"
    localparam SRC='h600040,DST='h701fc0,N=4097;
    reg [31:0] diag_ref[0:331807];
    integer started=0;
    function automatic [31:0] pat(input integer k);
        begin pat=32'h87654321^(32'h13579bdf*k);end
    endfunction
    function automatic [31:0] at_word(input integer offset);
        begin at_word=mem[offset/8][(offset%8)*8+:32];end
    endfunction

    // 故障在 R/B 第一个有效拍注入并持续到握手。后续仍需排空所有 AXI 事务。
    task automatic fault_once(input bit reading);
      begin
        if(reading)begin
          @(negedge aclk);m_axi_rresp=2;
          do @(posedge aclk);while(!(m_axi_rvalid && m_axi_rready));
          @(negedge aclk);m_axi_rresp=0;
        end else begin
          @(negedge aclk);m_axi_bresp=2;
          do @(posedge aclk);while(!(m_axi_bvalid && m_axi_bready));
          @(negedge aclk);m_axi_bresp=0;
        end
      end
    endtask
    task automatic exec_cmd(input integer code,pkts,reads,writes,input [31:0] err);
      integer before_rd,before_wr;
      begin
        before_rd=dr;before_wr=dw;
        wr(0,code);started=started+1;
        wait(dut.done===1'b1);
        repeat(3) @(posedge aclk);
        if(ar!=r || aw!=w || w!=b)fail("response outstanding");
        rd(4,err==0?2:6);rd('h10,err);rd('h14,pkts);rd('h38,code);
        rd('h2c,started);rd('h34,started);
        if(!err)begin
           rd('h1c,reads);rd('h20,writes);
           if(dr-before_rd!=reads || dw-before_wr!=writes) fail("diagnostic counters");
        end
        wr(0,2);rd(4,0);
      end
    endtask
    task automatic compare_region(input integer addr,words,reference_start);
       integer idx;
       begin
         for(idx=0;idx<words;idx=idx+1)
           if(at_word(addr+idx*4)!==diag_ref[reference_start+idx]) begin
             $display("Reference mismatch at +%h",addr+4*idx);
             fail("layer mismatch");
           end
       end
    endtask
    initial begin
        for(i=0;i<1048576;i=i+1)mem[i]=0;
        $readmemh("boot.hex",mem,0,N_BOOT-1);
        $readmemh("tx.hex",tx);$readmemh("rx.hex",rx);
        $readmemh("tx_end.hex",te);$readmemh("rx_end.hex",re);
        $readmemh("layers.hex",diag_ref);
        repeat(5) @(posedge aclk); @(negedge aclk);aresetn=1;
        rd('h30,32'h0021e113);rd('h38,0);
        wr(8,BASE+64);wr(12,'h800000);exec_cmd(4,0,0,0,1);
        if(ar || aw || dr || dw) fail("invalid copy changed memory");
        wr(8,BASE);allowed=1;
        // 测试拷贝前后各一个完整 64 位拍和末拍的高邻字不被覆盖。
        for(i=0;i<N;i=i+1)mem[SRC/8+i/2][(i%2)*32+:32]=pat(i);
        for(i=-2;i<=N+2;i=i+1)mem[(DST+4*i)/8][((DST+4*i)%8)*8+:32]=32'h9e1f2244;
        fork
          fault_once(1);
          exec_cmd(4,0,0,0,32'h21020000);
        join
        fork
          fault_once(0);
          exec_cmd(4,0,0,0,32'h21040000);
        join
        for(i=0;i<N;i=i+1)mem[DST/8+i/2][(i%2)*32+:32]=32'hcccccccc;
        exec_cmd(4,0,N,N,0);
        for(i=-2;i<=N+2;i=i+1)begin
          if(i<0 || i>=N)begin
            if(at_word(DST+i*4)!==32'h9e1f2244)fail("copy guard damaged");
          end else if(at_word(SRC+i*4)!==pat(i) || at_word(DST+i*4)!==pat(i)) fail("copy mismatch");
        end
        if(itx || irx || ntx || nrx)fail("copy invoked compute");
        $display("PROGRESS COPY words=4097 guard=5 nonzero_faults=2 commands=%0d",started);
        exec_cmd(5,24,67883,131072,0);
        if(itx!=24 || irx!=24) fail("stem packet boundary");
        compare_region('h300000,'h84080/4,0);
        $display("PROGRESS STEM words=135200");
        exec_cmd(6,8,135496,131072,0);
        if(itx!=32 || irx!=32) fail("DW packet boundary");
        compare_region('h384080,'h80000/4,135200);
        $display("PROGRESS DW words=131072");
        exec_cmd(7,4,131840,65536,0);
        if(itx!=36 || irx!=36)fail("PW packet boundary");
        compare_region('h404080,'h40000/4,266272);
        if(!ar_wait || !aw_wait || !w_wait)fail("missing backpressure");
        $display("PASS V21_DIAG bytes=1327232 copy_words=4097 layer_packets=36 tx=%0d rx=%0d AR=%0d AW=%0d ar_stall=%0d aw_stall=%0d w_stall=%0d",ntx,nrx,ar,aw,ar_wait,aw_wait,w_wait);
        $finish;
    end
endmodule
