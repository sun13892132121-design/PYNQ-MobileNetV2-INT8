`timescale 1ns/1ps
// Single outstanding AXI-Lite read and write, independent AW/W capture.
// An accepted START reserves the register file until sequencer DONE.
// No software reset can interrupt an outstanding AXI memory transaction.
module v18_control (
    input  wire clk, resetn,
    input  wire [11:0] s_axi_awaddr,
    input  wire        s_axi_awvalid,
    output wire        s_axi_awready,
    input  wire [31:0] s_axi_wdata,
    input  wire [3:0]  s_axi_wstrb,
    input  wire        s_axi_wvalid,
    output wire        s_axi_wready,
    output reg  [1:0]  s_axi_bresp,
    output reg         s_axi_bvalid,
    input  wire        s_axi_bready,
    input  wire [11:0] s_axi_araddr,
    input  wire        s_axi_arvalid,
    output wire        s_axi_arready,
    output reg  [31:0] s_axi_rdata,
    output reg  [1:0]  s_axi_rresp,
    output reg         s_axi_rvalid,
    input  wire        s_axi_rready,

    output reg         start, raw300,
    output reg  [31:0] base_addr, arena_bytes,
    input  wire        busy, done,
    input  wire [31:0] error_code, packet_count, cycles, read_words, resize_cycles,
                       write_words, run_cycles, stall_cycles
);
    reg aw_full, w_full, busy_aw, busy_w;
    reg [11:0] addr;
    reg [31:0] data;
    reg [3:0] strb;
    reg active, completed, rejected;
    reg [31:0] fault, n_done, n_started;
    reg [31:0] n_resize, n_packets, n_cycles, n_reads, n_writes, n_run, n_stall;
    wire locked = active | busy;
    wire [31:0] mask = {{8{strb[3]}}, {8{strb[2]}}, {8{strb[1]}}, {8{strb[0]}}};
    wire [31:0] command = data & mask;

    assign s_axi_awready = resetn && !aw_full && !s_axi_bvalid;
    assign s_axi_wready  = resetn && !w_full && !s_axi_bvalid;
    assign s_axi_arready = resetn && !s_axi_rvalid;
    always @(posedge clk) begin
        if (!resetn) begin
            aw_full <= 0;
            w_full <= 0;
            busy_aw <= 0;
            busy_w <= 0;
            addr <= 0;
            data <= 0;
            strb <= 0;
            s_axi_bvalid <= 0;
            s_axi_bresp <= 0;
            base_addr <= 0;
            arena_bytes <= 0;
            start <= 0;
            raw300 <= 0;
            active <= 0;
            completed <= 0;
            rejected <= 0;
            fault <= 0;
            n_done <= 0;
            n_started <= 0;
            n_packets <= 0;
            n_cycles <= 0;
            n_resize <= 0;
            n_reads <= 0;
            n_writes <= 0;
            n_run <= 0;
            n_stall <= 0;
        end else begin
            start <= 0;
            if (done && active) begin
                active <= 0;
                completed <= 1;
                fault <= error_code;
                n_done <= n_done + 1'b1;
                n_packets <= packet_count;
                n_cycles <= cycles;
                n_resize <= resize_cycles;
                n_reads <= read_words;
                n_writes <= write_words;
                n_run <= run_cycles;
                n_stall <= stall_cycles;
            end
            if (s_axi_bvalid && s_axi_bready)
                s_axi_bvalid <= 0;
            if (s_axi_awvalid && s_axi_awready) begin
                aw_full <= 1;
                addr <= s_axi_awaddr;
                busy_aw <= locked;
            end
            if (s_axi_wvalid && s_axi_wready) begin
                w_full <= 1;
                data <= s_axi_wdata;
                strb <= s_axi_wstrb;
                busy_w <= locked;
            end
            if (aw_full && w_full) begin
                aw_full <= 0;
                w_full <= 0;
                s_axi_bvalid <= 1;
                s_axi_bresp <= 2'b00;
                // Never queue a command for later while a frame is active.
                // The sticky REJECTED flag avoids bus exceptions on contention.
                if (|strb) begin
                    if (busy_aw || busy_w || locked) begin
                        rejected <= 1;
                    end else begin
                        case (addr)
                            12'h000: case (command)
                                0: ; // no operation
                                // 1 是已打包输入，0x101 是 300×300 灰度图。启动后格式随本帧锁定。
                                1, 2, 32'h101: begin
                                    completed <= 0;
                                    rejected <= 0;
                                    fault <= 0;
                                    if (command[0]) begin
                                        raw300 <= command[8];
                                        start <= 1;
                                        active <= 1;
                                        n_started <= n_started + 1'b1;
                                    end
                                end
                                default: rejected <= 1;
                            endcase
                            12'h008: base_addr <= (base_addr & ~mask) | command;
                            12'h00c: arena_bytes <= (arena_bytes & ~mask) | command;
                            default: begin
                                rejected <= 1;
                                s_axi_bresp <= 2'b10;
                            end
                        endcase
                    end
                end
            end
        end
    end

    // Read payload is registered once on AR handshake. Hold through backpressure.
    always @(posedge clk) begin
        if (!resetn) begin
            s_axi_rdata <= 0;
            s_axi_rvalid <= 0;
            s_axi_rresp <= 0;
        end else begin
            if (s_axi_rvalid && s_axi_rready)
                s_axi_rvalid <= 0;
            if (s_axi_arvalid && s_axi_arready) begin
                s_axi_rvalid <= 1;
                s_axi_rresp <= 2'b00;
                case (s_axi_araddr)
                    12'h000: s_axi_rdata <= 0;
                    12'h004: s_axi_rdata <= {28'b0, rejected, |fault, completed, locked};
                    12'h008: s_axi_rdata <= base_addr;
                    12'h00c: s_axi_rdata <= arena_bytes;
                    12'h010: s_axi_rdata <= fault;
                    12'h014: s_axi_rdata <= n_packets;
                    12'h018: s_axi_rdata <= n_cycles;
                    12'h01c: s_axi_rdata <= n_reads;
                    12'h020: s_axi_rdata <= n_writes;
                    12'h024: s_axi_rdata <= n_run;
                    12'h028: s_axi_rdata <= n_stall;
                    12'h02c: s_axi_rdata <= n_done;
                    12'h030: s_axi_rdata <= 32'h0028_3715; // V28 独立 ID，128 位主口，八像素融合核
                    12'h034: s_axi_rdata <= n_started;
                    12'h038: s_axi_rdata <= n_resize; // 原图读取与缩放周期，仅在 DONE 时锁存
                    default: begin
                        s_axi_rdata <= 0;
                        s_axi_rresp <= 2'b10;
                    end
                endcase
            end
        end
    end
endmodule
