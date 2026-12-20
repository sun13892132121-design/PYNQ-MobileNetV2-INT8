`timescale 1ns/1ps
module tb_requantize;
  reg clk = 0;
  reg resetn, in_valid, clip8;
  reg signed [31:0] acc;
  reg [31:0] multiplier;
  reg [5:0] shift;
  wire out_valid;
  wire signed [31:0] result;
  requantize dut(.*);

  // One file row per rising edge, only inputs and same-sample golden data.
  // A separate scoreboard tracks valid, reset and all eight pipeline stages.
  reg [168:0] vectors [0:199999];
  reg [63:0] ref_product, prod_delay [0:3];
  reg [31:0] ref_result, result_delay [0:7];
  reg [7:0] valid_delay = 0;
  integer launch [0:7];
  integer fd, n, i, j;
  integer accepted=0, products=0, checked=0, streak=0, longest=0;
  initial begin
    fd=$fopen("count.txt","r");
    if(!fd) $fatal(1,"missing count");
    if($fscanf(fd,"%d",n)!=1 || n<20 || n>200000) $fatal(1,"bad count");
    $fclose(fd);
    $readmemh("samples.mem",vectors,0,n-1);
    for(i=0;i<n;i=i+1)begin
      {resetn,in_valid,clip8,shift,acc,multiplier,ref_product,ref_result}=vectors[i];
      if((^vectors[i])===1'bx) $fatal(1,"bad vector at %0d",i);
      #5 clk=1;
      if(!resetn) valid_delay=0;
      else begin
        valid_delay={valid_delay[6:0],in_valid};
        if(in_valid) accepted=accepted+1;
      end
      for(j=7;j>0;j=j-1)begin
        launch[j]=launch[j-1];
        result_delay[j]=result_delay[j-1];
      end
      for(j=3;j>0;j=j-1)prod_delay[j]=prod_delay[j-1];
      launch[0]=i;
      result_delay[0]=ref_result;
      prod_delay[0]=ref_product;
      #1; // observe registered values after nonblocking assignments
      if(!resetn && result!==32'd0) $fatal(1,"reset result at %0d",i);
      if(out_valid!==valid_delay[7])
        $fatal(1,"valid cycle=%0d expected=%b got=%b",i,valid_delay[7],out_valid);
      if(valid_delay[3])begin
        if(dut.p!==prod_delay[3]) $fatal(1,"product sample=%0d expected=%h got=%h",i-3,prod_delay[3],dut.p);
        products=products+1;
      end
      if(out_valid)begin
        if(i-launch[7]!=7 || result!==result_delay[7])
          $fatal(1,"result sample=%0d output=%0d expected=%h got=%h",launch[7],i,result_delay[7],result);
        checked=checked+1;
        streak=streak+1;
        if(streak>longest)longest=streak;
        if(checked==1)$display("FIRST launch=%0d output=%0d observed_after_NBA=1",launch[7],i);
      end else streak=0;
      #4 clk=0;
    end
    if(valid_delay!==0 || checked==0 || longest<32768) $fatal(1,"incomplete stream");
    $display("RQ_PASS cycles=%0d accepted=%0d products=%0d checked=%0d flushed=%0d max_burst=%0d",n,accepted,products,checked,accepted-checked,longest);
    $finish;
  end
endmodule
