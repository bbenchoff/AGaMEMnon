module led3_blink(input wire clock, output reg led3_n);
    reg [21:0] count;
    always @(posedge clock) begin
        if (count == 22'd2499999) begin
            count <= 0;
            led3_n <= ~led3_n;
        end else begin
            count <= count + 1'b1;
        end
    end
endmodule
