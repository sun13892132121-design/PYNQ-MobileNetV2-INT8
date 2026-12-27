`timescale 1ns/1ps
// W16 新增 128 位内部握手的主动错误注入。仅使用人工包头和零值激活。
// 预期错误码 24 稳定留存到软复位。ERROR 会送出带 TLAST 的错误字。接收端反压期间必须保持数据及错误码，不得继续收包。
module tb_width_guard;
  reg clk=0;
  always #5 clk=~clk;
  reg resetn=0, soft_reset=0, arm=0;
  reg valid=0, pair=0, quad=0;
  reg [31:0] data=0;
  wire ready, taken, valid_out, last_out, pair_out;
  wire [31:0] data_out;
  wire [3:0] keep_out;
  wire [31:0] fault, status, num_tx, num_rx;
  integer checks=0, count=0;
  cnn_axis_wrapper dut(
    .clk(clk),.resetn(resetn),.soft_reset(soft_reset),.arm(arm),
    .frame_out_words(16'd64),.s_four(quad),.s_upper(64'b0),.s_data(data),.s_hi(32'b0),
    .s_pair(pair),.take_two(taken),.s_keep(4'hf),.s_last(1'b0),.s_valid(valid),
    .s_ready(ready),.m_valid(valid_out),.m_ready(1'b0),
    .m_last(last_out),.m_data(data_out),.m_keep(keep_out),.m_pair(pair_out),
    .status(status),.error_code(fault),.rx_words(num_rx),.tx_words(num_tx)
  );

  always @(posedge clk) begin
    count=count+1;
    if(count>800) $fatal(1,"timeout width guard");
    if(resetn && !soft_reset && ((status[5:0]!==29 && valid_out!==0) || num_tx!==0))
      $fatal(1,"unexpected output");
  end

  task automatic start_one;
  begin
    soft_reset=1;
    @(negedge clk);
    if(status!==0 || fault!==0 || num_rx!==0) $fatal(1,"did not recover from error");
    soft_reset=0;
    arm=1;
    @(negedge clk);
    arm=0;
    if(ready!==1 || status[5:0]!==1) $fatal(1,"not in HDR");
  end
  endtask

  task automatic beat(input [31:0] x, input p, input q);
  begin
    if(ready!==1) $fatal(1,"refused input at state %0d",status[5:0]);
    data=x; pair=p; quad=q; valid=1;
    @(negedge clk);
    valid=0; data=0; pair=0; quad=0;
  end
  endtask

  // 一个包中有 16 输入通道、4 输出通道，输出大小可选。普通 PW 的内核宽高均为 1。
  task automatic header(input integer op, input integer side_h, input integer side_w);
    integer j;
  begin
    beat(op==10 ? 32'h50414342 : 32'h50414331,0,0);
    beat(op,0,0); beat(4*side_h*side_w,0,0); beat(16,0,0);
    beat(16,0,0); beat(4,0,0);
    beat(side_h,0,0); beat(side_w,0,0); beat(side_h,0,0); beat(side_w,0,0);
    beat(1,0,0); beat(1,0,0);
    for(j=12;j<16;j=j+1) beat(0,0,0);
    @(negedge clk);
    if(ready!==1 || fault!==0 || status[5:0]!==3 || num_rx!==16)
      $fatal(1,"malformed artificial header op=%0d state=%0h error=%0d",op,status,fault);
  end
  endtask

  task automatic detect(input p);
    integer j;
    reg [31:0] before_error;
  begin
    before_error=num_rx;
    beat(0,p,1);
    valid=1;
    for(j=0;j<5;j=j+1) begin
      if(valid_out!==1 || data_out!==32'he00d0018 || last_out!==1 || pair_out!==0 || keep_out!==4'hf)
        $fatal(1,"error marker lost under backpressure");
      if(fault!==24 || status[5:0]!==29 || status[10]!==1 || ready!==0 || num_rx!==before_error+4)
        $fatal(1,"bad fail-stop state=%h error=%0d rx=%0d",status,fault,num_rx);
      @(negedge clk);
    end
    valid=0;
    checks=checks+1;
  end
  endtask

  initial begin
    repeat(5) @(negedge clk);
    resetn=1;
    // 四字拍不允许进入包头，不允许用于非宽 PW，不允许漏置 pair。
    start_one(); detect(1);
    start_one(); header(8,8,8); detect(1);
    start_one(); header(10,8,8); detect(0);
    // 区分输入索引未对齐、通道平面未对齐、以及合法四字后面的错误拍。
    start_one(); header(10,8,8); beat(0,0,0); detect(1);
    start_one(); header(10,8,8); beat(0,1,0); detect(1);
    start_one(); header(10,8,8); beat(0,1,0); beat(0,0,0); detect(1);
    start_one(); header(10,2,4); detect(1);
    start_one(); header(10,8,8); repeat(2) beat(0,1,1);
    if(num_rx!==24 || fault!==0 || status[5:0]!==3) $fatal(1,"aligned four-word beat");
    detect(0);
    start_one();
    if(checks!=8) $fatal(1,"bad coverage");
    $display("PASS V21_WIDTH_GUARD faults=%0d code=24 held_cycles=5 legal_beats=2 recoveries=8",checks);
    $finish;
  end
endmodule
