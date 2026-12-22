`timescale 1ns/1ps
// Independent read/write slave models. Both engines run concurrently.
// The expected words are generated from byte addresses, not AXI beat indices.
// The slave never uses a DUT internal signal or a DUT-computed burst length
// when checking payload order. Write data can precede its AW handshake.
module tb_burst;
  reg clk=0, resetn=0;
  always #4 clk = !clk;
  reg cmd_valid=0;
  reg [31:0] cmd_addr=0, cmd_words=0;
  wire rcmd, wcmd, rdone, wdone, rerror, werror;
  wire [31:0] rdout;
  wire rdvalid;
  reg rdready=0;
  reg [31:0] wrin=0;
  reg wrvalid=0;
  wire wrready;
  wire [31:0] araddr,awaddr;
  wire [7:0] arlen,awlen;
  wire arvalid,awvalid,rready,wvalid,wlast,bready;
  reg arready=0,awready=0,rvalid=0,rlast=0,wready=0,bvalid=0;
  reg [1:0] rresp=0,bresp=0;
  wire [63:0] wdata;
  reg [63:0] rdata=0;
  wire [7:0] wstrb;
  v18_reader reader(.clk(clk),.resetn(resetn),.cmd_valid(cmd_valid),.cmd_ready(rcmd),
      .cmd_addr(cmd_addr),.cmd_words(cmd_words),.done(rdone),.error(rerror),
      .data(rdout),.valid(rdvalid),.ready(rdready),
      .araddr(araddr),.arlen(arlen),.arvalid(arvalid),.arready(arready),
      .rdata(rdata),.rresp(rresp),.rlast(rlast),.rvalid(rvalid),.rready(rready));
  v18_writer writer(.clk(clk),.resetn(resetn),.cmd_valid(cmd_valid),.cmd_ready(wcmd),
      .cmd_addr(cmd_addr),.cmd_words(cmd_words),.done(wdone),.error(werror),
      .data(wrin),.valid(wrvalid),.ready(wrready),
      .awaddr(awaddr),.awlen(awlen),.awvalid(awvalid),.awready(awready),
      .wdata(wdata),.wstrb(wstrb),.wlast(wlast),.wvalid(wvalid),.wready(wready),
      .bresp(bresp),.bvalid(bvalid),.bready(bready));

  // Stable pseudo-random controls, independent of simulator seeding.
  reg [31:0] rng=32'hc49b5a3d;
  function automatic [31:0] step(input [31:0] s);
      reg [31:0] t;
      begin t=s^(s<<13); t=t^(t>>17); step=t^(t<<5); end
  endfunction
  function automatic [31:0] payload(input [31:0] addr, input [31:0] tag);
      begin payload=step(addr^32'hba88ac45^tag); end
  endfunction

  integer cases=0, total_words=0, total_ar=0, total_aw=0;
  integer high_read=0, high_write=0, ahead=0, behind=0;
  integer hs_read=0, hs_write=0, stall_source=0, stall_data=0;
  integer r_end[0:4095], w_end[0:4095], aw_end[0:4095];
  integer cycle, rcount, wcount, rb, wb, ars, aws, ws, rs, bs, ra, wa;
  task automatic fail(input string msg);
    begin
      $display("FAIL %s cmd=%0d start=%h n=%0d cycle=%0d rb=%0d wb=%0d rs=%0d ws=%0d bs=%0d",
              msg,cases,cmd_addr,cmd_words,cycle,rb,wb,rs,ws,bs);
      $fatal(1);
    end
  endtask

  // mode: 0 no stalls, 1 random, 2 AW waits for W, 3 W waits for AW,
  //       4 long reader/user and W-channel stalls, 5 long B & R latency.
  // inject: 1 first RRESP and last BRESP, 2 bad RLAST and first BRESP,
  //         3 last RRESP only, 4 first BRESP only.
  task automatic transfer(input reg [31:0] start, input reg [31:0] n,
                           input integer mode, input integer inject, input bit bad);
    reg [31:0] aligned, tag, base, source_hold, stream_hold;
    reg [39:0] ar_hold,aw_hold;
    reg [72:0] w_hold;
    reg hold_ar,hold_aw,hold_w,hold_rd,hold_wr,hold_r,hold_b;
    reg read_done,write_done;
    reg [7:0] mask;
    integer beats,lo,hi,bcount,t_r,t_w;
    reg good;
    begin
      cases=cases+1; tag=step(cases);
      aligned={start[31:3],3'b0};
      beats=bad ? 0 : ((n+start[2]+1)>>1);
      cycle=0;rcount=0;wcount=0;rb=0;wb=0;ars=0;aws=0;rs=0;ws=0;bs=0;ra=0;wa=0;
      hold_ar=0;hold_aw=0;hold_w=0;hold_rd=0;hold_wr=0;hold_r=0;hold_b=0;
      read_done=0;write_done=0;t_r=0;t_w=0;
      @(negedge clk);
      if (rcmd!==1 || wcmd!==1 || rdone!==0 || wdone!==0) fail("command boundary");
      cmd_addr=start;cmd_words=n;cmd_valid=1;
      wrvalid=0;rdready=0; rvalid=0;bvalid=0;
      @(posedge clk);
      if (rcmd!==1 || wcmd!==1) fail("ready dropped");
      while(!(read_done && write_done)) begin
        @(negedge clk);
        cmd_valid=0;
        // Wiggle command inputs throughout the transaction to catch missing latches.
        cmd_addr=~rng;cmd_words=rng;
        cycle=cycle+1;
        if(cycle>15*n+5000 && !bad || cycle>8 && bad) fail("timeout");
        rng=step(rng);
        arready=(mode==0 || rng[0] || rng[1]);
        awready=(mode==0 || rng[3] || rng[4]) && (mode!=2 || wvalid || ws>aws);
        wready=(mode==0 || rng[6] || rng[7]) && (mode!=3 || aws>ws)
               && !(mode==4 && cycle%701 < 300);
        rdready=(mode==0 || rng[9] || rng[10]) && !(mode==4 && cycle%851<530);
        if (!hold_wr) begin
          wrvalid=!bad && (wcount<n) && (mode==0 || rng[11] || rng[12]);
          wrin=payload(start+wcount*4,tag);
        end
        if (!hold_r) begin
          rvalid=(rs<ars) && (mode==0 || rng[13] || rng[14])
                 && !(mode==5 && cycle%931<610);
          if(rvalid) begin
            base=aligned+rb*8;
            rdata={payload(base+4,tag),payload(base,tag)};
            rresp=(inject==1 && rb==0) ? 2'b10 : (inject==3 && rb+1==beats) ? 2'b11 : 2'b00;
            rlast=((rb+1)==r_end[rs]) ^ (inject==2 && rb==0);
          end else begin
            rdata='x;rresp='x;rlast='x;
          end
        end
        if (!hold_b) begin
          bvalid=(bs<aws && bs<ws) && (mode==0 || rng[16]) && !(mode==5 && cycle%821<490);
          if (bvalid) begin
            if (w_end[bs]!=aw_end[bs]) fail("WLAST vs AWLEN");
            bresp=(inject==1 && aw_end[bs]==beats) ? 2'b11 :
                  ((inject==2 || inject==4) && bs==0) ? 2'b10 : 2'b00;
          end else bresp='x;
        end

        @(posedge clk);
        if ((^({rcmd,wcmd,rdone,wdone,rerror,werror,arvalid,awvalid,rready,
                wvalid,bready,rdvalid,wrready}))===1'bx) fail("unknown control");
        if (hold_ar && (!arvalid || {araddr,arlen}!==ar_hold)) fail("AR stalled");
        if (hold_aw && (!awvalid || {awaddr,awlen}!==aw_hold)) fail("AW stalled");
        if (hold_w && (!wvalid || {wlast,wstrb,wdata}!==w_hold)) fail("W stalled");
        if (hold_rd && (!rdvalid || rdout!==stream_hold)) fail("stream stalled");
        hold_ar=arvalid&&!arready;ar_hold={araddr,arlen};
        hold_aw=awvalid&&!awready;aw_hold={awaddr,awlen};
        hold_w=wvalid&&!wready;w_hold={wlast,wstrb,wdata};
        hold_rd=rdvalid&&!rdready;stream_hold=rdout;
        hold_wr=wrvalid&&!wrready;hold_r=rvalid&&!rready;hold_b=bvalid&&!bready;
        if(hold_wr) stall_source=stall_source+1;
        if(hold_rd) stall_data=stall_data+1;
        if (rdone) begin
          if (read_done || ra!=beats || rb!=beats || rcount!=(bad ? 0 : n) || ars!=rs)
              fail("done before read retired, or duplicate");
          if(rerror!=(bad || inject==1 || inject==2 || inject==3)) fail("read error");
          read_done=1;t_r=cycle;
        end else if(rerror) fail("early read error");
        if(wdone) begin
          if (write_done || wa!=beats || wb!=beats || wcount!=(bad ? 0 : n) || ws!=aws || bs!=aws)
              fail("done before write retired, or duplicate");
          if(werror!=(bad || inject==1 || inject==2 || inject==4)) fail("write error");
          write_done=1;t_w=cycle;
        end else if(werror) fail("early write error");
        if (rcmd!=read_done || wcmd!=write_done) fail("unexpected command ready");
        if(read_done && (arvalid || rdvalid || rready)) fail("extra read");
        if(write_done && (awvalid || wvalid || wrready || bready)) fail("extra write");

        if (arvalid && arready) begin
          bcount=arlen+1;
          if ((^arlen)===1'bx || araddr!==(aligned+8*ra) || bcount>16 ||
              araddr[11:0]+8*bcount>4096 || ra+bcount>beats) fail("AR bounds");
          ra=ra+bcount;r_end[ars]=ra;ars=ars+1;
        end
        if (rvalid && rready) begin
          rb=rb+1;
          if (rb==r_end[rs]) rs=rs+1;
        end
        if (awvalid && awready) begin
          bcount=awlen+1;
          if ((^awlen)===1'bx || awaddr!==(aligned+8*wa) || bcount>16 ||
              awaddr[11:0]+8*bcount>4096 || wa+bcount>beats) fail("AW bounds");
          wa=wa+bcount;aw_end[aws]=wa;aws=aws+1;
        end
        if (wvalid && wready) begin
          if(wb>=beats) fail("write overrun");
          base=aligned+wb*8;
          mask=8'hff;
          if (wb==0 && start[2]) mask[3:0]=0;
          if (wb==beats-1 && (n[0]^start[2])) mask[7:4]=0;
          if (wstrb!==mask) fail("write mask");
          if (mask[0] && wdata[31:0]!==payload(base,tag)) fail("write low");
          if (mask[4] && wdata[63:32]!==payload(base+4,tag)) fail("write high");
          if (wlast!==1'b0 && wlast!==1'b1) fail("WLAST unknown");
          wb=wb+1;
          if (wlast) begin w_end[ws]=wb;ws=ws+1;end
        end
        if (bvalid && bready) bs=bs+1;
        if (rdvalid && rdready) begin
          if(rdout!==payload(start+4*rcount,tag) || rcount>=n) fail("read stream data");
          rcount=rcount+1;
        end
        if(wrvalid && wrready) wcount=wcount+1;
        if (ars-rs>high_read) high_read=ars-rs;
        if (aws-bs>high_write) high_write=aws-bs;
        if (high_read>8 || high_write>8) fail("outstanding exceeded");
        if (ws>aws) ahead=ahead+1;
        if (ws<aws) behind=behind+1;
      end
      total_ar=total_ar+ars;total_aw=total_aw+aws;
      if(!bad) total_words=total_words+n;
      if (!bad && mode==0 && n==65536) begin
        $display("UNTHROTTLED addr=%h n=%0d read_cycles=%0d write_cycles=%0d",start,n,t_r,t_w);
        if(t_r>n+20 || t_w>n+60) fail("long steady throughput regression");
      end
    end
  endtask

  integer i,j;
  reg [31:0] rand_word;
  initial begin
    repeat(5) @(posedge clk);
    @(negedge clk);resetn=1;
    transfer(32'h1000,0,0,0,1);
    transfer(32'h1001,11,0,0,1);
    transfer(32'h1002,7,0,0,1);
    transfer(32'h1004,65537,0,0,1);
    transfer(32'hffff_fffc,2,0,0,1);
    transfer(32'hfffc_0004,65536,0,0,1);
    transfer(32'hffff_fffc,1,0,0,0);
    transfer(32'hffff_fff8,2,1,0,0);
    for(i=0;i<32;i=i+1)
      for(j=1;j<=35;j=j+1)
        transfer(32'h007f_ff80+4*i,j,(i+j)%6,0,0);
    for (i=0;i<80;i=i+1) begin
      rand_word=step(rng);
      transfer(32'h1280_0000+{rand_word[13:0],2'b00},1+rand_word[26:14],i%6,i%5,0);
    end
    for(i=0;i<=4;i=i+1) begin
      transfer(32'h1234_5ffc,1,1,i,0);
      transfer(32'h0000_0000,2,1,i,0);
    end
    transfer(32'h0fff_fffc,65536,0,0,0);
    transfer(32'hfffc_0000,65536,0,0,0);
    transfer(32'h7fff_fffc,65536,4,1,0);
    transfer(32'h0000_0004,65535,5,3,0);
    if (!stall_data || !stall_source || !ahead || !behind || high_read!=8 || high_write!=8)
      fail("missing stress coverage");
    $display("PASS V19_BURST commands=%0d words_each=%0d AR=%0d AW=%0d max_R=%0d max_B=%0d early_W=%0d late_W=%0d write_stalls=%0d read_stalls=%0d",
      cases,total_words,total_ar,total_aw,high_read,high_write,ahead,behind,stall_source,stall_data);
    $finish;
  end
endmodule
