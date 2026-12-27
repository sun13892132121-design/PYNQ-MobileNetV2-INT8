`timescale 1ns/1ps
// Four signed lanes. Issue A and B, then a third generic scaling only if required.
// The shared requantize pipeline has a fixed latency of eight edges.
// Input throttling inserts an empty pair or triple. In-flight work drains
// into the wrapper's reserved FIFO even when the output is backpressured.
module add_pipeline(
 input wire clk,enable,room,fixed_q14,output wire [31:0] q14_packed,
 input wire [14:0] nwords,
 output wire rd,output wire [14:0] addr,input wire [31:0] data,
 output wire issue,output wire [127:0] acc,output wire [1:0] coeff,
 input wire [127:0] result,output wire final_valid
);
 reg [1:0] phase;
 reg [14:0] ptr;
 reg [19:0] valid;
 // Isolate BRAM bank select from the requantization DSP. Retiming both
 // the data and its issue tag leaves II and all arithmetic unchanged.
 reg requested,issued_q;
 (* DONT_TOUCH="true" *) reg [31:0] data_q;
 always @(posedge clk)data_q<=data;
 reg [127:0] a, sum;
 wire take=enable && phase==0 && room && ptr<nwords;
 // requested tags B's address while valid[0] follows A's extra RAM stage.
 // bit 0 is the valid tag for A at the requantizer input, bit 1 for B,
 // bit 11 for the final scaling (the sum has been registered at bit 9).
 assign rd=take || (enable && requested);
 assign addr=requested?ptr+nwords:ptr;
 // At II=2 bit 11 can coincide with B. Never feed an old sum in that slot.
 wire rescale=!fixed_q14 && valid[11];
 assign issue=enable && (valid[0]||valid[1]||rescale);
 assign coeff=rescale?2:valid[1]?1:0;
 assign final_valid=fixed_q14?valid[12]:valid[19];
 always @(posedge clk)begin
  if(!enable)begin ptr<=0;phase<=0;valid<=0;requested<=0;issued_q<=0;end
  else begin
   phase<=(phase==(fixed_q14?1:2))?0:phase+1;
   requested<=take;issued_q<=requested;valid<={valid[18:0],issued_q};
   if(requested)ptr<=ptr+1;
  end
 end
 genvar k;
 generate for(k=0;k<4;k=k+1)begin:lanes
  // valid[9] captures the 32-bit sum. The next two stages round and clip.
  add_q14_lane u_q14(.clk(clk),.valid(fixed_q14&&valid[10]),.x(sum[32*k+:32]),
                     .y(q14_packed[8*k+:8]));
  assign acc[32*k+:32]=rescale?sum[32*k+:32]:{{24{data_q[8*k+7]}},data_q[8*k+:8]};
  always @(posedge clk)begin
   if(valid[8])a[32*k+:32]<=result[32*k+:32];
   if(valid[9])sum[32*k+:32]<=a[32*k+:32]+result[32*k+:32];
  end
 end endgenerate
endmodule

// Equivalent to requantize(multiplier=1, shift=14, clip8=1), including
// INT32_MIN, both tie directions and the symmetric saturation at +/-127.
module add_q14_lane(input wire clk,valid,input wire signed [31:0] x,
                    output reg signed [7:0] y);
 wire signed [18:0] floor_value={x[31],x[31:14]};
 // For a negative exact half keep floor(x/2^14). Every other half rounds up.
 wire bump=x[13] && (!x[31] || (|x[12:0]));
 reg signed [18:0] rounded;
 always @(posedge clk)begin
  if(valid)rounded<=floor_value+$signed({18'b0,bump});
  if(rounded>19'sd127)y<=8'sd127;
  else if(rounded< -19'sd127)y<= -8'sd127;
  else y<=rounded[7:0];
 end
endmodule
