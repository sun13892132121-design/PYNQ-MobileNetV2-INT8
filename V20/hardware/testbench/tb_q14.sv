`timescale 1ns/1ps
module tb_q14;
    reg clk=0,resetn=0,valid=0;
    reg signed [31:0] x;
    wire signed [7:0] clipped;
    wire signed [31:0] original;
    wire out_valid;
    always #4 clk=~clk;
    add_q14_lane fast(.clk(clk),.valid(valid),.x(x),.y(clipped));
    requantize ref_scale(.clk(clk),.resetn(resetn),.in_valid(valid),.acc(x),
         .multiplier(32'd1),.shift(6'd14),.clip8(1'b1),.out_valid(out_valid),.result(original));
    reg [7:0] exists=0;
    reg signed [31:0] arg[0:7];
    reg signed [7:0] aligned[0:5];
    integer i,j,q,submitted=0,checked=0;
    reg [31:0] random_value=32'h14429130;
    always @(posedge clk)begin
        exists<={exists[6:0],valid};arg[0]<=x;aligned[0]<=clipped;
        for(i=1;i<8;i=i+1)arg[i]<=arg[i-1];
        for(i=1;i<6;i=i+1)aligned[i]<=aligned[i-1];
        if(resetn && exists[7]!==out_valid)$fatal(1,"valid phase");
        if(out_valid)begin
            if(^original===1'bx || original!=={{24{aligned[5][7]}},aligned[5]})begin
                $display("FAIL x=%0d generic=%0d fast=%0d",arg[7],original,aligned[5]);
                $fatal(1);
            end
            checked=checked+1;
        end
    end
    task automatic send(input [31:0] sample);
        begin
            if(submitted%17==5)begin valid=0;@(negedge clk);end
            x=sample;valid=1;submitted=submitted+1;@(negedge clk);
        end
    endtask
    initial begin
        repeat(5) @(negedge clk);resetn=1;
        send(32'h8000_0000);send(32'h7fff_ffff);
        // Every unclipped interval, both saturation edges and every tie sign.
        for(q=-130;q<=130;q=q+1)begin
            send(q*16384);send(q*16384+1);send(q*16384+8191);
            send(q*16384+8192);send(q*16384+8193);send(q*16384+16383);
        end
        // Every low residue for separately signed samples around zero.
        for(j=0;j<16384;j=j+1)begin send(j);send(j-16384);end
        for(j=0;j<65536;j=j+1)begin
            random_value=random_value^(random_value<<13);
            random_value=random_value^(random_value>>17);
            random_value=random_value^(random_value<<5);
            send(random_value);
        end
        valid=0;repeat(12)@(negedge clk);
        if(checked!=submitted || checked!=99872)$fatal(1,"test count");
        $display("PASS V20_U_Q14 cases=%0d",checked);
        $finish;
    end
endmodule
