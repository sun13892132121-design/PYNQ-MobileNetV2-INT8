`timescale 1ns/1ps
module tb_control;
    logic clk=0, resetn=0;
    always #4 clk=~clk;
    logic [11:0] s_axi_awaddr=0, s_axi_araddr=0;
    logic s_axi_awvalid=0, s_axi_arvalid=0, s_axi_wvalid=0;
    logic [31:0] s_axi_wdata=0;
    logic [3:0] s_axi_wstrb=0;
    logic s_axi_bready=0, s_axi_rready=0;
    wire s_axi_awready, s_axi_wready, s_axi_bvalid;
    wire s_axi_arready, s_axi_rvalid;
    wire [31:0] s_axi_rdata;
    wire [1:0] s_axi_rresp, s_axi_bresp;

    wire start;
    wire [31:0] base_addr, arena_bytes;
    logic busy=0, done=0;
    logic [31:0] error_code=0, packet_count=0, cycles=0;
    logic [31:0] read_words=0, write_words=0, run_cycles=0, stall_cycles=0;
    integer starts=0, reads=0, writes=0, rounds=0;
    integer early_a=0, early_d=0, equal_aw=0;
    logic last_start=0;

    v18_control dut(.*);

    always @(posedge clk) begin
        if (start && last_start) $fatal(1, "START held for multiple cycles");
        if (start) starts=starts+1;
        last_start=start;
        if (s_axi_awvalid && s_axi_awready) begin
            if (s_axi_wvalid && s_axi_wready) equal_aw=equal_aw+1;
            else if (!dut.w_full) early_a=early_a+1;
        end
        if (s_axi_wvalid && s_axi_wready && !s_axi_awvalid && !dut.aw_full)
            early_d=early_d+1;
        if (s_axi_bvalid && s_axi_bready) writes=writes+1;
        if (s_axi_rvalid && s_axi_rready) reads=reads+1;
    end

    task automatic address(input [11:0] a, input integer delay_cycles);
        repeat(delay_cycles+1) @(negedge clk);
        s_axi_awaddr=a;
        s_axi_awvalid=1;
        do @(posedge clk); while(!s_axi_awready);
        @(negedge clk);
        s_axi_awvalid=0;
        s_axi_awaddr='x;
    endtask

    task automatic payload(input [31:0] d, input [3:0] strb, input integer delay_cycles);
        repeat(delay_cycles+1) @(negedge clk);
        s_axi_wdata=d;
        s_axi_wstrb=strb;
        s_axi_wvalid=1;
        do @(posedge clk); while(!s_axi_wready);
        @(negedge clk);
        s_axi_wvalid=0;
        s_axi_wdata='x;
        s_axi_wstrb='x;
    endtask

    task automatic ack(input [1:0] resp, input integer stalls);
        do @(negedge clk); while(!s_axi_bvalid);
        repeat(stalls) begin
            if (!s_axi_bvalid || s_axi_bresp!==resp || s_axi_awready || s_axi_wready)
                $fatal(1, "B changed while stalled");
            @(negedge clk);
        end
        if (!s_axi_bvalid || s_axi_bresp!==resp) $fatal(1,"B response");
        s_axi_bready=1;
        @(negedge clk);
        s_axi_bready=0;
        if(s_axi_bvalid) $fatal(1,"B repeated");
    endtask

    task automatic wr(input [11:0] a,input [31:0] d,input [3:0] strb=15,input [1:0] resp=0);
        integer an,dn;
        an=$urandom_range(5,0);
        dn=$urandom_range(5,0);
        fork
            address(a,an);
            payload(d,strb,dn);
        join
        ack(resp,$urandom_range(8,0));
    endtask

    task automatic rd(input [11:0] a,input [31:0] expected,input [1:0] resp=0);
        @(negedge clk);
        s_axi_araddr=a;
        s_axi_arvalid=1;
        do @(posedge clk); while(!s_axi_arready);
        @(negedge clk);
        s_axi_arvalid=0;
        s_axi_araddr='x;
        repeat($urandom_range(7,0)) begin
            if (!s_axi_rvalid || s_axi_arready || s_axi_rdata!==expected || s_axi_rresp!==resp)
                $fatal(1,"R changed while stalled at %h got %h expected %h",a,s_axi_rdata,expected);
            @(negedge clk);
        end
        if (!s_axi_rvalid || s_axi_rdata!==expected || s_axi_rresp!==resp)
            $fatal(1,"R[%h]=%h expected %h, response %h",a,s_axi_rdata,expected,s_axi_rresp);
        s_axi_rready=1;
        @(negedge clk);
        s_axi_rready=0;
        if (s_axi_rvalid) $fatal(1,"R repeated");
    endtask

    task automatic finish_frame(input [31:0] code,input integer frame_id);
        @(negedge clk);
        busy=0;
        done=1;
        error_code=code;
        packet_count=387;
        cycles=10000000+frame_id;
        read_words=200+frame_id;
        write_words=400+frame_id;
        run_cycles=600+frame_id;
        stall_cycles=800+frame_id;
        @(negedge clk);
        done=0;
        error_code='x;
        packet_count='x;
        cycles='x;
        read_words='x;
        write_words='x;
        run_cycles='x;
        stall_cycles='x;
    endtask

    initial begin
        #2000000;
        $fatal(1,"Timeout");
    end

    integer i;
    logic [31:0] base, bytes, fault;
    initial begin
        repeat(4) @(negedge clk);
        if (start || s_axi_bvalid || s_axi_rvalid) $fatal(1,"reset");
        resetn=1;
        rd(48,32'h00190013);
        rd(4,0); rd(44,0); rd(52,0);
        rd(12'h104,0,2); rd(12'h005,0,2);
        wr(48,1,15,2); rd(4,8);
        wr(0,2); rd(4,0);
        wr(0,3); rd(4,8);
        wr(0,2); wr(0,1,0); wr(0,1,14); rd(4,0);
        if (starts!=0) $fatal(1,"spurious command");
        wr(8,32'h1122_3344);
        wr(8,32'haabb_ccdd,5);
        rd(8,32'h11bb_33dd);
        wr(12,32'h1122_3344);
        wr(12,32'haabb_ccdd,10);
        rd(12,32'haa22_cc44);
        // Reset between address/data must remove the old unpaired transfer.
        address(0,0);
        resetn=0;
        repeat(3) @(negedge clk);
        resetn=1;
        rd(8,0); rd(12,0);
        for (i=0; i<64; i=i+1) begin
            base=32'h0080_0000+(i<<16);
            bytes=32'h0100_0000+(i<<6);
            fault=(i%3==0)?(32'h100+i):0;
            fork
                wr(8,base);
                rd(48,32'h00190013);
            join
            wr(12,bytes);
            wr(0,1);
            if (starts!=i+1 || base_addr!=base || arena_bytes!=bytes) $fatal(1,"start");
            // Sequencer may take cycles before busy. Control must close that gap.
            rd(4,1);
            wr(8,~base); rd(4,9);
            busy=1;
            wr(12,~bytes);
            wr(0,2);
            wr(0,1);
            rd(8,base); rd(12,bytes);
            rd(52,i+1); rd(44,i);
            if (starts!=i+1) $fatal(1,"reentered");
            // Hold a status read and half a command across the done edge.
            @(negedge clk);
            s_axi_araddr=4;
            s_axi_arvalid=1;
            @(negedge clk);
            s_axi_arvalid=0;
            if (!s_axi_rvalid || s_axi_rdata!==9) $fatal(1,"busy read");
            if(i%2==0) address(0,0); else payload(1,15,0);
            finish_frame(fault,i);
            if (!s_axi_rvalid || s_axi_rdata!==9) $fatal(1,"read changed on done");
            s_axi_rready=1;
            @(negedge clk); s_axi_rready=0;
            if(i%2==0) payload(1,15,0); else address(0,0);
            ack(0,2);
            rd(4,(fault==0)?10:14);
            rd(16,fault); rd(20,387);
            rd(24,10000000+i); rd(28,200+i); rd(32,400+i);
            rd(36,600+i); rd(40,800+i);
            rd(44,i+1); rd(52,i+1);
            if (starts!=i+1) $fatal(1,"late write started a frame");
            if(i%2==0) begin
                wr(0,2);
                rd(4,0); rd(16,0); rd(44,i+1); rd(52,i+1);
            end
            rounds=rounds+1;
        end
        if(early_a==0 || early_d==0 || equal_aw==0) $fatal(1,"missing AXI coverage");
        $display("V19_CONTROL_PASS frames=%0d starts=%0d reads=%0d writes=%0d aw_first=%0d w_first=%0d simultaneous=%0d",rounds,starts,reads,writes,early_a,early_d,equal_aw);
        $finish;
    end
endmodule
