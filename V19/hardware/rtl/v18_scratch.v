`timescale 1ns/1ps
// Private activation SRAM, byte addresses. Static lifetime checks in compile_graph.
// One synchronous read port with elastic output, one write port. Storage persists
// across packets and frames. No magic initial contents or read-before-write.
module v18_scratch(
    input wire clk, resetn,
    input wire r_start, input wire [14:0] r_index, input wire [15:0] r_words,
    output reg [31:0] r_data, output reg r_valid, input wire r_ready, output reg r_done,
    input wire w_start, input wire [14:0] w_index, input wire [15:0] w_words,
    input wire [31:0] w_data, input wire w_valid, output wire w_ready, output reg w_done
);
    (* ram_style = "block" *) reg [31:0] mem [0:32767];
    reg [14:0] ra, wa;
    reg [15:0] pending, remain;
    wire fetch = pending != 0 && (!r_valid || r_ready);
    assign w_ready = remain != 0;
    always @(posedge clk) begin
        if (w_ready && w_valid && resetn) mem[wa] <= w_data;
        if (fetch) r_data <= mem[ra];
    end
    always @(posedge clk) begin
        if(!resetn) begin
            ra<=0; wa<=0; pending<=0; remain<=0; r_valid<=0; r_done<=0; w_done<=0;
        end else begin
            r_done<=0; w_done<=0;
            if(r_start) begin
                ra<=r_index; pending<=r_words; r_valid<=0;
            end else if(fetch) begin
                ra<=ra+1'b1; pending<=pending-1'b1; r_valid<=1;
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
