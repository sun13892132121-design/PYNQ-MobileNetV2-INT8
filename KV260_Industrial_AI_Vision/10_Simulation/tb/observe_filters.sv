`ifdef V21_MONITOR_FILTERS
    // 仿真专用观察器。取的是 XPM 端口上的实际读写使能，而非上游加载握手。
    // 同一个物理库在一拍内可以读、写两个不同地址。同址时 NO_CHANGE 不能保证新旧值。
    wire [15:0] filter_w, filter_r, filter_hits;
    genvar fb;
    generate for(fb=0;fb<16;fb=fb+1)begin:check_filter_port
        assign filter_w[fb]=dut.u_seq.u_engine.bank16[fb].filters.we;
        assign filter_r[fb]=dut.u_seq.u_engine.bank16[fb].filters.re;
        assign filter_hits[fb]=filter_w[fb] && filter_r[fb] &&
            (dut.u_seq.u_engine.bank16[fb].filters.wa==dut.u_seq.u_engine.bank16[fb].filters.ra);
    end endgenerate
    integer filter_writes=0, filter_active=0, filter_rd9=0, filter_same_cycle=0;
    reg [15:0] filter_coverage=16'b0;
    wire [15:0] filter_extra=filter_w & (filter_w-16'd1);
    wire [15:0] filter_invalid=filter_extra & (filter_extra-16'd1);
    always @(posedge aclk) if(aresetn) begin
        if((^filter_w)===1'bx || (^filter_r)===1'bx)fail("filter RAM unknown enable");
        if(filter_r!==16'b0 && filter_r!==16'hffff)fail("filter read enable mismatch");
        if(filter_r[0])filter_rd9=filter_rd9+1;
        if(filter_w!=0)begin
            if(filter_invalid!=0)fail("filter RAM too many writes");
            filter_writes=filter_writes+1+(|filter_extra);
            if(filter_r[0])begin
                if(filter_hits!==16'b0)fail("filter RAM collision or unknown address");
                filter_active=filter_active+1;
                filter_same_cycle=filter_same_cycle+1+(|filter_extra);
                filter_coverage=filter_coverage|filter_w;
            end
        end
    end
`endif
