`timescale 1ns/1ps
// Aligned, full-width AXI4 INCR reads, one implicit ID, no reordering.
// Commands use byte addresses and 32-bit word counts. Ordinary DDR only:
// an odd endpoint can read its adjacent word in the same aligned 8 B beat.
// A 128-beat FIFO reserves capacity before AR is issued.  Each burst is
// confined to one 128 B block, hence at most 16 beats and never across 4 KiB.
module v18_reader (
    input  wire        clk, resetn,
    input  wire        cmd_valid,
    output wire        cmd_ready,
    input  wire [31:0] cmd_addr, cmd_words,
    output reg         done, error,

    output wire [31:0] data, data_hi, output wire pair,
    output wire        valid,
    input  wire        ready,

    output wire [31:0] araddr,
    output wire [7:0]  arlen,
    output wire        arvalid,
    input  wire        arready,
    input  wire [63:0] rdata,
    input  wire [1:0]  rresp,
    input  wire        rlast, rvalid,
    output wire        rready
);
    reg active, fault;
    reg [16:0] words_left;
    reg [15:0] beats_left;
    reg [31:0] addr;
    reg [3:0] r_index;
    reg [7:0] reserved, received, fetched;
    (* ram_style = "distributed" *) reg [63:0] fifo [0:127];
    reg [63:0] holding;
    reg full, high;

    // Besides handling invalid parameters, guard against wrap at 4 GiB.
    wire [16:0] room = 17'd65536 - {1'b0,cmd_addr[17:2]};
    wire malformed = (cmd_addr[1:0] != 0 || cmd_words == 0 ||
                      cmd_words > 65536 ||
                      (&cmd_addr[31:18] && cmd_words[16:0] > room));
    wire [15:0] beats = cmd_words[16:1] + {15'd0,(cmd_words[0] | cmd_addr[2])};
    assign cmd_ready = resetn && !active;

    wire [7:0] in_use = reserved - fetched;
    wire [4:0] capacity = 5'd16 - {1'b0,addr[6:3]};
    wire [4:0] length = beats_left < {11'd0,capacity} ? beats_left[4:0] : capacity;
    assign araddr = addr;
    assign arlen = {3'd0,length} - 8'd1;
    assign arvalid = active && beats_left != 0 && in_use <= 8'd112;
    assign rready = active && received != reserved;
    wire take_ar = arvalid && arready;
    wire take_r = rvalid && rready;
    // The last AXI beat either ends a 128 B block or ends this command.
    wire expect_last = &r_index || (beats_left == 0 && received + 8'd1 == reserved);

    assign data = high ? holding[63:32] : holding[31:0];
    assign valid = full;
    // Retire the whole aligned beat. A leading high half or trailing low half
    // emits exactly one word. Never present an out-of-range neighbour as valid.
    assign data_hi = holding[63:32];
    assign pair = !high && words_left > 1;
    wire retire = valid && ready;
    wire refill = !full || retire;

    always @(posedge clk) begin
        if (take_r)
            fifo[received[6:0]] <= rdata;
        if (active && refill && fetched != received)
            holding <= fifo[fetched[6:0]];
    end

    always @(posedge clk) begin
        if (!resetn) begin
            active <= 0;
            done <= 0;
            error <= 0;
            fault <= 0;
            full <= 0;
            high <= 0;
            words_left <= 0;
            beats_left <= 0;
            reserved <= 0;
            received <= 0;
            fetched <= 0;
            r_index <= 0;
            addr <= 0;
        end else begin
            done <= 0;
            error <= 0;
            if (cmd_valid && cmd_ready) begin
                active <= !malformed;
                done <= malformed;
                error <= malformed;
                fault <= 0;
                words_left <= cmd_words[16:0];
                beats_left <= beats;
                addr <= {cmd_addr[31:3],3'd0};
                high <= cmd_addr[2];
                r_index <= cmd_addr[6:3];
                reserved <= 0;
                received <= 0;
                fetched <= 0;
                full <= 0;
            end else if (active) begin
                if (take_ar) begin
                    addr <= {addr[31:7] + 25'd1,7'd0};
                    beats_left <= beats_left - {11'd0,length};
                    reserved <= reserved + {3'd0,length};
                end
                if (take_r) begin
                    received <= received + 8'd1;
                    r_index <= r_index + 4'd1;
                    if (rresp != 0 || rlast != expect_last)
                        fault <= 1;
                end
                if (refill) begin
                    full <= fetched != received;
                    if (fetched != received)
                        fetched <= fetched + 8'd1;
                end
                if (retire) begin
                    high <= 0;
                    words_left <= words_left - (pair ? 17'd2 : 17'd1);
                    if (words_left == 1 || (pair && words_left == 2)) begin
                        active <= 0;
                        full <= 0;
                        done <= 1;
                        error <= fault;
                    end
                end
            end
        end
    end
endmodule
