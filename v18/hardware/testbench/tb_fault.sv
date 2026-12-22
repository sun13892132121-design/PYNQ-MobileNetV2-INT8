`timescale 1ns/1ps
// Companion negative test. tb_system drives the same startup and independently
// checks all streams until the injected error terminates the first packet.
module tb_fault;
    tb_system tb();
    integer inject_b;
    initial begin
        inject_b=$test$plusargs("BRESP");
        wait(tb.allowed==1);
        wait(tb.dut.busy==1);
        // While running, both the arena reassignment and a duplicate START
        // must be rejected. No second frame may be queued.
        tb.wr(8,tb.BASE+64);
        tb.wr(0,1);
        tb.rd(8,tb.BASE);
        tb.rd(4,9);
        tb.rd('h34,2);
        if(inject_b) begin
            @(negedge tb.aclk);
            tb.m_axi_bresp=2'b10;
            do @(posedge tb.aclk); while(!(tb.m_axi_bvalid && tb.m_axi_bready));
            @(negedge tb.aclk);
            tb.m_axi_bresp=0;
        end else begin
            wait(tb.ar>=2 && !tb.m_axi_rvalid);
            @(negedge tb.aclk);
            tb.m_axi_rresp=2'b10;
            do @(posedge tb.aclk); while(!(tb.m_axi_rvalid && tb.m_axi_rready));
            @(negedge tb.aclk);
            tb.m_axi_rresp=0;
        end
        wait(tb.dut.done==1);
        // Sample the actual control register bank before the full-frame
        // success path in tb_system attempts its first AXI-Lite read.
        repeat(2) @(posedge tb.aclk);
        if(tb.dut.u_ctrl.completed!==1 || tb.dut.u_ctrl.rejected!==1 ||
           tb.dut.u_ctrl.active!==0 || tb.dut.u_ctrl.n_started!==2 ||
           tb.dut.u_ctrl.n_done!==2 || tb.dut.u_ctrl.n_packets!==0 ||
           tb.ar!=tb.r || tb.aw!=tb.w || tb.w!=tb.b ||
           tb.dut.u_ctrl.fault[31:24]!==8'h18 ||
           (inject_b ? tb.dut.u_ctrl.fault[18] : tb.dut.u_ctrl.fault[17])!==1)
            tb.fail("injected SLVERR not retired correctly");
        $display("PASS V18_FAULT bresp=%0d fault=%h rejected_duplicate=1 packets=0 AR=%0d AW=%0d clocks=%0d",inject_b,tb.dut.u_ctrl.fault,tb.ar,tb.aw,tb.count);
        $finish;
    end
    initial begin
        repeat(350000) @(posedge tb.aclk);
        tb.fail("fault timeout");
    end
endmodule
