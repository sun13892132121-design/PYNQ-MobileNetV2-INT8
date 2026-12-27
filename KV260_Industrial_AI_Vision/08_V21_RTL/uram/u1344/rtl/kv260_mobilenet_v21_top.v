`timescale 1ns / 1ps
// KV260 顶层。这里故意不把 PS 的固定 IO 引到 PL 引脚。
// MPSoC 内部的 PS8 原语连到模块板已有 DDR4；DDR4 的引脚与时序由板卡预设管理。
// 单个 BD 含 PS、低有效同步复位和两个互联，计算核心仍是 V20 P125 的 v18_top。
// 全模块没有用户 PL 引脚，本版本不需要 XDC 管脚约束。
// 时钟来自 PS pl_clk0；Vivado PS IP 自动产生 PL 时钟约束，构建脚本会复查实际频率。
module kv260_mobilenet_v21_top ();
    bd_kv260_mobilenet_v21 u_platform ();
endmodule
