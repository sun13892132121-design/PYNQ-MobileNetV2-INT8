`timescale 1ns/1ps
module tb_fused;
    `include "cases.svh"
    reg clk=0,resetn=0,soft_reset=0,arm=0,s_last=0,s_valid=0,m_ready=0;
    reg [15:0] frame_out_words;
    reg [31:0] s_data, tx[0:NTX-1], rx[0:NRX-1], rnd=32'h1932b5d1;
    wire [31:0] m_data,status,error_code,rx_words,tx_words,stall_cycles;
    wire [3:0] m_keep;
    wire m_valid,m_last,s_ready;
    integer packet=0,loops=0,bt=0,br=0,it=0,ir=0,global_overlap=0;
    integer max_pw=0,max_dw=0;
    always #4 clk=~clk;
    cnn_axis_wrapper dut(.clk(clk),.resetn(resetn),.soft_reset(soft_reset),.arm(arm),
      .frame_out_words(frame_out_words),.s_data(s_data),.s_keep(4'hf),.s_last(s_last),
      .s_valid(s_valid),.s_ready(s_ready),.m_data(m_data),.m_keep(m_keep),.m_last(m_last),
      .m_valid(m_valid),.m_ready(m_ready),.status(status),.error_code(error_code),
      .rx_words(rx_words),.tx_words(tx_words),.stall_cycles(stall_cycles));

    task automatic fail(input string reason);
      begin
        $display("FAIL %s packet=%0d clocks=%0d tx=%0d rx=%0d got=%h expected=%h err=%h group=%0d x=%0d y=%0d pw=%0d dw=%0d",reason,packet,loops,it,ir,m_data,rx[br+ir],error_code,dut.dfg,dut.dx,dut.dy,dut.used,dut.d_used);
        $fatal(1);
      end
    endtask

    task automatic replay(input integer k,nt,nr,stride,groups,expect_pw,expect_steps);
      integer start_hold,end_hold,blocked,pw_in,pw_out,dw_in,dw_out,steps,overlap,peak_pw,peak_dw;
      reg prev_step,hold_in,hold_out;
      reg [36:0] last_word;
      begin
        packet=k; loops=0; it=0; ir=0; start_hold=0; end_hold=0; blocked=0;
        pw_in=0; pw_out=0; dw_in=0; dw_out=0; steps=0; overlap=0;
        peak_pw=0; peak_dw=0; prev_step=0; hold_in=0; hold_out=0;
        soft_reset=1; frame_out_words=nr; s_valid=0; m_ready=0;
        @(negedge clk); soft_reset=0; arm=1;
        @(negedge clk); arm=0;
        while(ir<nr) begin
            loops=loops+1;
            if(loops>500000) fail("timeout");
            rnd=rnd^(rnd<<13); rnd=rnd^(rnd>>17); rnd=rnd^(rnd<<5);
            if(!hold_in) begin
                s_valid=it<nt && |rnd[2:0];
                s_last=it==nt-1;
                if(s_valid) s_data=tx[bt+it];
            end
            // Block the first 1024 valid cycles and the final 129 valid
            // cycles (including TLAST), in addition to random ready gaps.
            if(ir==0 && start_hold<1024) m_ready=0;
            else if(ir==nr-1 && end_hold<129) m_ready=0;
            else m_ready=|rnd[4:3];
            @(posedge clk);
            if(status[10]!==0) fail("engine error");
            if(hold_out && {m_valid,m_last,m_keep,m_data}!=={1'b1,last_word}) fail("unstable output");
            hold_in=s_valid&&!s_ready;
            if(s_valid&&s_ready) it=it+1;
            hold_out=m_valid&&!m_ready;
            if(hold_out) begin
                last_word={m_last,m_keep,m_data}; blocked=blocked+1;
                if(ir==0) start_hold=start_hold+1;
                if(ir==nr-1) end_hold=end_hold+1;
            end
            if(dut.stream_dw) begin
                if(dut.used!==pw_in-pw_out || dut.d_used!==dw_in-dw_out ||
                    dut.used>64 || dut.d_used>64) fail("queue credits");
                if(dut.d_sample!==prev_step) fail("sample enable delay");
                prev_step=dut.d_step;
                if(dut.used>peak_pw) peak_pw=dut.used;
                if(dut.d_used>peak_dw) peak_dw=dut.d_used;
                if(dut.push) pw_in=pw_in+1;
                if(dut.pop) pw_out=pw_out+1;
                if(dut.d_push) dw_in=dw_in+1;
                if(dut.d_pop) dw_out=dw_out+1;
                if(dut.d_step) steps=steps+1;
                if(dut.pop && dut.d_pop) overlap=overlap+1;
            end
            if(m_valid && (ir>=nr || m_data!==rx[br+ir] || m_keep!==4'hf || m_last!==(ir==nr-1)))
                fail("data/keep/last mismatch");
            if(m_valid&&m_ready) ir=ir+1;
            @(negedge clk);
        end
        if(status[9]!==1 || status[10]!==0 || tx_words!==nr || rx_words!==nt || it!=nt ||
            stall_cycles!==blocked || pw_in!=expect_pw || pw_in!=pw_out || dw_in!=nr ||
            dw_out!=nr || steps!=expect_steps || start_hold<1024 || end_hold<129)
            fail("final counters");
        $display("OP12 packet=%0d stride=%0d groups=%0d tx=%0d rx=%0d steps=%0d pop_both=%0d blocked=%0d first=%0d last=%0d peak_pw=%0d peak_dw=%0d cycles=%0d",k,stride,groups,it,ir,steps,overlap,blocked,start_hold,end_hold,peak_pw,peak_dw,loops);
        bt=bt+nt; br=br+nr; global_overlap=global_overlap+overlap;
        if(peak_pw>max_pw) max_pw=peak_pw;
        if(peak_dw>max_dw) max_dw=peak_dw;
      end
    endtask
    initial begin
        $readmemh("pw_input.hex",tx); $readmemh("dw_reference.hex",rx);
        repeat(5) @(negedge clk); resetn=1;
        `include "tests.svh"
        if(global_overlap==0 || max_pw<28 || max_dw<36 || bt!=NTX || br!=NRX)
            fail("missing overlap, pressure, or words");
        $display("PASS V19_FUSED tx=%0d rx=%0d max_pw=%0d max_dw=%0d pop_both=%0d",bt,br,max_pw,max_dw,global_overlap);
        $finish;
    end
endmodule
