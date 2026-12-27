`timescale 1ns/1ps
// 无需模型数据。对比独立的 HWC4→CHW 映射，覆盖双字、单字、整页、尾页和两种旧模式。
// 下游任意推迟命令、数据和完成响应。若控制状态先于响应转移，下一笔地址就会暴露差异。
module tb_scatter;
    reg clk=0,resetn=0,start=0;
    always #5 clk=~clk;
    reg [1:0] mode=0;
    reg [31:0] dst=0,words=0,pitch=0;
    reg [15:0] groups=0,pixels=0;
    wire done,error;
    reg [31:0] s_data=0,s_hi=0;
    reg s_pair=0,s_valid=0,s_last=0;
    reg [3:0] s_keep=4'hf;
    wire s_ready,cmd_valid;
    wire [31:0] cmd_addr,cmd_words,data,data_hi;
    wire data_pair,valid;
    reg cmd_ready=0,wr_done=0,wr_error=0,ready=0;
    v18_scatter dut(.*);
    integer c=0,tests=0,total=0,total_dual=0,stalls=0,commands=0,cmdwait=0;
    integer received=0,sent=0,remain=0,latency=0,group=0,channel=0,offset=0,word_in_cmd=0;
    reg [31:0] rnd=32'hf264_82c5;
    reg held=0,heldcmd=0,source_blocked=0;
    reg [64:0] old_output;
    reg [63:0] old_command;
    reg checking=0;
    // 用不同的图样区分组号、页号、通道和位置。不依赖 DUT 的缓存地址。
    function automatic [31:0] sample(input integer pos);
        reg [31:0] q;
        begin
            q=(pos+32'h13ef9813)*32'h41c64e6d+32'h24681357;
            sample=q^(q>>15)^(q<<7);
        end
    endfunction
    function automatic [31:0] expect_word(input integer index);
        integer b,i;
        reg [31:0] q,answer;
        begin
            if (mode==1)begin
                // CHW 的一个低端字是同一通道四个连续位置的 4 个字节。
                for(i=0;i<4;i=i+1)begin
                    b=group*pixels+offset+4*index+i;
                    q=sample(b);
                    answer[i*8+:8]=q[channel*8+:8];
                end
                expect_word=answer;
            end else if(mode==2)expect_word=sample(group*128+index);
            else expect_word=sample(index);
        end
    endfunction
    task automatic fail(input string reason);
        begin
            $display("FAIL V21_SCATTER %s t=%0d test=%0d pos=%0d received=%0d group=%0d lane=%0d offset=%0d",
                reason,c,tests,sent,received,group,channel,offset);
            $fatal(1);
        end
    endtask
    function automatic integer page_length;
        page_length=(pixels-offset>=1024)?1024:pixels-offset;
    endfunction
    always @(posedge clk)begin
        c=c+1;
        if(c>600000)fail("timeout");
        if(resetn&&checking)begin
            if(error)fail("scatter error");
            if(heldcmd&&(!cmd_valid||{cmd_addr,cmd_words}!==old_command))fail("command changed while blocked");
            if(held&&(!valid||{data_pair,data_hi,data}!==old_output))fail("data changed while blocked");
            heldcmd=cmd_valid&&!cmd_ready;
            held=valid&&!ready;
            if(heldcmd)begin cmdwait=cmdwait+1;old_command={cmd_addr,cmd_words};end
            if(held)begin stalls=stalls+1;old_output={data_pair,data_hi,data};end
            source_blocked=s_valid&&!s_ready;
            if(s_valid&&s_ready)sent=sent+(s_pair?2:1);
            if(wr_done)begin
                if(remain!=0)fail("premature completion");
                if(mode==1)begin
                    if(channel==3)begin
                        channel=0;
                        if(offset+page_length()==pixels)begin group=group+1;offset=0;end
                        else offset=offset+page_length();
                    end else channel=channel+1;
                end else group=group+1;
            end
            if(cmd_valid&&cmd_ready)begin
                if(remain!=0||latency!=0||wr_done)fail("overlapping write");
                if(mode==1)begin
                    if(cmd_addr!==dst+(4*group+channel)*pitch+offset || cmd_words!==page_length()/4)
                        fail("CHW command");
                end else if(mode==2)begin
                    if(cmd_addr!==dst+520*group || cmd_words!==128)fail("row command");
                end else if(cmd_addr!==dst||cmd_words!==words)fail("raw command");
                commands=commands+1; word_in_cmd=0;remain=cmd_words;
            end
            if(valid&&ready)begin
                if(data_pair!==s_pair||remain<(data_pair?2:1))fail("beat width");
                if(data!==expect_word(word_in_cmd))begin
                    $display("got %h expected %h",data,expect_word(word_in_cmd));fail("low word");
                end
                if(data_pair&&data_hi!==expect_word(word_in_cmd+1))fail("high word");
                if(data_pair)total_dual=total_dual+1;
                remain=remain-(data_pair?2:1);
                word_in_cmd=word_in_cmd+(data_pair?2:1);
                received=received+(data_pair?2:1);
                total=total+(data_pair?2:1);
                if(remain==0)latency=1+rnd[13:11];
            end
        end
    end

    task automatic test(input integer kind,ng,n,p,input bit twin);
        begin
            @(negedge clk);
            tests=tests+1;
            mode=kind;groups=ng;pixels=n;pitch=p;s_pair=twin;
            dst=(kind==2)?32'h8000020c:32'h80004000;
            words=n*ng;start=1;sent=0;received=0;remain=0;latency=0;
            group=0;channel=0;offset=0;
            @(negedge clk);
            start=0;checking=1;
            while(!done)begin
                rnd=rnd*32'd1664525+32'd1013904223;
                // 数据源可主动留空。发出有效拍后，若没有被接收，继续发送同一个位置。
                if(sent==words)s_valid=0;
                else if(!source_blocked)s_valid=rnd[27:26]!=0;
                s_data=sample(sent);s_hi=sample(sent+1);s_last=sent+(s_pair?2:1)==words;
                cmd_ready=(rnd[23:21]>=3);
                ready=(rnd[19:17]>=2)&&(c%193>=23);
                wr_done=(latency==1);
                if(latency>0)latency=latency-1;
                @(negedge clk);
            end
            if(error||sent!=words||received!=words||remain||held||heldcmd||group!=ng)
                fail("final counts");
            s_valid=0;checking=0;ready=0;cmd_ready=0;wr_done=0;
        end
    endtask

    initial begin
        repeat(4)@(negedge clk);resetn=1;
        test(1,2,8,32,1);
        test(1,8,32,256,1);
        test(1,4,1024,1024,1);
        test(1,3,1056,2048,1);
        test(1,5,4096,8192,1);
        test(1,1,16384,16384,1);
        test(1,2,12,28,0);
        test(1,3,1028,4096,0);
        test(2,65,128,0,0);
        test(0,1,337,0,0);
        if(total_dual!=22200 || total!=56165 || commands!=322 || stalls==0 || cmdwait==0)
            fail("coverage");
        $display("PASS V21_SCATTER cases=%0d words=%0d pairs=%0d cmds=%0d cmdwait=%0d stalls=%0d", tests,total,total_dual,commands,cmdwait,stalls);
        $finish;
    end
endmodule
