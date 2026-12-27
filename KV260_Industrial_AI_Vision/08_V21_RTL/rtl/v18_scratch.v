`timescale 1ns/1ps
// Private activation SRAM, byte addresses. Static lifetime checks in compile_graph.
// One synchronous read port with elastic output, one write port. Storage persists
// across packets and frames. No magic initial contents or read-before-write.
module v18_scratch(
    input wire clk, resetn,
    input wire r_start, input wire [14:0] r_index, input wire [15:0] r_words,
    output wire [31:0] r_data, r_hi, output reg r_pair, output reg r_valid, input wire r_ready, output reg r_done,
    input wire w_start, input wire [14:0] w_index, input wire [15:0] w_words,
    input wire [31:0] w_data, input wire w_valid, output wire w_ready, output reg w_done
);
    (* ram_style = "block" *) reg [31:0] even_mem [0:16383];
    (* ram_style = "block" *) reg [31:0] odd_mem [0:16383];
    reg [31:0] even_q, odd_q;
    reg odd_first;
    wire both;
    assign r_data = odd_first ? odd_q : even_q;
    assign r_hi = odd_q;
    reg [14:0] ra, wa;
    reg [15:0] pending, remain;
    assign both = !ra[0] && pending>1;
    wire fetch = pending != 0 && (!r_valid || r_ready);
    assign w_ready = remain != 0;
    always @(posedge clk) begin
        if (w_ready && w_valid && resetn && !wa[0]) even_mem[wa[14:1]] <= w_data;
        if (w_ready && w_valid && resetn &&  wa[0]) odd_mem[wa[14:1]] <= w_data;
        if (fetch) begin
            even_q<=even_mem[ra[14:1]]; odd_q<=odd_mem[ra[14:1]];
            odd_first<=ra[0]; r_pair<=both;
        end
    end
    always @(posedge clk) begin
        if(!resetn) begin
            ra<=0; wa<=0; pending<=0; remain<=0; r_valid<=0; r_done<=0; w_done<=0;
        end else begin
            r_done<=0; w_done<=0;
            if(r_start) begin
                ra<=r_index; pending<=r_words; r_valid<=0;
            end else if(fetch) begin
                ra<=ra+(both?2'd2:2'd1); pending<=pending-(both?2'd2:2'd1); r_valid<=1;
            end else if(r_valid && r_ready) begin
                r_valid<=0; r_done<=1;
            end
            if(w_start) begin
                wa<=w_index; remain<=w_words;
            end else if(w_valid && w_ready) begin
                wa<=wa+1'b1; remain<=remain-1'b1;
                if(remain==1) w_done<=1;
            end
        end
    end
endmodule
