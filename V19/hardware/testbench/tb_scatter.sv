`timescale 1ns/1ps
module tb_scatter;
    reg clk=0, resetn=0, start=0;
    always #4 clk = ~clk;
    reg [1:0] mode;
    reg [31:0] dst, words, pitch;
    reg [15:0] groups, pixels;
    wire done, error;
    reg [31:0] s_data;
    reg [3:0] s_keep;
    reg s_valid=0, s_last=0;
    wire s_ready, cmd_valid;
    wire [31:0] cmd_addr, cmd_words;
    reg cmd_ready=0, wr_done=0, wr_error=0;
    wire [31:0] data;
    wire valid;
    reg ready=0;
    v18_scatter dut(.*);

    integer test_no=0, words_checked=0, commands=0, errors_checked=0;
    integer beats_blocked=0, cmds_blocked=0, source_blocked=0, min_delay=0;
    integer stamp [0:131071];
    reg [31:0] rnd=32'h81c034fd;
    function automatic [31:0] mix(input reg [31:0] x);
        reg [31:0] a;
        begin
            a=x^(x<<13); a=a^(a>>17); mix=a^(a<<5);
        end
    endfunction
    function automatic [31:0] value_at(input integer i);
        value_at=mix((i+1)*32'h9e3779b9 ^ (test_no*32'h32101));
    endfunction
    // The model maps *addresses* to their source bytes, without relying on
    // the RTL's channel, page, row or command traversal order.
    function automatic [31:0] expected_at(input integer rel);
        integer row, col, plane, x, b, origin;
        reg [31:0] tmp, result;
        begin
            if (mode==0) begin
                if (rel>=words) $fatal(1,"RAW overflow");
                expected_at=value_at(rel);
            end else if (mode==2) begin
                row=rel/130; col=rel%130;
                if (col>=128 || row>=words/128) $fatal(1,"ROW padding overwritten");
                expected_at=value_at(row*128+col);
            end else begin
                plane=(rel*4)/pitch; x=(rel*4)%pitch;
                if (plane>=4*groups || x+4>pixels) $fatal(1,"plane overrun");
                origin=(plane/4)*pixels+x;
                for (b=0; b<4; b=b+1) begin
                    tmp=value_at(origin+b);
                    result[8*b+:8]=tmp[8*(plane%4)+:8];
                end
                expected_at=result;
            end
        end
    endfunction

    // fail_mask: early TLAST, missing TLAST, bad KEEP, first and final BRESP.
    task automatic test_packet(input integer layout_id, ng, np, n, stride,
                               fail_mask, random_stalls);
        integer in_idx, out_idx, cmd_idx, ncmd, addr_word, outstanding;
        integer ack, ticks, overlap, ix;
        reg presenting, data_stall, cmd_stall;
        reg [31:0] held_data, held_addr, held_words, expected;
        begin
            @(negedge clk);
            if (done || error || cmd_valid || valid) $fatal(1,"not idle");
            test_no=test_no+1;
            mode=layout_id;
            dst=32'h1a1b0ffc+(test_no%2)*4;
            words=n; groups=ng; pixels=np; pitch=stride;
            start=1;
            @(posedge clk);
            @(negedge clk);
            start=0;
            in_idx=0; out_idx=0; cmd_idx=0; outstanding=0;
            presenting=0; data_stall=0; cmd_stall=0; ticks=0; ack=0; overlap=0;
            ncmd=layout_id==1 ? 4*ng*((np+1023)/1024) : (layout_id==2 ? n/128 : 1);
            while (!done) begin
                if (++ticks>500+35*n) $fatal(1,"timeout packet %d in %d out %d state %d",test_no,in_idx,out_idx,dut.state);
                rnd=mix(rnd);
                if (!presenting && in_idx<n && (!random_stalls || |rnd[2:0])) presenting=1;
                s_valid=presenting;
                s_data=presenting ? value_at(in_idx) : 32'hxxxxxxxx;
                s_last=((in_idx==n-1) && !(fail_mask&2)) || ((in_idx==1) && (fail_mask&1));
                s_keep=((in_idx==n/2) && (fail_mask&4)) ? 4'hd : 4'hf;
                cmd_ready=!outstanding && !ack && (!random_stalls || rnd[12]);
                ready=(outstanding!=0) && (!random_stalls || |rnd[6:5]);
                wr_done=(ack==1);
                wr_error=wr_done && (((fail_mask&8) && cmd_idx==1) ||
                                      ((fail_mask&16) && cmd_idx==ncmd));
                @(posedge clk);
                if (error) $fatal(1,"error before done");
                if (data_stall && (!valid || data!==held_data)) $fatal(1,"unstable data");
                if (cmd_stall && (!cmd_valid || cmd_addr!==held_addr || cmd_words!==held_words))
                    $fatal(1,"unstable command");
                if (in_idx==n && s_ready) $fatal(1,"accepted excess input");
                if (cmd_valid && (outstanding || ack)) $fatal(1,"command before response");
                if (valid && !outstanding) $fatal(1,"unexpected writer data");
                if (ack) ack=ack-1;
                data_stall=valid&&!ready; held_data=data;
                cmd_stall=cmd_valid&&!cmd_ready; held_addr=cmd_addr; held_words=cmd_words;
                if (cmd_stall) cmds_blocked=cmds_blocked+1;
                if (data_stall) beats_blocked=beats_blocked+1;
                if (s_valid&&!s_ready) source_blocked=source_blocked+1;
                if (s_valid&&s_ready) begin
                    presenting=0;
                    in_idx=in_idx+1;
                    if (valid&&ready) overlap=overlap+1;
                end
                if (cmd_valid&&cmd_ready) begin
                    if (^cmd_addr===1'bx || ^cmd_words===1'bx || cmd_addr[1:0] ||
                        cmd_addr<dst || !cmd_words || cmd_words>65536) $fatal(1,"bad cmd");
                    addr_word=(cmd_addr-dst)/4;
                    outstanding=cmd_words;
                    cmd_idx=cmd_idx+1;
                end
                if (valid&&ready) begin
                    if (addr_word<0 || addr_word>131071 || stamp[addr_word]===test_no)
                        $fatal(1,"duplicate address or range failure");
                    stamp[addr_word]=test_no;
                    expected=expected_at(addr_word);
                    if (data!==expected) $fatal(1,"test %d beat %d addr %d got %h expected %h",
                        test_no,out_idx,addr_word,data,expected);
                    out_idx=out_idx+1;
                    addr_word=addr_word+1;
                    outstanding=outstanding-1;
                    if (!outstanding) begin
                        ack=random_stalls ? 1+rnd[21:18] : 1;
                        if (ack==1) min_delay=min_delay+1;
                    end
                end
                @(negedge clk);
            end
            if (in_idx!=n || out_idx!=n || cmd_idx!=ncmd || ack!=0 || outstanding!=0 ||
                !wr_done || valid || cmd_valid || s_ready)
                $fatal(1,"done before drain %d recv=%d tx=%d cmd=%d/%d",test_no,in_idx,out_idx,cmd_idx,ncmd);
            if (error!==(fail_mask!=0)) $fatal(1,"error mismatch test %d mask=%d",test_no,fail_mask);
            if (!random_stalls && layout_id!=0 && n>=2048 && !overlap)
                $fatal(1,"no overlap");
            if (fail_mask) errors_checked=errors_checked+1;
            words_checked=words_checked+n;
            commands=commands+cmd_idx;
            if (!random_stalls)
                $display("No-stall mode=%0d groups=%0d pixels=%0d words=%0d cycles=%0d overlap=%0d",layout_id,ng,np,n,ticks,overlap);
            wr_done=0; wr_error=0; s_valid=0; s_last=0; cmd_ready=0; ready=0;
            @(posedge clk);
        end
    endtask

    task automatic bad_descriptor(input integer mi, ni, gi, pi, si, ai);
        begin
            @(negedge clk);
            mode=mi; words=ni; groups=gi; pixels=pi; pitch=si; dst=ai;
            start=1;
            @(posedge clk);
            @(negedge clk);
            start=0;
            if (!done || !error || cmd_valid || s_ready || valid) $fatal(1,"descriptor accepted");
            @(posedge clk);
            @(negedge clk);
            if (done || error) $fatal(1,"expected single done pulse");
        end
    endtask
    integer j, g, p;
    integer sizes [0:14];
    initial begin
        sizes[0]=32; sizes[1]=64; sizes[2]=128; sizes[3]=192; sizes[4]=224;
        sizes[5]=256; sizes[6]=352; sizes[7]=512; sizes[8]=672; sizes[9]=896;
        sizes[10]=960; sizes[11]=1024; sizes[12]=1344; sizes[13]=4096; sizes[14]=16384;
        repeat(5) @(posedge clk);
        @(negedge clk); resetn=1;
        bad_descriptor(3,1,1,1,4,0);
        bad_descriptor(0,0,1,0,0,0);
        bad_descriptor(0,65537,0,0,0,0);
        bad_descriptor(2,127,0,0,0,0);
        bad_descriptor(1,2,1,2,4,0);
        bad_descriptor(1,64,0,64,64,0);
        bad_descriptor(1,64,1,64,32,0);
        bad_descriptor(1,64,1,64,66,0);
        bad_descriptor(1,64,1,64,64,1);
        test_packet(0,0,0,1,0,0,1);
        test_packet(0,0,0,20,0,0,0);
        test_packet(0,0,0,1280,0,0,1);
        test_packet(0,0,0,16384,0,0,1);
        test_packet(0,0,0,65536,0,0,1);
        test_packet(1,3,4,12,12,0,1);
        test_packet(1,2,1028,2056,1040,0,1);
        test_packet(1,1,16384,16384,16384,0,0);
        test_packet(1,8,64,512,64,0,0);
        test_packet(1,2,1344,2688,4096,0,0);
        test_packet(2,1,256,256,16384,0,1);
        test_packet(2,1,8064,8064,16384,0,0);
        test_packet(2,1,8064,8064,16384,0,1);
        for (j=0;j<15;j=j+1) begin
            p=sizes[j]; g=p>=4096 ? 2 : 8;
            test_packet(1,g,p,g*p,p,0,1);
            test_packet(1,g,p,g*p,p+16,0,1);
        end
        for (j=0;j<5;j=j+1) begin
            test_packet(0,1,0,20,0,1<<j,1);
            test_packet(1,4,352,1408,512,1<<j,1);
            test_packet(2,1,256,256,16384,1<<j,1);
        end
        test_packet(1,8,512,4096,512,0,1);
        if (!beats_blocked || !cmds_blocked || !source_blocked || !min_delay) $fatal(1,"missing stalls");
        $display("PASS packets=%0d words=%0d commands=%0d injected_errors=%0d invalid_descriptors=9",test_no,words_checked,commands,errors_checked);
        $display("STALLS input=%0d command=%0d data=%0d single_cycle_responses=%0d",source_blocked,cmds_blocked,beats_blocked,min_delay);
        $finish;
    end
endmodule
