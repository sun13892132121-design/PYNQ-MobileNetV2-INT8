`timescale 1ns/1ps
// Four signed lanes. Issue A, B, then the final scaling of an older sum.
// The shared requantize pipeline has a fixed latency of eight edges.
// Input throttling inserts a whole empty triple. In-flight work drains
// into the wrapper's reserved FIFO even when the output is backpressured.
module add_pipeline(
 input wire clk,enable,room,
 input wire [14:0] nwords,
 output wire rd,output wire [14:0] addr,input wire [31:0] data,
 output wire issue,output wire [127:0] acc,output wire [1:0] coeff,
 input wire [127:0] result,output wire final_valid
);
 reg [1:0] phase;
 reg [14:0] ptr;
 reg [19:0] valid;
 reg requested;
 reg [127:0] a, sum;
 wire take=enable && phase==0 && room && ptr<nwords;
 // requested tags B's address while valid[0] follows A's extra RAM stage.
 // bit 0 is the valid tag for A at the requantizer input, bit 1 for B,
 // bit 11 for the final scaling (the sum has been registered at bit 9).
 assign rd=take || (enable && requested);
 assign addr=requested?ptr+nwords:ptr;
 assign issue=enable && (valid[0]||valid[1]||valid[11]);
 assign coeff=valid[11]?2:valid[1]?1:0;
 assign final_valid=valid[19];
 always @(posedge clk)begin
  if(!enable)begin ptr<=0;phase<=0;valid<=0;requested<=0;end
  else begin
   phase<=(phase==2)?0:phase+1;
   requested<=take;valid<={valid[18:0],requested};
   if(requested)ptr<=ptr+1;
  end
 end
 genvar k;
 generate for(k=0;k<4;k=k+1)begin:lanes
  assign acc[32*k+:32]=valid[11]?sum[32*k+:32]:{{24{data[8*k+7]}},data[8*k+:8]};
  always @(posedge clk)begin
   if(valid[8])a[32*k+:32]<=result[32*k+:32];
   if(valid[9])sum[32*k+:32]<=a[32*k+:32]+result[32*k+:32];
  end
 end endgenerate
endmodule
