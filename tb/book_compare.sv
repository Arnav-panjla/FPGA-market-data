// Simulation-only cycle equivalence harness; both books see the same commands.
module book_compare #(parameter ORDER_CAP=16, WINDOW=16) (
  input  logic        clk,
  input  logic        rst_n,
  input  logic        cmd_valid,
  input  logic [2:0]  cmd_op,
  input  logic [63:0] cmd_ref,
  input  logic [63:0] cmd_new_ref,
  input  logic [7:0]  cmd_side,
  input  logic [31:0] cmd_shares,
  input  logic [31:0] cmd_price,
  input  logic        cmd_printable
);
  book_param #(.ORDER_CAP(ORDER_CAP), .WINDOW(WINDOW)) baseline (.clk(clk), .rst_n(rst_n), .cmd_valid(cmd_valid), .cmd_op(cmd_op), .cmd_ref(cmd_ref), .cmd_new_ref(cmd_new_ref), .cmd_side(cmd_side), .cmd_shares(cmd_shares), .cmd_price(cmd_price), .cmd_printable(cmd_printable));
  book_param_scatter #(.ORDER_CAP(ORDER_CAP), .WINDOW(WINDOW)) variant (.clk(clk), .rst_n(rst_n), .cmd_valid(cmd_valid), .cmd_op(cmd_op), .cmd_ref(cmd_ref), .cmd_new_ref(cmd_new_ref), .cmd_side(cmd_side), .cmd_shares(cmd_shares), .cmd_price(cmd_price), .cmd_printable(cmd_printable));
endmodule
