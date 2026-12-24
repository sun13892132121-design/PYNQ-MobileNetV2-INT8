`timescale 1ns/1ps
// Each run injects one response fault while exercising busy-time exclusion.
// Inspect the externally visible register file after all transactions drain.
module tb_fault;
    tb_system tb();
    integer inject_b, n_ar, n_aw;
    reg [31:0] fault;
    initial begin
        if(!$test$plusargs("FAULT")) $fatal(1,"Missing +FAULT");
        inject_b=$test$plusargs("BRESP");
        wait(tb.allowed==1);
        wait(tb.dut.busy==1);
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
        repeat(3) @(posedge tb.aclk);
        if(tb.ar!=tb.r || tb.aw!=tb.w || tb.w!=tb.b)
            tb.fail("injected SLVERR not drained");
        n_ar=tb.ar; n_aw=tb.aw;
        tb.rd(4,14); tb.rd('h10,'x); fault=tb.value;
        if(fault[31:24]!==tb.N_FAULT_TAG[7:0] ||
            (inject_b ? fault[18:17]!==2'b10 : fault[18:17]!==2'b01))
            tb.fail("incorrect SLVERR source");
        tb.rd('h14,0); tb.rd('h2c,2); tb.rd('h34,2);
        tb.rd(8,tb.BASE);
        tb.wr(0,2); tb.rd(4,0); tb.rd('h10,0);
        // A post-fault bad base must still reject without any new transaction.
        tb.wr(8,tb.BASE+4); tb.wr(0,1);
        repeat(10) @(posedge tb.aclk);
        tb.rd(4,6); tb.rd('h10,1); tb.rd('h2c,3); tb.rd('h34,3);
        if(tb.ar!=n_ar || tb.aw!=n_aw) tb.fail("unexpected retry or queued START");
        $display("PASS V20_FAULT bresp=%0d fault=%h rejected_duplicate=1 packets=0 cleared=1 retry_rejected=1 AR=%0d AW=%0d clocks=%0d",inject_b,fault,tb.ar,tb.aw,tb.count);
        $finish;
    end
    initial begin
        repeat(350000) @(posedge tb.aclk);
        tb.fail("fault timeout");
    end
endmodule
