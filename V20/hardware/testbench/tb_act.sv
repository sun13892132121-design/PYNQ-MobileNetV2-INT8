`timescale 1ns/1ps
// Verify terminal-word precomputation and alternating 32/64-bit handshakes.
// ECHO exercises all 32K logical addresses. Wide cases stop at BIAS and
// check bank progression; the separate loader replay verifies the rest.
module tb_act;
    reg clk=0,resetn=0,soft_reset=0,arm=0;
    reg [31:0] s_data=0,s_hi=0,h[0:15];
    reg [15:0] frame_out_words=0;
    reg s_valid=0,s_pair=0,s_last=0,m_ready=0;
    wire [31:0] m_data,status,error_code,rx_words,tx_words;
    wire [3:0] m_keep;
    wire m_valid,m_last,s_ready,take_two;
    always #4 clk=~clk;
    cnn_axis_wrapper dut(.clk(clk),.resetn(resetn),.soft_reset(soft_reset),.arm(arm),
        .frame_out_words(frame_out_words),.s_data(s_data),.s_hi(s_hi),.s_pair(s_pair),.take_two(take_two),
        .s_keep(4'hf),.s_last(s_last),.s_valid(s_valid),.s_ready(s_ready),.m_data(m_data),.m_keep(m_keep),
        .m_last(m_last),.m_valid(m_valid),.m_ready(m_ready),.status(status),.error_code(error_code),
        .rx_words(rx_words),.tx_words(tx_words));
    integer n,icount,ocount,loops,cases=0;
    function automatic [31:0] datum(input integer i);
        datum=32'hf53b6715^(32'h3201e51d*i);
    endfunction
    task automatic fail(input string msg);
        begin
            $display("FAIL %s n=%0d state=%d i=%0d o=%0d loops=%0d err=%0d",msg,n,dut.state,icount,ocount,loops,error_code);
            $fatal(1);
        end
    endtask
    // plane=0: opcode 6 ECHO, otherwise opcode 10 with eight channels.
    // mode 0/1/2 selects burst, mixed or scalar. 3,4 malformed TLAST.
    task automatic check(input integer length,plane,mode,expect_err);
        integer j,step,pairs;
        begin: body
            n=length; icount=0; ocount=0; loops=0; pairs=0;
            soft_reset=1; arm=0; s_valid=0; s_pair=0; s_last=0; m_ready=0;
            frame_out_words=n;
            for(j=0;j<16;j=j+1)h[j]=0;
            h[0]=plane?32'h50414342:32'h50414331;
            h[1]=plane?10:6; h[2]=n; h[3]=plane?8:0; h[4]=plane?8:1;
            h[5]=4; h[6]=1; h[7]=plane?4*plane:4; h[8]=h[6]; h[9]=h[7]; h[10]=1; h[11]=1;
            @(negedge clk); soft_reset=0; arm=1;
            @(negedge clk); arm=0;
            for(j=0;j<16;j=j+1)begin
                s_data=h[j]; s_valid=1;
                @(posedge clk);
                if(!s_ready || take_two)fail("header handshake");
                @(negedge clk);
            end
            s_valid=0;
            @(negedge clk);
            while(loops<250000)begin
                loops=loops+1;
                if(status[10])begin
                    if(expect_err==0 || error_code!==expect_err)fail("error code");
                    cases=cases+1;
                    $display("ACT n=%0d plane=%0d mode=%0d rejected=%0d",n,plane,mode,error_code);
                    disable body;
                end
                if(plane && icount==n)begin
                    if(dut.state!==dut.BIAS || dut.offset!==0 || dut.bank!==0 || rx_words!==16+n)
                        fail("plane completion");
                    cases=cases+1;
                    $display("ACT n=%0d plane=%0d mode=%0d pairs=%0d",n,plane,mode,pairs);
                    disable body;
                end
                s_valid=icount<n && loops%7!=0;
                s_data=datum(icount); s_hi=datum(icount+1);
                s_pair=icount<n && (mode==0 || (mode==1 && loops%3!=1));
                step=s_pair && (icount%2==0) && (icount+1<n) && (plane%2==0)?2:1;
                s_last=(!plane && mode!=4 && icount+step==n) || (mode==3 && icount==0);
                m_ready=loops%9<7;
                @(posedge clk);
                if(s_valid)begin
                    if(!s_ready || dut.idx!==icount || take_two!==(step==2) || dut.act_last!==(icount+step==n))
                        fail("unequal width or final location");
                    if(plane)begin
                        if(dut.offset!==icount%plane || dut.bank!==(icount/plane)%4 ||
                           dut.bankbase!==(((icount/plane)/4)*plane))fail("plane position");
                    end
                    if(take_two)pairs=pairs+1;
                    icount=icount+step;
                end
                if(m_valid)begin
                    if(plane || m_data!==datum(ocount) || m_keep!==15 || m_last!==(ocount==n-1))fail("echo data");
                    if(m_ready)ocount=ocount+1;
                end
                @(negedge clk);
                if(!plane && ocount==n)begin
                    if(!status[9] || expect_err!=0 || rx_words!==16+n || tx_words!==n)fail("echo completion");
                    cases=cases+1;
                    $display("ACT n=%0d plane=%0d mode=%0d pairs=%0d",n,plane,mode,pairs);
                    disable body;
                end
            end
            fail("timeout");
        end
    endtask
    initial begin
        repeat(5)@(negedge clk); resetn=1;
        check(0,0,0,3); check(32769,0,1,3);
        check(1,0,0,0); check(2,0,0,0); check(3,0,0,0); check(4,0,1,0);
        check(7,0,0,0); check(8,0,0,0); check(9,0,0,0);
        check(63,0,0,0); check(64,0,2,0); check(65,0,1,0);
        check(257,0,0,0); check(32767,0,1,0); check(32768,0,0,0);
        check(3,0,3,6); check(3,0,4,4);
        check(8,1,0,0); check(16,2,0,0); check(24,3,0,0); check(32,4,1,0);
        check(1016,127,1,0); check(1008,126,1,0);
        $display("PASS V20_B_ACT cases=%0d",cases);
        $finish;
    end
endmodule
