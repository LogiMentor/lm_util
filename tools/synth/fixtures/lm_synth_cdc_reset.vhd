-- SPDX-License-Identifier: Apache-2.0
--=============================================================================
-- Module Name : lm_synth_cdc_reset
-- Library     : lm_util_lib
-- Project     : lm_util
-- Company     : LogiMentor Srl
-------------------------------------------------------------------------------
-- Description:
--  Synthesis fixture, not part of the library: two lm_util_cdc_reset
--  instances in clk_b_i, as a consumer uses them.
--   - inst_pad: two stages, cleared by the active-low pin arst_n_i; its
--     output also drives the pin rst_pad_n_o directly, so a tool that packs
--     a register next to a pin into an I/O register would do it here.
--   - inst_reg: three stages, cleared by s_a_q, an active-high register of
--     clk_a_i (an unrelated clock, or a related one with CLKSKEWDIFF).
--  Each output is the asynchronous reset of a clk_b_i register (s_p_q,
--  s_r_q), whose recovery and removal paths stay timed.
-------------------------------------------------------------------------------

library ieee;
use ieee.std_logic_1164.all;

entity lm_synth_cdc_reset is
  port(
    clk_a_i     : in  std_logic;
    clk_b_i     : in  std_logic;
    arst_n_i    : in  std_logic;
    din_a_i     : in  std_logic;
    din_b_i     : in  std_logic;
    q_pad_o     : out std_logic;
    q_reg_o     : out std_logic;
    rst_pad_n_o : out std_logic
    );
end lm_synth_cdc_reset;

architecture a_rtl of lm_synth_cdc_reset is
  -- clk_a_i register that clears inst_reg
  signal s_a_q       : std_logic;
  signal s_p_rst_n   : std_logic;
  signal s_r_rst_n   : std_logic;
  -- downstream registers
  signal s_p_q       : std_logic;
  signal s_r_q       : std_logic;
begin

  proc_a : process (clk_a_i)
  begin
    if rising_edge(clk_a_i) then
      s_a_q <= din_a_i;
    end if;
  end process proc_a;

  inst_pad : entity work.lm_util_cdc_reset
    generic map(
      g_stages   => 2,
      g_arst_lvl => '0'
      )
    port map(
      clk_i   => clk_b_i,
      arst_i  => arst_n_i,
      rst_n_o => s_p_rst_n
      );

  inst_reg : entity work.lm_util_cdc_reset
    generic map(
      g_stages   => 3,
      g_arst_lvl => '1'
      )
    port map(
      clk_i   => clk_b_i,
      arst_i  => s_a_q,
      rst_n_o => s_r_rst_n
      );

  proc_p : process (clk_b_i, s_p_rst_n)
  begin
    if s_p_rst_n = '0' then
      s_p_q <= '0';
    elsif rising_edge(clk_b_i) then
      s_p_q <= din_b_i;
    end if;
  end process proc_p;

  proc_r : process (clk_b_i, s_r_rst_n)
  begin
    if s_r_rst_n = '0' then
      s_r_q <= '0';
    elsif rising_edge(clk_b_i) then
      s_r_q <= din_b_i;
    end if;
  end process proc_r;

  q_pad_o     <= s_p_q;
  q_reg_o     <= s_r_q;
  rst_pad_n_o <= s_p_rst_n;

end a_rtl;
