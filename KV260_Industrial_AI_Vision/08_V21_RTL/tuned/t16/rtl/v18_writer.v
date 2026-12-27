`timescale 1ns/1ps
// 32-bit words to aligned AXI4 INCR writes. Endpoints use byte strobes.
// Each burst is at most 16 beats and stays in one 128 B block. Only launch
// complete, buffered bursts so AW and W can advance independently without
// waiting for another input word. One implicit ID, at most 8 unacknowledged
// bursts. "done" implies the final B handshake has occurred.
module v18_writer (
    input  wire        clk, resetn,
    input  wire        cmd_valid,
    output wire        cmd_ready,
    input  wire [31:0] cmd_addr, cmd_words,
    output reg         done, error,

    input  wire [31:0] data,
    input  wire        valid,
    output wire        ready,

    output wire [31:0] awaddr,
    output wire [7:0]  awlen,
    output wire        awvalid,
    input  wire        awready,
    output reg  [63:0] wdata,
    output reg  [7:0]  wstrb,
    output reg         wlast, wvalid,
    input  wire        wready,
    input  wire [1:0]  bresp,
    input  wire        bvalid,
    output wire        bready
);
    reg active, fault;
    reg [16:0] words_left;
    reg [15:0] beats_left;
    reg [31:0] addr;
    reg [4:0] word_index;
    reg [31:0] low_word;
    reg have_low;

    // Ring indices include a wrap bit. Burst counters cover at most 2049
    // bursts for a 65536-word command starting inside a 128 B block.
    reg [6:0] pushed, popped;
    reg [11:0] buffered, launched, addressed, fetched, sent, replied;
    (* ram_style = "distributed" *) reg [72:0] fifo [0:63];
    wire [72:0] head = fifo[popped[5:0]];

    wire [16:0] room = 17'd65536 - {1'b0,cmd_addr[17:2]};
    wire malformed = (cmd_addr[1:0] != 0 || cmd_words == 0 ||
                      cmd_words > 65536 ||
                      (&cmd_addr[31:18] && cmd_words[16:0] > room));
    wire [15:0] beats = cmd_words[16:1] + {15'd0,(cmd_words[0] | cmd_addr[2])};
    assign cmd_ready = resetn && !active;

    wire [6:0] occupied = pushed - popped;
    assign ready = active && words_left != 0 && !occupied[6];
    wire take = valid && ready;
    wire upper = word_index[0];
    wire end_word = words_left == 1;
    wire end_burst = &word_index || end_word;
    wire push = take && (upper || end_word);
    wire [7:0] strobe = upper ? (have_low ? 8'hff : 8'hf0) : 8'h0f;
    wire [63:0] pair_data = upper ? {data,low_word} : {32'd0,data};
    wire [11:0] outstanding = launched - replied;

    wire [4:0] capacity = 5'd16 - {1'b0,addr[6:3]};
    wire [4:0] length = beats_left < {11'd0,capacity} ? beats_left[4:0] : capacity;
    assign awaddr = addr;
    assign awlen = {3'd0,length} - 8'd1;
    assign awvalid = active && addressed != launched;
    assign bready = active && sent != replied && addressed != replied;
    wire take_aw = awvalid && awready;
    wire take_w = wvalid && wready;
    wire take_b = bvalid && bready;
    wire pop = active && (!wvalid || wready) && fetched != launched;

    always @(posedge clk) begin
        if (push)
            fifo[pushed[5:0]] <= {end_burst,strobe,pair_data};
        if (pop)
            {wlast,wstrb,wdata} <= head;
    end

    always @(posedge clk) begin
        if (!resetn) begin
            active <= 0;
            done <= 0;
            error <= 0;
            fault <= 0;
            words_left <= 0;
            beats_left <= 0;
            addr <= 0;
            word_index <= 0;
            have_low <= 0;
            low_word <= 0;
            pushed <= 0;
            popped <= 0;
            buffered <= 0;
            launched <= 0;
            addressed <= 0;
            fetched <= 0;
            sent <= 0;
            replied <= 0;
            wvalid <= 0;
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
                word_index <= cmd_addr[6:2];
                have_low <= 0;
                low_word <= 0;
                pushed <= 0;
                popped <= 0;
                buffered <= 0;
                launched <= 0;
                addressed <= 0;
                fetched <= 0;
                sent <= 0;
                replied <= 0;
                wvalid <= 0;
            end else if (active) begin
                if (take) begin
                    words_left <= words_left - 17'd1;
                    word_index <= word_index + 5'd1;
                    have_low <= !upper && !end_word;
                    if (!upper)
                        low_word <= data;
                end
                if (push) begin
                    pushed <= pushed + 7'd1;
                    if (end_burst)
                        buffered <= buffered + 12'd1;
                end
                if (launched != buffered && outstanding < 8)
                    launched <= launched + 12'd1;
                if (take_aw) begin
                    addressed <= addressed + 12'd1;
                    addr <= {addr[31:7] + 25'd1,7'd0};
                    beats_left <= beats_left - {11'd0,length};
                end
                if (!wvalid || wready)
                    wvalid <= pop;
                if (pop) begin
                    popped <= popped + 7'd1;
                    if (head[72])
                        fetched <= fetched + 12'd1;
                end
                if (take_w && wlast)
                    sent <= sent + 12'd1;
                if (take_b) begin
                    replied <= replied + 12'd1;
                    if (bresp != 0)
                        fault <= 1;
                    if (words_left == 0 && replied + 12'd1 == buffered) begin
                        done <= 1;
                        error <= fault || bresp != 0;
                        active <= 0;
                    end
                end
            end
        end
    end
endmodule
