`timescale 1ns/1ps
// 真实整网向量、下游背压、上游间断及AXI-Lite地址/数据分离测试。
module tb_cnn_top;
reg aclk=0;always #5 aclk=~aclk;
reg aresetn=0;
reg[5:0]s_axi_awaddr=0,s_axi_araddr=0;
reg s_axi_awvalid=0,s_axi_wvalid=0,s_axi_bready=0,s_axi_arvalid=0,s_axi_rready=0;
reg[31:0]s_axi_wdata=0;reg[3:0]s_axi_wstrb=15;
wire s_axi_awready,s_axi_wready,s_axi_bvalid,s_axi_arready,s_axi_rvalid;
wire[1:0]s_axi_bresp,s_axi_rresp;wire[31:0]s_axi_rdata;
reg[31:0]s_axis_tdata=0;reg[3:0]s_axis_tkeep=15;reg s_axis_tlast=0,s_axis_tvalid=0;
wire s_axis_tready;wire[31:0]m_axis_tdata;wire[3:0]m_axis_tkeep;
wire m_axis_tlast,m_axis_tvalid;reg m_axis_tready=0;
cnn_top dut(.*);
reg[31:0]tx[0:50000],expected[0:1400000],rx[0:1400000],chained[0:32767];
integer fd,njobs,job,l,dbg,ntx,nrx,chain,ret,i,c,yy,xx,h,w,co,addr,wi,received,cycle=0;
integer watchdog=0;reg running=0;reg[31:0]read_value,held_data;reg held_last,was_blocked=0;
string txfile,rxfile,jobsfile;
always @(posedge aclk)begin
 cycle<=cycle+1;
 if(aresetn)begin
  if(was_blocked && (!m_axis_tvalid||m_axis_tdata!==held_data||m_axis_tlast!==held_last))$fatal(1,"AXIS changed under backpressure");
  was_blocked<=m_axis_tvalid&&!m_axis_tready;held_data<=m_axis_tdata;held_last<=m_axis_tlast;
  if(dut.u_engine.used>64)$fatal(1,"FIFO overflow");
  if(dut.u_engine.mid_store && m_axis_tvalid)$fatal(1,"PW value leaked to DMA");
  if(running)begin
   watchdog<=watchdog+1;
   if(watchdog>50000000)$fatal(1,"Timeout job=%0d state=%0d rx=%0d",job,dut.u_engine.state,received);
   if(m_axis_tvalid&&m_axis_tready)begin
    if(received>=nrx)$fatal(1,"Excess output");
    if(m_axis_tdata!==expected[received])$fatal(1,"Mismatch job=%0d layer=%0d debug=%0d word=%0d got=%08x expected=%08x",job,l,dbg,received,m_axis_tdata,expected[received]);
    if(m_axis_tkeep!==15||m_axis_tlast!==(received==nrx-1))$fatal(1,"KEEP/TLAST error");
    rx[received]=m_axis_tdata;received=received+1;
   end
  end
 end
end
always @(negedge aclk)m_axis_tready=(cycle%401>=112)&&(cycle%17!=0&&cycle%17!=1&&cycle%17!=2);
task write_reg(input[5:0]a,input[31:0]v);
 begin
  @(negedge aclk);s_axi_awaddr=a;s_axi_awvalid=1;
  do @(posedge aclk);while(!s_axi_awready);
  @(negedge aclk);s_axi_awvalid=0;
  repeat(2)@(negedge aclk);
  s_axi_wdata=v;s_axi_wvalid=1;
  do @(posedge aclk);while(!s_axi_wready);
  @(negedge aclk);s_axi_wvalid=0;s_axi_bready=1;
  do @(posedge aclk);while(!s_axi_bvalid);
  if(s_axi_bresp!=0)$fatal(1,"AXIL write response");
  @(negedge aclk);s_axi_bready=0;
 end
endtask
task read_reg(input[5:0]a,output[31:0]v);
 begin
  @(negedge aclk);s_axi_araddr=a;s_axi_arvalid=1;
  do @(posedge aclk);while(!s_axi_arready);
  @(negedge aclk);s_axi_arvalid=0;s_axi_rready=1;
  do @(posedge aclk);while(!s_axi_rvalid);
  v=s_axi_rdata;
  @(negedge aclk);s_axi_rready=0;
 end
endtask
initial begin
 repeat(10)@(negedge aclk);aresetn=1;
 read_reg(48,read_value);if(read_value!==32'hf0013)$fatal(1,"Version mismatch");
 if(!$value$plusargs("JOBS_FILE=%s",jobsfile))jobsfile="active_jobs.txt";
 fd=$fopen(jobsfile,"r");if(!fd)$fatal(1,"jobs file missing");
 ret=$fscanf(fd,"%d\n",njobs);
 for(job=0;job<njobs;job=job+1)begin
  ret=$fscanf(fd,"%d %d %d %d %d %s %s\n",l,dbg,ntx,nrx,chain,txfile,rxfile);
  if(ret!=7)$fatal(1,"bad job line");
  $readmemh(txfile,tx,0,ntx-1);$readmemh(rxfile,expected,0,nrx-1);
  if(chain)begin
   if(l<5)begin
    case(l)1:begin h=128;co=8;end 2:begin h=64;co=16;end 3:begin h=32;co=32;end 4:begin h=32;co=64;end endcase
    w=h;
    for(c=0;c<co;c=c+1)for(yy=0;yy<h;yy=yy+1)for(xx=0;xx<w;xx=xx+1)begin
     addr=(c*h+yy)*w+xx;wi=((c/4)*h+yy)*w+xx;
     chained[addr/4][8*(addr%4)+:8]=rx[wi][8*(c%4)+:8];
    end
    for(i=0;i<co*h*w/4;i=i+1)begin
     if(tx[i+2]!==chained[i])$fatal(1,"HW chaining differs from golden input");
     tx[i+2]=chained[i];
    end
   end else for(i=0;i<64;i=i+1)begin if(tx[i+2]!==rx[i])$fatal(1,"GAP chain mismatch");tx[i+2]=rx[i];end
  end
  write_reg(0,1);write_reg(0,2);
  received=0;watchdog=0;running=1;
  $display("START job=%0d layer=%0d debug=%0d tx=%0d rx=%0d",job,l,dbg,ntx,nrx);
  for(i=0;i<ntx;i=i+1)begin
   @(negedge aclk);s_axis_tdata=tx[i];s_axis_tvalid=1;s_axis_tlast=(i==ntx-1 && !(dbg!=0 && ntx==16) && !(dbg==20 && ntx==53));
   do @(posedge aclk);while(!s_axis_tready);
   @(negedge aclk);s_axis_tvalid=0;s_axis_tlast=0;
   if(i%19==0)repeat(2)@(negedge aclk);
  end
  wait(received==nrx);repeat(8)@(negedge aclk);running=0;
  read_reg(4,read_value);if(read_value[10]!==(dbg!=0)||read_value[9]!==1||read_value[8]!==0)$fatal(1,"bad completion status %x",read_value);
  read_reg(40,read_value);if(read_value!==dbg)$fatal(1,"unexpected error code %x",read_value);
  read_reg(28,read_value);if(read_value!=ntx)$fatal(1,"rx counter");
  read_reg(32,read_value);if(read_value!=nrx)$fatal(1,"tx counter");
  read_reg(12,read_value);$display("RUN job=%0d cycles=%0d",job,read_value);
  read_reg(8,read_value);$display("PASS job=%0d layer=%0d debug=%0d words=%0d core_cycles=%0d",job,l,dbg,nrx,read_value);
 end
 $display("ALL_INTEGER_GOLDEN_TESTS_PASS jobs=%0d",njobs);$finish;
end
initial begin repeat(500000000) @(posedge aclk);$fatal(1,"global watchdog");end
endmodule

