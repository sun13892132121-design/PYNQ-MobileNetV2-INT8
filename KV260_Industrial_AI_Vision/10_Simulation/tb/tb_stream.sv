`timescale 1ns/1ps
// 只测计算核。绕开整帧调度、URAM 与总线，主动切断 m_ready，让两级 FIFO 填到反压阈值。
// 输入来自 V20 的整数对照流。所有 44 个 stride=2 片段依次执行，最后执行全连接与最大值索引。
// 沿用原程序的包序号和小端字，仿真工作目录的向量不得随源码发布。
module tb_stream;
    `include "ports.svh"
    reg clk = 0;
    always #5 clk = ~clk;
    reg rst = 0, soft_rst = 0, arm = 0;
    reg [15:0] out_len;
    reg [31:0] in_lo, in_hi;
    reg in_valid = 0, pair = 0, last = 0, out_ready = 0;
    wire input_ready, two, out_valid, out_last;
    wire [3:0] keep;
    wire [31:0] out_data, fault, status_i, count_rx, count_tx;
    cnn_axis_wrapper dut(
        .clk(clk), .resetn(rst), .soft_reset(soft_rst), .arm(arm),
        .frame_out_words(out_len), .s_data(in_lo), .s_hi(in_hi),
        .s_pair(pair), .take_two(two), .s_keep(4'hf), .s_last(last),
        .s_valid(in_valid), .s_ready(input_ready), .m_data(out_data),
        .m_valid(out_valid), .m_ready(out_ready), .m_last(out_last), .m_keep(keep),
        .status(status_i), .error_code(fault), .rx_words(count_rx), .tx_words(count_tx));
    reg [31:0] tx[0:N_TX-1], rx[0:N_RX-1], te[0:386], re[0:386];
    reg [31:0] rng = 32'h3b7135bd;
    reg held = 0;
    reg [36:0] saved;
    integer packet, cycles = 0, done_count = 0, per_cycle;
    integer it, ir, total_in = 0, total_out = 0;
    integer paused = 0, dual = 0, singles = 0, bubbles = 0, source_hold = 0;
    integer peak_pw = 0, peak_dw = 0, pw_throttle = 0, dw_throttle = 0;
    integer old_t, old_r;
    integer next_pw, next_dw, trace_start = -1, trace_rows = 0;
    reg advance = 0;

    task automatic fail(input string issue);
        begin
            $display("FAIL V21_STREAM %s packet=%0d cycle=%0d tx=%0d rx=%0d state=%0d error=%h",
                     issue, packet, cycles, it, ir, status_i[5:0], fault);
            $fatal(1);
        end
    endtask

    // 下降沿供数，上升沿采样握手。输出阻塞时必须连同 TLAST 和 TKEEP 一起保持。
    // 输入双字是本项目私有握手。接收器可只取低字，高字会作为下一拍低字重新呈现。
    task automatic one(input integer n);
        begin
            packet = n;
            it = te[n-1];
            ir = re[n-1];
            old_t = it;
            old_r = ir;
            next_pw = 0; next_dw = 0;
            if (tx[it+1] !== (n==386 ? 32'd5 : 32'd12)) fail("opcode");
            if (n!=386 && tx[it+13][0]!==1'b1) fail("stride");
            out_len = re[n] - ir;
            in_valid = 0; out_ready = 0; held = 0; advance = 0; per_cycle = 0;
            soft_rst = 1;
            @(negedge clk); soft_rst = 0; arm = 1;
            @(negedge clk); arm = 0;
            while(ir < re[n]) begin
                cycles = cycles + 1;
                per_cycle = per_cycle + 1;
                if (cycles > 1900000) fail("timeout");
                rng = rng ^ (rng << 13);
                rng = rng ^ (rng >> 17);
                rng = rng ^ (rng << 5);
                // 每 256 拍的前 96 拍固定阻塞，其余时间按一位随机数接收。
                out_ready = cycles[7:0] >= 96 && rng[11];
                if (!in_valid || advance) begin
                    in_valid = (it < te[n]) && (|rng[2:0]);
                    if (in_valid) begin
                        in_lo = tx[it];
                        // 最后一个字单独发送，确保 TLAST 跟随最后一次握手。
                        pair = (it + 2 < te[n]) && rng[8];
                        in_hi = pair ? tx[it+1] : 32'b0;
                        last = it+1 == te[n];
                    end else if (it < te[n]) bubbles = bubbles + 1;
                end
                @(posedge clk);
                if (fault !== 0) fail("core");
                if (held && {out_valid, keep, out_last, out_data} !== {1'b1, saved}) fail("blocked output changed");
                held = out_valid && !out_ready;
                if (held) begin
                    paused = paused + 1;
                    saved = {keep, out_last, out_data};
                end
                if (n!=386 && dut.stream_dw) begin
                    if (!dut.twin_raster) fail("double-pixel path inactive");
                    // 用独立整数记分板反算两个 FIFO。记录当前沿的入队与出队，下个上升沿才看到新深度。
                    if (dut.used !== next_pw || dut.d_used !== next_dw) fail("queue accounting");
                    if (dut.used >= 28 && dut.rd9) fail("PW over-issue");
                    if (dut.d_used >= 36 && (dut.d_step || dut.pop)) fail("DW over-consumption");
                    next_pw = next_pw + dut.push - dut.pop;
                    next_dw = next_dw + dut.d_push - dut.d_pop;
                    if (next_pw < 0 || next_pw > 63 || next_dw < 0 || next_dw > 63) fail("queue bounds");
                    // 只导出控制信号，不记录图像、权重和输出值。从首次 DW 限流开始观察 256 个周期。
                    if (trace_start < 0 && dut.d_used >= 36) trace_start = cycles;
                    if (trace_start >= 0 && cycles-trace_start < 256) begin
                        $display("TRACE cycle=%0d packet=%0d pw=%0d pw_push=%0d pw_pop=%0d rd9=%0d dw=%0d dw_push=%0d dw_pop=%0d step=%0d valid=%0d ready=%0d",
                                 cycles, n, dut.used, dut.push, dut.pop, dut.rd9, dut.d_used,
                                 dut.d_push, dut.d_pop, dut.d_step, out_valid, out_ready);
                        trace_rows = trace_rows + 1;
                    end
                    if (dut.used > peak_pw) peak_pw = dut.used;
                    if (dut.d_used > peak_dw) peak_dw = dut.d_used;
                    if (dut.used >= 28) pw_throttle = pw_throttle + 1;
                    if (dut.d_used >= 36) dw_throttle = dw_throttle + 1;
                end
                advance = in_valid && input_ready;
                if (in_valid && !input_ready) source_hold = source_hold + 1;
                if (advance) begin
                    if (two) begin
                        if (!pair || in_hi!==tx[it+1]) fail("bad high word");
                        it = it + 2;
                        dual = dual + 1;
                    end else begin
                        it = it + 1;
                        singles = singles + 1;
                    end
                    if (last !== (it == te[n])) fail("input tlast");
                end
                if (out_valid && out_ready) begin
                    if (keep!==15 || out_data!==rx[ir] || out_last!==(ir+1 == re[n])) begin
                        $display("got=%h expected=%h TLAST=%b",out_data,rx[ir],out_last);
                        fail("output");
                    end
                    ir = ir + 1;
                end
                @(negedge clk);
            end
            if (held || fault!==0 || it!=te[n] || status_i[9:8]!==2'b10) fail("completion");
            if (count_rx!==it-old_t || count_tx!==ir-old_r) fail("counters");
            done_count = done_count + 1;
            total_in = total_in + it - old_t;
            total_out = total_out + ir - old_r;
            $display("PROGRESS packet=%0d words=%0d cycles=%0d", n, ir-old_r, per_cycle);
        end
    endtask

    initial begin
        $readmemh("tx.hex",tx); $readmemh("rx.hex",rx);
        $readmemh("tx_end.hex",te); $readmemh("rx_end.hex",re);
        repeat(6) @(negedge clk);
        rst = 1;
        repeat(3) @(negedge clk);
        // 每组从首次加载输入块的包开始，后面的驻留输入复用包不单独执行。
        for(integer i=36; i<=50; i=i+1) one(i);
        for(integer i=67; i<=71; i=i+1) one(i);
        for(integer i=92; i<=97; i=i+1) one(i);
        for(integer i=210; i<=227; i=i+1) one(i);
        one(386);
        if (trace_rows!=256) fail("missing trace");
        if (done_count!=45 || total_out!=156692 || total_in!=2*dual+singles) fail("totals");
        if (!dual || !singles || !bubbles || !source_hold || !paused || !pw_throttle || !dw_throttle)
            fail("insufficient pressure");
        $display("PASS V21_STREAM packets=%0d tx=%0d rx=%0d cycles=%0d stalled=%0d source_hold=%0d bubbles=%0d pair=%0d single=%0d pw_peak=%0d dw_peak=%0d pw_pause=%0d dw_pause=%0d",
                 done_count,total_in,total_out,cycles,paused,source_hold,bubbles,dual,singles,peak_pw,peak_dw,pw_throttle,dw_throttle);
        $finish;
    end
endmodule
