`timescale 1ns/1ps
module tb_prefetch;
    reg clk=0,resetn=0,soft_reset=0,arm=0;
    reg [31:0] s_data=0,h[0:15];
    reg [15:0] frame_out_words=0;
    reg s_valid=0,s_last=0,m_ready=0;
    wire [31:0] m_data,status,error_code,rx_words,tx_words;
    wire [3:0] m_keep;
    wire m_valid,m_last,s_ready,take_two;
    always #4 clk=~clk;
    cnn_axis_wrapper dut(.clk(clk),.resetn(resetn),.soft_reset(soft_reset),.arm(arm),
        .frame_out_words(frame_out_words),.s_data(s_data),.s_hi(32'h0),.s_pair(1'b0),.take_two(take_two),
        .s_keep(4'hf),.s_last(s_last),.s_valid(s_valid),.s_ready(s_ready),.m_data(m_data),.m_keep(m_keep),
        .m_last(m_last),.m_valid(m_valid),.m_ready(m_ready),.status(status),.error_code(error_code),
        .rx_words(rx_words),.tx_words(tx_words),.stall_cycles());
    integer packet,loops,macs,requested,bursts,cases=0;
    function automatic [31:0] weight(input integer i);
        weight=32'h9c469ef5^(32'hdf1de45d*i);
    endfunction
    task automatic fail(input string reason);
        begin
            $display("FAIL %s op=%0d loops=%0d state=%0d waddr=%h wr_q=%h macs=%0d err=%h",reason,
                      packet,loops,dut.state,dut.waddr,dut.wr_q,macs,error_code);
            $fatal(1);
        end
    endtask
    task automatic run_case(input integer op,ci,co,k,hgt,w,ow,oh);
        integer j,na,nw,it,nt,addr,required;
        reg [31:0] expected_word;
        begin
            packet=op; loops=0; it=0; bursts=0; macs=0; requested=0;
            na=(op==5)?ci:(ci*w*hgt+3)/4;
            nw=ci*k*k*(co/4); nt=16+na+nw+3*co;
            required=nw*ow*oh/(op==8?4:1);
            soft_reset=1; arm=0; s_last=0; s_valid=0; m_ready=0;
            frame_out_words=op==5?20:ow*oh*(co/4);
            for(j=0;j<16;j=j+1)h[j]=0;
            h[0]=32'h50414331; h[1]=op; h[2]=na; h[3]=nw; h[4]=ci; h[5]=co;
            h[6]=hgt; h[7]=w; h[8]=oh; h[9]=ow; h[10]=k; h[11]=1;
            @(negedge clk); soft_reset=0; arm=1;
            @(negedge clk); arm=0;
            while(!status[9])begin
                loops=loops+1;
                if(loops>200000)fail("timeout");
                s_valid=(it<nt);
                s_last=it==nt-1;
                if(it<16)s_data=h[it];
                else if(it<16+na)s_data=it^32'ha00116;
                else if(it<16+na+nw)s_data=weight(it-16-na);
                else s_data=1;
                m_ready=loops%7>1;
                @(posedge clk);
                if(status[10]!==0)fail("protocol");
                if(s_valid && s_ready)it=it+1;
                if(dut.prefetch)begin
                    // Check U against T's waddr+1, including kx/ky/ic wrap.
                    if(dut.state!==dut.MAC || !dut.re_weight || dut.wr_q!==dut.waddr[12:0] ||
                       dut.wr!==(dut.waddr[12:0]+13'd1))fail("address equivalence");
                    requested=requested+1;
                end
                if(dut.state==dut.READ)bursts=bursts+1;
                if(dut.mac_ram && dut.weight_read!==expected_word)fail("RAM value");
                if(dut.state==dut.MAC)begin
                    addr=dut.waddr;
                    if(addr<0 || addr>=nw || dut.wr_q!==addr)fail("weight index");
                    expected_word=weight(addr);
                    macs=macs+1;
                end
                @(negedge clk);
            end
            if(status[10] || bursts+requested!=required || macs!=required || it!=nt ||
               tx_words!=={16'b0,frame_out_words})fail("completion");
            cases=cases+1;
            $display("PREFETCH op=%0d ci=%0d co=%0d k=%0d words=%0d reads=%0d sequential=%0d",
                     op,ci,co,k,macs,bursts,requested);
        end
    endtask
    initial begin
        repeat(5)@(negedge clk); resetn=1;
        run_case(5,1280,20,1,1,1,1,1);
        run_case(5,1,20,1,1,1,1,1);
        run_case(0,3,4,3,5,6,4,3);
        run_case(0,910,4,3,3,3,1,1);
        run_case(0,1,4,1,2,2,2,2);
        run_case(0,1024,32,1,1,1,1,1);
        run_case(8,16,12,1,2,8,8,2);
        $display("PASS V20_U_PREFETCH cases=%0d",cases);
        $finish;
    end
endmodule
