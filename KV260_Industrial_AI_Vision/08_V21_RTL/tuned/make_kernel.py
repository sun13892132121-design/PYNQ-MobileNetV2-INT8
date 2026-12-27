"""从经过校验的 M16 快照派生 K16，只替换首层中可共享激活的乘法支路。"""
import argparse
import json
from hashlib import sha256
from pathlib import Path
import shutil

SOURCE = Path(__file__).resolve().parent / 'm16'
PARENT = '00ee7b23fcc9a4d9a91c19f2b0a521dba8377f75c3a4e570b065e2a437c3bfbe'
UNIT = r'''// K16：同一输入激活对应两个输出卷积核。在 DSP48E2 输入侧将两个权重打包。
// 一个有效激活为有符号 8 位，两个有符号权重来自相邻输出通道。
// 数学上 packed_w = weight_lo + 65536 * weight_hi。
// low 为负时先做 16 位符号扩展，再让高 9 位减 1，避免拼接后给有符号值多加 65536。
// 系数在激活到达的前一拍装好。首层先写系数，再写偏置和量化参数，提供足够的装载时间。
module v21_kernel_pair(
    input wire clk, valid, stem_en,
    input wire signed [7:0] pixel, weight_lo, weight_hi,
    output reg signed [15:0] prod_lo, prod_hi
);
    wire signed [8:0] upper = $signed({weight_hi[7],weight_hi}) - $signed({8'd0,weight_lo[7]});
    reg signed [24:0] packed_w;
    (* use_dsp="yes" *) reg signed [32:0] product;
    always @(posedge clk) begin
        packed_w <= {upper,{8{weight_lo[7]}},weight_lo};
        // 第 1 拍只做一次有符号 25×8 乘法。DW 模式下这 18 个额外位置的贡献必须为零。
        if (valid) product <= stem_en ? packed_w * pixel : 33'sd0;
        // 第 2 拍恢复低、高乘积。低乘积为负时，它会向高半部借 1，需要补回。
        // 非阻塞赋值让这里读取上一拍 product，和 9 个单乘支路等长，沿用 stv 有效位。
        prod_lo <= product[15:0];
        prod_hi <= product[31:16] + {15'd0,product[15]};
    end
endmodule

'''
SHARED = r''' // 首层位置 9..26 的像素值对所有输出通道相同。按两个通道一组，每个位置只需要两次 DSP 乘法。
 // 在 DW 阶段仅用前 9 个位置，单独的权重和激活不能误用首层共享假设。
 wire signed [15:0] stem_products [0:71];
 genvar pair_pos,pair_lane;
 generate for(pair_pos=9; pair_pos<27; pair_pos=pair_pos+1) begin:stem_shared
   for(pair_lane=0; pair_lane<2; pair_lane=pair_lane+1) begin:lanes
     localparam integer pos=(pair_pos-9)*4+pair_lane*2;
     v21_kernel_pair dual(
       .clk(clk),.valid(active9),.stem_en(stem9),
       .pixel(tap9[pair_pos%9][8*(pair_pos/9)+:8]),
       .weight_lo(kw9[pair_pos][16*pair_lane+:8]),
       .weight_hi(kw9[pair_pos][16*pair_lane+8+:8]),
       .prod_lo(stem_products[pos]),.prod_hi(stem_products[pos+1]));
   end
 end endgenerate
'''
LANES = r'''   if(k9>=9)begin:shared
    assign prod[k9]=stem_products[(k9-9)*4+g9];
   end else begin:single
    // 前 9 个位置在 DW 模式中每个输出通道使用自己的激活，沿用四路独立乘法。
    (* use_dsp="yes" *) reg signed [15:0] product;
    reg signed [15:0] product_q;
    always @(posedge clk)begin
     if(active9)product<=din*coef;
     product_q<=product;
    end
    assign prod[k9]=product_q;
   end
'''


def digest(path):
    return sha256(path.read_bytes()).hexdigest()


def one(source, old, new):
    if source.count(old) != 1:
        raise ValueError('Unexpected source marker ' + old)
    return source.replace(old, new)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--out', type=Path, required=True)
    dest = parser.parse_args().out
    if dest.exists():
        raise ValueError('Use a new path')
    reference = json.loads((SOURCE / 'stats.json').read_bytes())
    rtl = SOURCE / 'rtl'
    if digest(rtl / 'cnn_axis_wrapper.v') != PARENT:
        raise ValueError('Unmatched M16 multiplier control')
    for name, expected in reference['rtl_sha256'].items():
        if digest(rtl / name) != expected:
            raise ValueError('Unmatched file ' + name)
    # 仅替换原有的 27 路乘法器定义。归约树、控制脉冲、量化和调度保持逐字节相同。
    body = (rtl / 'cnn_axis_wrapper.v').read_text('utf-8')
    body = one(body, 'module cnn_axis_wrapper(', UNIT + 'module cnn_axis_wrapper(')
    body = one(body, ' genvar g9,k9;', SHARED + ' genvar g9,k9;')
    body = one(body, 'reg signed [15:0] prod[0:26];','wire signed [15:0] prod[0:26];')
    start = body.index('   // Free DSP slices')
    end = body.index('  end\n  integer a9;',start)
    body = body[:start] + LANES + body[end:]
    control = one((rtl / 'v18_control.v').read_text('utf-8'),"32'h0021_0D13","32'h0021_0E13")
    output = dest / 'rtl'
    output.mkdir(parents=True)
    for src in sorted(rtl.glob('*.v')):
        if src.name == 'cnn_axis_wrapper.v':
            (output / src.name).write_bytes(body.encode())
        elif src.name == 'v18_control.v':
            (output / src.name).write_bytes(control.encode())
        else:
            shutil.copyfile(src, output / src.name)
    meta = dict(tag='k16', parent='m16', nominal_mhz=100, id='0x00210E13', banks=16,
                two_pixels=True, shared_kernel_pairs=36, independent_kernel_products=36,
                source_m16=PARENT, rtl_sha256={p.name:digest(p) for p in sorted(output.glob('*.v'))})
    (dest / 'stats.json').write_bytes((json.dumps(meta,indent=2)+'\n').encode())
    print('PASS created k16',meta['id'],meta['rtl_sha256']['cnn_axis_wrapper.v'])


if __name__ == '__main__':
    main()
