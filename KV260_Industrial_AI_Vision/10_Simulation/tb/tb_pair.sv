`timescale 1ns/1ps
// K16 独立乘法对。每拍驱动下一拍使用的系数，并验证上一拍提交的激活。
// 在下降沿切换输入和比较输出，避免与被测触发器在上升沿竞争。
module tb_pair;
    reg clk=0, valid=0, stem_en=0;
    reg signed [7:0] pixel=0, weight_lo=0, weight_hi=0;
    wire signed [15:0] prod_lo,prod_hi;
    always #5 clk = ~clk;
    v21_kernel_pair dut(.clk(clk), .valid(valid), .stem_en(stem_en), .pixel(pixel),
                        .weight_lo(weight_lo), .weight_hi(weight_hi),
                        .prod_lo(prod_lo), .prod_hi(prod_hi));

    integer total=0, dw=0, hold=0, stem=0, pairs=0;
    integer q0lo=0,q0hi=0,q1lo=0,q1hi=0;
    reg check0=0,check1=0;
    task automatic step(input integer lo, input integer hi, input integer x,
                        input bit enable, input bit first_layer);
        integer old_lo, old_hi;
        begin
            @(negedge clk);
            if (check1) begin
                if ($signed(prod_lo)!==q1lo[15:0] || $signed(prod_hi)!==q1hi[15:0]) begin
                    $display("FAIL V21_PAIR t=%t got=%0d/%0d want=%0d/%0d",$time,prod_lo,prod_hi,q1lo,q1hi);
                    $fatal(1);
                end
                total=total+1;
            end
            q1lo=q0lo; q1hi=q0hi; check1=check0;
            // 无符号拼接极易掩盖负数。先提升到 32 位有符号整数形成独立参考。
            old_lo=$signed(weight_lo); old_hi=$signed(weight_hi);
            if (enable) begin
                q0lo=first_layer ? old_lo*x : 0;
                q0hi=first_layer ? old_hi*x : 0;
                check0=1;
                if (first_layer) stem=stem+1; else dw=dw+1;
            end else if(check0) hold=hold+1;
            valid=enable; stem_en=first_layer;
            weight_lo=lo[7:0]; weight_hi=hi[7:0]; pixel=x[7:0];
        end
    endtask

    integer a,b,i,xsample;
    reg [31:0] rnd=32'h5c91_0ef2;
    initial begin
        repeat(3) @(negedge clk);
        for(a=-128; a<128; a=a+1) begin
            for(b=-128; b<128; b=b+1) begin
                step(a,b,127,0,0); // 系数预装
                step(a,b,-128,1,1);
                step(a,b,-127,1,1);
                step(a,b,-1,1,1);
                step(a,b,0,1,1);
                step(a,b,1,1,1);
                step(a,b,126,1,1);
                step(a,b,127,1,1);
                rnd={rnd[30:0],rnd[31]^rnd[21]^rnd[1]^rnd[0]};
                xsample=$signed(rnd[23:16]);
                step(a,b,xsample,1,1);
                step(a,b,-128,1,0); // DW 不使用首层特有的乘法支路
                pairs=pairs+1;
            end
        end
        // 同一拍系数变化、valid 停顿、最负像素及模式切换。
        for(i=0; i<65536; i=i+1) begin
            rnd={rnd[30:0],rnd[31]^rnd[21]^rnd[1]^rnd[0]};
            xsample=$signed(rnd[23:16]);
            step(rnd[7:0],rnd[15:8],xsample,rnd[26]|rnd[29],rnd[25]);
        end
        step(0,0,0,0,0); step(0,0,0,0,0);
        if (pairs!=65536 || total!=(stem+dw+hold-2) || stem<524288 || dw<65536 || hold<65535)
            $fatal(1,"V21_PAIR coverage");
        $display("PASS V21_PAIR weights=%0d checks=%0d stem=%0d dw=%0d bubbles=%0d",pairs,total,stem,dw,hold-2);
        $finish;
    end
endmodule
