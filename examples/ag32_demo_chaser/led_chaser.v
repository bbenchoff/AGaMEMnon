module led_chaser(input wire clock, output reg [3:0] led_n);
    reg [22:0] count;
    always @(posedge clock) begin
        count <= count + 1'b1;
        led_n <= ~(4'b0001 << count[22:21]);
    end
endmodule
