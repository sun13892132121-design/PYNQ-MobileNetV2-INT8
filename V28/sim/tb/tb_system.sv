// V28 沿用 V20 P125 的锁步检查，每个输入、输出、分数和包边界都必须匹配。
// 把模拟物理基地址置到能容纳 8 MiB 且避开 PMU 保留区的最高合法位置，另检 bit31 与 SRAM 标签。
// 开关背压由有种子 xorshift 决定。没有板级互连或真实 DDR，周期不可直接折算为实测速度。
`timescale 1ns/1ps
module tb_system;
    `include "ports.svh"
    localparam [31:0] BASE=32'h7f700000;
    // 默认把参考图片的 90000 字节原始像素送至 PL。+PACKED 用旧的 257×257×4 布局。
    integer packed_mode,expected_ddr,expected_four,raw_words=0,gray_words=0;
    integer stripe=0,stripe_total=0,ref_base,ref_row,ref_x,ir,ic,ib,prep_count=0,first_tx;
    always #3.000 aclk=~aclk;
    `V28_DUT dut(.*);

    // 根据原始 TX 向量重排输入，不修改任何 RX、分类分数或 DDR 镜像。
    // 每次被旁路的 B 支路也逐字比较，以免最终分数碰巧相同而掩盖错误。
    localparam integer STREAM_WORDS=1886267;
    reg [31:0] golden[0:N_TX-1];
    reg [31:0] b_ref[0:70655];
    integer nb=0;
    integer b_overlap=0,b_group_count=0,b_weight_words=0,b_stalled=0;
    integer wpkt=32,windex=0,wr_rows=0,woff,wci,wlen,skip_w,wretired=0;
    reg [63:0] mem[0:1048575];
    reg [31:0] tx[0:N_TX-1],rx[0:N_RX-1],scores[0:19],te[0:386],re[0:386];
    integer i,j,ar=0,aw=0,r=0,w=0,b=0,rb=0,wb=0;
    integer ra[0:15],wa[0:15],nr[0:15],nw[0:15];
    reg [31:0] rnd=32'h18ad3042;
    reg hold_r=0,hold_b=0,allowed=0;
    integer four_packets=0,four_beats=0,previous_four=-1;
    integer plane_packets=0,plane_beats=0,previous_plane=-1,plane_word;
    integer dual_packets=0,dual_beats=0,quad_packets=0,quad_beats=0;
    integer octets_in=0,octets_out=0,octet_packets=0,tiles=0,t_off=0;
    integer ti,tj,tk,t_base,t_pixel,t_stride,t_addr,t_total;
    // 按原始 RX 逐个字节核查每一块转置结果和 4 个目的地址，独立于 SRAM 分区逻辑。
    always @(posedge aclk)if(aresetn)begin
      if(dut.u_seq.state==12 && dut.rd_valid && dut.rd_ready)begin
        if(!dut.rd_four || packed_mode)fail("raw input lane");
        raw_words=raw_words+4;
      end
      if(dut.u_seq.gray_we)gray_words=gray_words+8;
      if(dut.u_seq.state==11 || dut.u_seq.state==12)prep_count=prep_count+1;
      if(dut.u_seq.launch)stripe=0;
      // 直接从冻结 TX 的三个原始条带独立还原 3×8 窗口，检查跨行、倒序和补零。
      if(dut.u_seq.u_engine.front.read_valid)begin
        ref_base=dut.packet_count<8 ? 0 : (dut.packet_count<16 ? te[7] : te[15]);
        if(dut.u_seq.u_engine.front.read_rot!==((stripe/32)*2)%3)fail("V28 stripe rotation");
        for(ir=0;ir<3;ir=ir+1)begin
          ib=(2*(stripe/32)+ir)%3;
          ref_row=ref_base+16+257*(2*(stripe/32)+ir);
          if(dut.u_seq.u_engine.front.initial_x[ib]!==tx[ref_row][23:0])fail("V28 padding");
          for(ic=0;ic<8;ic=ic+1)begin
            ref_x=ref_row+1+(stripe%32)*8+ic;
            if(dut.u_seq.u_engine.front.strip[ib][ic*24+:24]!==tx[ref_x][23:0])begin
              $display("stripe=%0d bank=%0d word=%0d got=%h ref=%h",stripe,ib,ref_x,
                       dut.u_seq.u_engine.front.strip[ib][ic*24+:24],tx[ref_x][23:0]);
              fail("V28 stem input");
            end
          end
        end
        stripe=stripe+1;stripe_total=stripe_total+1;
      end
      if(dut.u_seq.launch)t_off=0;
      if(dut.u_seq.tile_valid)begin
        ti=dut.packet_count;
        t_base=ti==0?0:re[ti-1];
        t_pixel=dut.u_seq.rom[204:190];t_stride=dut.u_seq.rom[219:205];
        t_total=(dut.u_seq.rom[167:136]&32'h7fffffff)-32'h84080;
        t_addr=(t_total+(t_off/t_pixel)*4*t_stride+(t_off%t_pixel))/4;
        if(t_pixel==0 || t_off+16>re[ti]-t_base || dut.u_seq.tile_addr!==t_addr ||
           dut.u_seq.tile_stride!==(t_stride/4))fail("V28 CHW tile address");
        for(tj=0;tj<4;tj=tj+1)for(tk=0;tk<16;tk=tk+1)
          if(dut.u_seq.tile_data[128*tj+8*tk+:8]!==rx[t_base+t_off+tk][8*tj+:8])fail("V28 CHW data");
        t_off=t_off+16;tiles=tiles+1;
      end
    end
    integer count=0,ntx=0,nrx=0,itx=0,irx=0,dr=0,dw=0;
    reg [31:0] node_end[0:N_NODES-1];
    integer node_index=0,read_cmds=0,write_cmds=0,write_beats=0;
    integer ar_wait=0,r_wait=0,aw_wait=0,w_wait=0,b_wait=0;
    integer src_wait=0,dst_wait=0;
    reg ar_hold=0,aw_hold=0,w_hold=0;
    reg [39:0] last_ar,last_aw;
    reg [144:0] last_w;
    task automatic fail(input string why);
      begin
        $display("FAIL %s cycle=%0d packet=%0d error=%h tx=%0d rx=%0d AR/R=%0d/%0d AW/W/B=%0d/%0d/%0d",why,count,dut.packet_count,dut.error_code,ntx,nrx,ar,r,aw,w,b);
        $fatal(1);
      end
    endtask
    // 从冻结向量逐包独立定位矩阵权重，检查分路、写地址、写掩码和每个字。
    always @(posedge aclk)if(aresetn && allowed)begin
        if(dut.u_seq.w_fire)begin
            if(wpkt>384 || dut.u_seq.prefetch.pid!==wpkt)fail("V28 PW packet id");
            wlen=tx[te[wpkt-1]+3];wci=tx[te[wpkt-1]+4];
            woff=te[wpkt]-wlen+windex;
            if(dut.u_seq.w_data!=={tx[woff+3],tx[woff+2],tx[woff+1],tx[woff]})fail("V28 PW data");
            if(dut.u_seq.w_addr!==(wr_rows%512) || dut.u_seq.w_bank!==((windex%wci)/4%12) ||
                dut.u_seq.prefetch.group_last!==((windex+4)%wci==0))fail("V28 PW address");
            if((windex+4)%wci==0 || (windex%wci)%48==44)wr_rows=wr_rows+1;
            b_weight_words=b_weight_words+4;
            if((windex+4)%wci==0)b_group_count=b_group_count+1;
            if(dut.u_seq.u_engine.core.rd9)b_overlap=b_overlap+1;
            windex=windex+4;
            if(windex==wlen)begin
                windex=0;wpkt=wpkt+1;
                while(wpkt<=384 && tx[te[wpkt-1]+1]==2)wpkt=wpkt+1;
            end
        end
        if(dut.u_seq.retire)wretired=wretired+1;
        if(dut.u_seq.u_engine.core.dot_mode && !dut.u_seq.u_engine.core.exhausted && !dut.u_seq.w_available)
            b_stalled=b_stalled+1;
    end
    task automatic remap;
      integer pkt,lo,hi,n,p,x,y,dst,side,coeff,channels,span,channel,pos,lane;
      begin
        lo=0;dst=0;side=0;
        for(pkt=0;pkt<387;pkt=pkt+1)begin
          hi=te[pkt];
          // 仅按原始参考头里的通道数和宽高重排，独立于 DUT 的固定地址计划与分组规则。
          if((golden[lo+1]==10 || golden[lo+1]==12) && golden[lo+14][0]==0)begin
            channels=golden[lo+4];span=golden[lo+6]*golden[lo+7]/4;
            n=golden[lo+2];
            if(channels%4 || span%4 || n!=span*channels || lo+16+n>hi)fail("PW reference layout");
            for(p=lo;p<lo+16;p=p+1)begin tx[dst]=golden[p];dst=dst+1;end
            for(channel=0;channel<channels;channel=channel+4)
              for(pos=0;pos<span;pos=pos+4)
                for(lane=0;lane<4;lane=lane+1)
                  for(p=0;p<4;p=p+1)begin
                    tx[dst]=golden[lo+16+(channel+lane)*span+pos+p];dst=dst+1;
                  end
            for(p=lo+16+n;p<hi;p=p+1)begin tx[dst]=golden[p];dst=dst+1;end
          end else if(golden[lo+1]==9 || golden[lo+1]==2)begin
            n=golden[lo+2];
            coeff=hi-lo-16-n;
            if((golden[lo+1]==9 && (n!=16900 || coeff!=21)) ||
               (golden[lo+1]==2 && (n!=2*golden[lo+13] || coeff!=12))) fail("reference layout");
            for(p=0;p<16;p=p+1)begin tx[dst]=golden[lo+p];dst=dst+1;end
            for(p=0;p<coeff;p=p+1)begin tx[dst]=golden[lo+n+16+p];dst=dst+1;end
            if(golden[lo+1]==9)begin
              for(y=0;y<130;y=y+1)for(x=0;x<130;x=x+1)begin
                p=lo+16+130*y+x;
                if(x==0||x==129||y==0||y==129)begin
                  if(golden[p]!==0)fail("nonzero border");
                end else begin tx[dst]=golden[p];dst=dst+1;end
              end
            end else begin
              for(p=0;p<n/2;p=p+1)begin
                tx[dst]=golden[lo+16+p];dst=dst+1;
                b_ref[side]=golden[lo+16+n/2+p];side=side+1;
              end
            end
          end else for(p=lo;p<hi;p=p+1)begin tx[dst]=golden[p];dst=dst+1;end
          te[pkt]=dst;lo=hi;
        end
        if(dst!=STREAM_WORDS || side!=70656 || lo!=N_TX)fail("remap size");
      end
    endtask
    always @(posedge aclk) if(aresetn && dut.u_seq.u_engine.bypass.valid_a[2])begin
        if(nb>=70656 || dut.u_seq.u_engine.bypass.b2!=={b_ref[nb+3],b_ref[nb+2],b_ref[nb+1],b_ref[nb]})
            fail("forwarded projection");
        nb=nb+4;
    end
    task automatic check_addr(input [31:0] a,input [7:0] len,input [2:0] size,input [1:0] burst);
      begin
        if(!allowed || ^{a,len}===1'bx || a[3:0]!=0 || a<BASE || a>=BASE+'h800000 || {1'b0,a}+16*(len+1) > {1'b0,BASE}+33'h00800000 ||
          size!==4 || burst!==1 || len>7 || a[6:0]+16*(len+1)>128 || a[11:0]+16*(len+1)>4096) fail("address");
      end
    endtask
    always @(negedge aclk) if(aresetn) begin
        rnd=rnd^(rnd<<13); rnd=rnd^(rnd>>17); rnd=rnd^(rnd<<5);
        m_axi_arready=ar-r<8 && |rnd[2:0];
        m_axi_awready=aw-b<8 && |rnd[5:3];
        m_axi_wready=w<aw && |rnd[8:6];
        if(!hold_r) begin
            m_axi_rvalid=r<ar && |rnd[11:9];
            if(m_axi_rvalid) begin
                m_axi_rdata={mem[ra[r&15]+1],mem[ra[r&15]]};
                m_axi_rlast=nr[r&15]==1;
            end
        end
        if(!hold_b) m_axi_bvalid=b<w && |rnd[14:12];
    end
    always @(posedge aclk) if(aresetn) begin
        count=count+1;
        if({m_axi_arprot,m_axi_awprot}!==6'b010010 || {m_axi_arcache,m_axi_awcache}!==8'h22) fail("AXI sidebands"); if(count>20000000) fail("timeout");
        // Master payload and VALID must stay unchanged until accepted.
        if(ar_hold && {m_axi_arvalid,m_axi_araddr,m_axi_arlen}!=={1'b1,last_ar}) fail("AR stall");
        if(aw_hold && {m_axi_awvalid,m_axi_awaddr,m_axi_awlen}!=={1'b1,last_aw}) fail("AW stall");
        if(w_hold && {m_axi_wvalid,m_axi_wdata,m_axi_wstrb,m_axi_wlast}!=={1'b1,last_w}) fail("W stall");
        ar_hold=m_axi_arvalid && !m_axi_arready;
        aw_hold=m_axi_awvalid && !m_axi_awready;
        w_hold=m_axi_wvalid && !m_axi_wready;
        if(ar_hold) begin ar_wait=ar_wait+1; last_ar={m_axi_araddr,m_axi_arlen}; end
        if(aw_hold) begin aw_wait=aw_wait+1; last_aw={m_axi_awaddr,m_axi_awlen}; end
        if(w_hold) begin w_wait=w_wait+1; last_w={m_axi_wdata,m_axi_wstrb,m_axi_wlast}; end
        hold_r=m_axi_rvalid && !m_axi_rready;
        hold_b=m_axi_bvalid && !m_axi_bready;
        if(hold_r) r_wait=r_wait+1;
        if(hold_b) b_wait=b_wait+1;
        if(dut.rd_cmd_valid && dut.rd_cmd_ready) read_cmds=read_cmds+1;
        if(dut.wr_cmd_valid && dut.wr_cmd_ready) write_cmds=write_cmds+1;
        if(dut.u_seq.u_engine.s_valid && !dut.u_seq.u_engine.s_ready) src_wait=src_wait+1;
        if(dut.u_seq.u_engine.m_valid && !dut.u_seq.u_engine.m_ready) dst_wait=dst_wait+1;
        if(m_axi_arvalid && m_axi_arready) begin
            check_addr(m_axi_araddr,m_axi_arlen,m_axi_arsize,m_axi_arburst);
            if(m_axi_araddr>=BASE+32'h300000) fail("unexpected activation read");
            ra[ar&15]=(m_axi_araddr-BASE)>>3; nr[ar&15]=m_axi_arlen+1; ar=ar+1;
        end
        if(m_axi_awvalid && m_axi_awready) begin
            check_addr(m_axi_awaddr,m_axi_awlen,m_axi_awsize,m_axi_awburst);
            wa[aw&15]=(m_axi_awaddr-BASE)>>3; nw[aw&15]=m_axi_awlen+1; aw=aw+1;
        end
        if(m_axi_rvalid && m_axi_rready) begin
            nr[r&15]=nr[r&15]-1; ra[r&15]=ra[r&15]+2; rb=rb+1;
            if(m_axi_rlast) r=r+1;
        end
        if(m_axi_wvalid && m_axi_wready) begin
            write_beats=write_beats+1;
            if(m_axi_wlast!==(nw[w&15]==1) || ^m_axi_wstrb===1'bx || !m_axi_wstrb) fail("W framing");
            if(wa[w&15]>='h300000/8) fail("unexpected activation write");
            if(wa[w&15]<'h300000/8 && !(wa[w&15]>='h41000/8 && wa[w&15]<'h41050/8)) begin
                $display("WA offset %h",wa[w&15]*8); fail("write into protected area");
            end
            for(j=0;j<16;j=j+1) if(m_axi_wstrb[j]) begin
                mem[wa[w&15]+(j>>3)][(j%8)*8+:8]=m_axi_wdata[j*8+:8]; wb=wb+1;
            end
            nw[w&15]=nw[w&15]-1; wa[w&15]=wa[w&15]+2;
            if(m_axi_wlast) w=w+1;
        end
        if(m_axi_bvalid && m_axi_bready) b=b+1;
        if(dut.rd_valid && dut.rd_ready) dr=dr+(dut.rd_four ? 4 : dut.rd_pair ? 2:1);
        if(dut.wr_valid && dut.wr_ready) dw=dw+1;
        if(dut.u_seq.u_engine.s_valid && dut.u_seq.u_engine.s_ready) begin
            first_tx=itx==0?0:te[itx-1];
            if(!packed_mode && (itx==0 || itx==8 || itx==16) && ntx==first_tx+16)
                ntx=ntx+tx[first_tx+2]; // 原图模式由上面的首层窗口逐像素核查
            skip_w=(itx>=32 && itx<=384) ? tx[te[itx-1]+3] : 0;
            if(ntx>=N_TX || itx>=387 || dut.u_seq.u_engine.s_data!==tx[ntx] ||
                dut.u_seq.u_engine.s_keep!==4'hf || dut.u_seq.u_engine.s_last!==(te[itx]==ntx+skip_w+(dut.u_seq.slot_planes?16:dut.u_seq.slot_eight?8:dut.u_seq.slot_four?4:dut.u_seq.use_pair?2:1))) begin
                $display("TX pkt=%0d word=%0d got=%h expect=%h last=%b end=%0d",itx,ntx,dut.u_seq.u_engine.s_data,tx[ntx],dut.u_seq.u_engine.s_last,te[itx]);
                fail("TX");
            end
            if(dut.u_seq.slot_planes===1)begin
                if(!dut.u_seq.slot_four || !dut.u_seq.use_pair || ntx+15>=te[itx] ||
                   !dut.u_seq.u_engine.core.wide || dut.u_seq.u_engine.core.state!=3)
                    fail("V28 invalid plane beat");
                if(dut.u_seq.u_engine.s_hi!==tx[ntx+1] || dut.u_seq.u_engine.s_upper!=={tx[ntx+3],tx[ntx+2]})
                    fail("V28 input channel zero");
                for(plane_word=0;plane_word<12;plane_word=plane_word+1)
                    if(dut.u_seq.u_engine.s_extra[32*plane_word+:32]!==tx[ntx+4+plane_word])
                        fail("V28 input channel 1/2/3");
                if(previous_plane!=itx)plane_packets=plane_packets+1;
                previous_plane=itx;plane_beats=plane_beats+1;ntx=ntx+15;
            end else if(dut.u_seq.slot_planes!==0)fail("V28 unknown plane width");
            else if(dut.u_seq.slot_eight===1)begin
                if(!dut.u_seq.slot_four || !dut.u_seq.use_pair || ntx+7>=te[itx] ||
                  !dut.u_seq.u_engine.core.direct || {dut.u_seq.slot_extra[127:0],dut.u_seq.slot_upper,
                  dut.u_seq.slot_hi}!=={tx[ntx+7],tx[ntx+6],tx[ntx+5],tx[ntx+4],tx[ntx+3],tx[ntx+2],tx[ntx+1]})
                    fail("V28 direct DW payload");
                ntx=ntx+7;octets_in=octets_in+1;
            end else if(dut.u_seq.slot_eight!==0)fail("V28 input width");
            else if(dut.u_seq.slot_four===1)begin
                if(!dut.u_seq.use_pair || ntx+3>=te[itx] || dut.u_seq.u_engine.s_hi!==tx[ntx+1] ||
                    dut.u_seq.u_engine.s_upper!=={tx[ntx+3],tx[ntx+2]}) fail("W16 extra TX lanes");
                if(!(dut.u_seq.stem_packet || dut.u_seq.classifier || dut.u_seq.u_engine.bypass.feed ||
                     (dut.u_seq.u_engine.core.wide && dut.u_seq.u_engine.core.configuration)))
                    fail("V28 非法四字传输");
                if(previous_four!=itx) four_packets=four_packets+1;
                previous_four=itx;
                four_beats=four_beats+1;
                ntx=ntx+3;
            end else if(dut.u_seq.slot_four!==0)fail("W16 unknown transfer width");
            else if(dut.u_seq.use_pair)begin
                if(ntx+1>=te[itx] || dut.u_seq.u_engine.s_hi!==tx[ntx+1]) fail("TX upper lane");
                ntx=ntx+1;
            end
            ntx=ntx+1;
            if(dut.u_seq.u_engine.s_last)begin ntx=ntx+skip_w;itx=itx+1;end
        end
        if(dut.u_seq.u_engine.m_valid && dut.u_seq.u_engine.m_ready) begin
            if(nrx>=N_RX || irx>=387 || dut.u_seq.u_engine.m_data!==rx[nrx] ||
                dut.u_seq.u_engine.m_keep!==4'hf || dut.u_seq.u_engine.m_last!==(re[irx]==nrx+(dut.u_seq.u_engine.m_eight ? 8 : dut.u_seq.u_engine.m_four ? 4 : dut.u_seq.u_engine.m_pair ? 2 : 1))) begin
                $display("RX pkt=%0d word=%0d got=%h expect=%h last=%b end=%0d",irx,nrx,dut.u_seq.u_engine.m_data,rx[nrx],dut.u_seq.u_engine.m_last,re[irx]);
                fail("RX");
            end
            if(dut.u_seq.u_engine.m_eight===1)begin
                if(dut.u_seq.u_engine.m_pair!==1 || dut.u_seq.u_engine.m_four!==1 || nrx+8>re[irx] ||
                   {dut.u_seq.u_engine.m_ext,dut.u_seq.u_engine.m_upper,dut.u_seq.u_engine.m_hi}!==
                   {rx[nrx+7],rx[nrx+6],rx[nrx+5],rx[nrx+4],rx[nrx+3],rx[nrx+2],rx[nrx+1]})begin
                    $display("V28 RX8 pkt=%0d rx=%0d data=%h ref=%h",irx,nrx,dut.u_seq.u_engine.m_ext,{rx[nrx+7],rx[nrx+6],rx[nrx+5],rx[nrx+4]});
                    fail("V28 RX8");
                end
                octets_out=octets_out+1;
                if(dut.u_seq.u_engine.m_last)octet_packets=octet_packets+1;
                nrx=nrx+8;
            end else if(dut.u_seq.u_engine.m_eight!==0)fail("V28 RX8 marker");
            else if(dut.u_seq.u_engine.m_four===1)begin
                if(dut.u_seq.u_engine.m_pair!==1 || nrx+4>re[irx] ||
                   {dut.u_seq.u_engine.m_upper,dut.u_seq.u_engine.m_hi}!=={rx[nrx+3],rx[nrx+2],rx[nrx+1]})
                    fail("V28 RX quad lanes");
                quad_beats=quad_beats+1;
                if(dut.u_seq.u_engine.m_last)quad_packets=quad_packets+1;
                nrx=nrx+4;
            end else if(dut.u_seq.u_engine.m_four!==0) fail("V28 RX quad marker");
            else if(dut.u_seq.u_engine.m_pair===1)begin
                if(nrx+1>=N_RX || nrx+2>re[irx] || dut.u_seq.u_engine.m_hi!==rx[nrx+1])begin
                    $display("RX high pkt=%0d word=%0d got=%h expect=%h",irx,nrx+1,dut.u_seq.u_engine.m_hi,rx[nrx+1]);
                    fail("RX high word");
                end
                dual_beats=dual_beats+1;
                if(dut.u_seq.u_engine.m_last)dual_packets=dual_packets+1;
                nrx=nrx+2;
            end else if(dut.u_seq.u_engine.m_pair===0)nrx=nrx+1;
            else fail("RX unknown width");
            if(dut.u_seq.u_engine.m_last) begin
                irx=irx+1;
                if(irx==1 || irx==36 || irx==37 || irx==51 || irx%32==0 || irx==387) $display("PROGRESS packets=%0d clocks=%0d tx=%0d rx=%0d",irx,count,ntx,nrx);
            end
        end
    end

    // The sequencer changes packet_count only after the write has drained.
    // Sample after NBA updates and before the next rising edge. The frame
    // finalization cycle is accounted for separately by the Python report.
    always @(negedge aclk) if(aresetn && allowed && node_index<N_NODES) begin
        if(dut.packet_count===node_end[node_index]) begin
            if(itx!=dut.packet_count || irx!=dut.packet_count) fail("node framing");
            if(dut.read_words!==dr || dut.write_words!==dw) fail("node DDR word counters");
            if((ar!=r && !dut.u_seq.use_cache) || aw!=w || w!=b) fail("outstanding at node commit");
            $display("NODE index=%0d packets=%0d cycles=%0d run=%0d stall=%0d tx=%0d rx=%0d read_words=%0d write_words=%0d read_cmds=%0d write_cmds=%0d AR=%0d AW=%0d read_beats=%0d write_beats=%0d write_bytes=%0d ar_wait=%0d r_wait=%0d aw_wait=%0d w_wait=%0d b_wait=%0d src_wait=%0d dst_wait=%0d",
                node_index,dut.packet_count,dut.cycles,dut.run_cycles,dut.stall_cycles,ntx,nrx,dr,dw,read_cmds,write_cmds,ar,aw,rb,write_beats,wb,
                ar_wait,r_wait,aw_wait,w_wait,b_wait,src_wait,dst_wait);
            node_index=node_index+1;
            if(dut.packet_count==24 && $test$plusargs("FRONT"))begin
                if(nrx!=131072 || stripe_total!=32768 || (!packed_mode && (raw_words!=22500 || gray_words!=65536)))
                    fail("V28 first layer coverage");
                $display("PASS V28_FRONT 24 packets raw_words=%0d gray_pixels=%0d",raw_words,gray_words);
                $finish;
            end
        end
    end
    task automatic wr(input [11:0] off,input [31:0] val);
      begin
        @(negedge aclk);
        s_axi_awaddr=off; s_axi_wdata=val; s_axi_awvalid=1; s_axi_wvalid=1; s_axi_wstrb=15; s_axi_bready=1;
        @(posedge aclk);
        if(!s_axi_awready || !s_axi_wready) fail("Lite write not ready");
        @(negedge aclk); s_axi_awvalid=0; s_axi_wvalid=0;
        do @(posedge aclk); while(!s_axi_bvalid);
        if(s_axi_bresp!==0) fail("Lite BRESP");
      end
    endtask
    reg [31:0] value,cycles,runs,stalls;
    task automatic rd(input [11:0] off,input [31:0] expected);
      begin
        @(negedge aclk); s_axi_araddr=off; s_axi_arvalid=1; s_axi_rready=1;
        @(posedge aclk); if(!s_axi_arready) fail("Lite read not ready");
        @(negedge aclk); s_axi_arvalid=0;
        do @(posedge aclk); while(!s_axi_rvalid);
        value=s_axi_rdata;
        if(s_axi_rresp!==0 || ^value===1'bx || (expected!==32'hxxxxxxxx && value!==expected)) begin
            $display("Read offset=%h got=%h expected=%h",off,value,expected);
            fail("Lite read");
        end
      end
    endtask
    initial begin
        for(i=0;i<1048576;i=i+1) mem[i]=0;
        $readmemh("boot.hex",mem,0,N_BOOT-1);
        packed_mode=$test$plusargs("PACKED");
        expected_ddr=packed_mode?N_DDR_READ:678172;
        expected_four=packed_mode?59268:42629;
        // 清除旧输入，确保任何改走旧地址的错误都不能借用冻结的完整帧。
        if(!packed_mode)begin
            for(i=0;i<'h41000/8;i=i+1) mem[i]=64'hbad0bad0bad0bad0;
            $readmemh("raw300.hex",mem,0,11249);
        end
        $readmemh("tx.hex",golden); $readmemh("rx.hex",rx); $readmemh("scores.hex",scores);
        $readmemh("tx_end.hex",te); $readmemh("rx_end.hex",re);
        $readmemh("node_end.hex",node_end);
        remap();
        repeat(5) @(posedge aclk); @(negedge aclk); aresetn=1;
        rd('h30,32'h00283715);
        wr(8,BASE+4); wr(12,'h800000); wr(0,'h101);
        repeat(10) @(posedge aclk); rd(4,6); rd('h10,1);
        if(ar || aw || ntx || nrx) fail("invalid command touched DDR/engine");
        $display("PROGRESS rejected misaligned arena without transactions");
        wait(dut.u_seq.ram_initialized===1);
        allowed=1;
        wr(8,BASE); wr(0,packed_mode ? 1 : 'h101);
        wait(dut.done===1'b1); repeat(3) @(posedge aclk);
        if($test$plusargs("FAULT")) forever @(posedge aclk);
        if(dut.error_code!==0) fail("hardware reported fault");
        if(node_index!==N_NODES) fail("missing node events");
        rd(4,2); rd('h10,0); rd('h14,387); rd('h18,'x); cycles=value;
        rd('h38,prep_count);
        if(stripe_total!=32768 || (packed_mode ? prep_count!=0 : prep_count<=0 || prep_count>=cycles))
            fail("V28 timing split");
        $display("V28_SPLIT resize=%0d network=%0d windows=%0d",prep_count,cycles-prep_count,stripe_total);
        rd('h1c,expected_ddr); rd('h20,N_DDR_WRITE);
        rd('h24,'x); runs=value; rd('h28,'x); stalls=value; rd('h2c,2); rd('h34,2);
        if(write_beats!=5 || aw!=5 || ar!=r || aw!=w || w!=b || dr!=expected_ddr || dw!=N_DDR_WRITE || wb!=4*dw) fail("DDR counters");
        $display("V28_RESIZE raw_words=%0d gray_pixels=%0d",raw_words,gray_words);
        if((!packed_mode && (raw_words!=22500 || gray_words!=65536)) ||
           (packed_mode && (raw_words || gray_words)))fail("V28 input mode");
        $display("V28_FOUR packets=%0d beats=%0d",four_packets,four_beats);
        if(four_packets!=(packed_mode?358:355) || four_beats!=expected_four)fail("V28 four-word coverage");
        $display("V28_PLANES packets=%0d beats=%0d words=%0d",plane_packets,plane_beats,plane_beats*16);
        if(plane_packets!=53 || plane_beats!=58784)fail("V28 plane coverage");
        $display("V28_DUAL packets=%0d beats=%0d",dual_packets,dual_beats);
        if(dual_packets!=0 || dual_beats!=0)fail("unexpected narrow output");
        $display("V28_EIGHT packets=%0d beats=%0d direct_in=%0d tiles=%0d",octet_packets,octets_out,octets_in,tiles);
        if(octet_packets!=306 || octets_out!=100288 || octets_in!=16384 || tiles!=59936)fail("V28 octet coverage");
        $display("V28_QUAD packets=%0d beats=%0d",quad_packets,quad_beats);
        if(quad_packets!=79 || quad_beats!=89600)fail("V28 quad coverage");
        $display("V28_FORWARD words=%0d",nb);
        if(nb!=70656)fail("bypass coverage");
        if(ntx!=STREAM_WORDS || nrx!=N_RX || itx!=387 || irx!=387) fail("stream counts");
        for(i=0;i<20;i=i+1) begin
            value=mem['h41000/8+(i>>1)][(i%2)*32+:32];
            $display("SCORE word=%0d val=%h expected=%h",i,value,scores[i]);
            if(value!==scores[i]) fail("score");
        end
        $display("COUNTERS cycles=%0d run=%0d stall=%0d read_words=%0d write_words=%0d AR=%0d AW=%0d read_beats=%0d write_bytes=%0d",cycles,runs,stalls,dr,dw,ar,aw,rb,wb);
        $display("TRAFFIC read_cmds=%0d write_cmds=%0d write_beats=%0d ar_wait=%0d r_wait=%0d aw_wait=%0d w_wait=%0d b_wait=%0d src_wait=%0d dst_wait=%0d",
            read_cmds,write_cmds,write_beats,ar_wait,r_wait,aw_wait,w_wait,b_wait,src_wait,dst_wait);
        $display("OVERLAP rd9_and_load=%0d groups=%0d pw_words=%0d no_valid=%0d",b_overlap,b_group_count,b_weight_words,b_stalled);
        if(b_overlap==0 || b_group_count!=2694 || b_weight_words!=570144)fail("wrong B loader counts");
        $display("V28_PREFETCH rows=%0d retired=%0d next_packet=%0d",wr_rows,wretired,wpkt);
        if(wr_rows!=12890 || wretired!=2694 || wpkt!=385 || windex!=0)fail("V28 PW coverage");
        $display("PASS V28_SYSTEM 387 packets TX=%0d RX=%0d output_bytes=80",ntx,nrx);
        $finish;
    end
endmodule
