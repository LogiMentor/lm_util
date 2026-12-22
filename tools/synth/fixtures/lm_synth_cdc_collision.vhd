-- SPDX-License-Identifier: Apache-2.0
--=============================================================================
-- Module Name : lm_synth_cdc_collision
-- Library     : lm_util_lib
-- Project     : lm_util
-- Company     : LogiMentor Srl
-------------------------------------------------------------------------------
-- Description:
--  Synthesis fixture, not part of the library, that breaks rule R150 on
--  purpose: a renamed wrapper whose instance labels contain reserved
--  tokens. inst_wrap_lmcdc_rst and inst_wrap_lmcdc_s1 hold ordinary
--  registers with an asynchronous reset from the pin arst_n_i, next to one
--  lm_util_cdc_reset and one lm_util_cdc_bits. The procedural constraint
--  files match the token in the register leaf name only, so they must
--  constrain exactly the registers of the two units, as without the
--  wrappers. The Libero and Diamond templates match whole names and rely on
--  R150 instead.
-------------------------------------------------------------------------------

library ieee;
use ieee.std_logic_1164.all;

entity lm_synth_cdc_collision_reg is
  port(
    clk_i    : in  std_logic;
    arst_n_i : in  std_logic;
    d_i      : in  std_logic;
    q_o      : out std_logic
    );
end lm_synth_cdc_collision_reg;

architecture a_rtl of lm_synth_cdc_collision_reg is
  signal s_q : std_logic;
begin

  proc_q : process (clk_i, arst_n_i)
  begin
    if arst_n_i = '0' then
      s_q <= '0';
    elsif rising_edge(clk_i) then
      s_q <= d_i;
    end if;
  end process proc_q;

  q_o <= s_q;

end a_rtl;

library ieee;
use ieee.std_logic_1164.all;

entity lm_synth_cdc_collision is
  port(
    clk_a_i  : in  std_logic;
    clk_b_i  : in  std_logic;
    arst_n_i : in  std_logic;
    din_a_i  : in  std_logic;
    din_b_i  : in  std_logic;
    bit_b_o  : out std_logic;
    rst_n_o  : out std_logic;
    q_rst_o  : out std_logic;
    q_s1_o   : out std_logic
    );
end lm_synth_cdc_collision;

architecture a_rtl of lm_synth_cdc_collision is
  -- launch register of the bit crossing (R154)
  signal s_a_lmcdc_src : std_logic_vector(0 downto 0);
  signal s_bit_b       : std_logic_vector(0 downto 0);

  attribute keep             : string;
  attribute altera_attribute : string;
  attribute syn_preserve     : boolean;
  attribute keep of s_a_lmcdc_src             : signal is "TRUE";
  attribute altera_attribute of s_a_lmcdc_src : signal is "-name DONT_MERGE_REGISTER ON; -name PRESERVE_REGISTER ON";
  attribute syn_preserve of s_a_lmcdc_src     : signal is true;
begin

  proc_a : process (clk_a_i)
  begin
    if rising_edge(clk_a_i) then
      s_a_lmcdc_src(0) <= din_a_i;
    end if;
  end process proc_a;

  inst_bits : entity work.lm_util_cdc_bits
    generic map(
      g_width  => 1,
      g_stages => 2
      )
    port map(
      clk_dst_i  => clk_b_i,
      src_data_i => s_a_lmcdc_src,
      dst_data_o => s_bit_b
      );

  inst_rst : entity work.lm_util_cdc_reset
    generic map(
      g_stages   => 2,
      g_arst_lvl => '0'
      )
    port map(
      clk_i   => clk_b_i,
      arst_i  => arst_n_i,
      rst_n_o => rst_n_o
      );

  inst_wrap_lmcdc_rst : entity work.lm_synth_cdc_collision_reg
    port map(
      clk_i    => clk_b_i,
      arst_n_i => arst_n_i,
      d_i      => din_b_i,
      q_o      => q_rst_o
      );

  inst_wrap_lmcdc_s1 : entity work.lm_synth_cdc_collision_reg
    port map(
      clk_i    => clk_b_i,
      arst_n_i => arst_n_i,
      d_i      => s_bit_b(0),
      q_o      => q_s1_o
      );

  bit_b_o <= s_bit_b(0);

end a_rtl;
