-- SPDX-License-Identifier: Apache-2.0
--=============================================================================
-- Module Name : lm_synth_diamond_rst
-- Library     : lm_util_lib
-- Project     : lm_util
-- Company     : LogiMentor Srl
-------------------------------------------------------------------------------
-- Description:
--  Synthesis fixture, not part of the library: how Lattice Diamond TRACE
--  treats the asynchronous assertion of a reset synchronizer. Two
--  two-stage reset synchronizers (registers named with the _lmcdc_rst
--  token) run in clk_b_i: one is cleared by the pad arst_n_i, the other by
--  a register of the unrelated clock clk_a_i. Each synchronized reset
--  clears a downstream clk_b_i register asynchronously, so that the
--  recovery and removal paths from the last stage stay visible.
--  The cases of tools/synth/cases.toml check which of these paths TRACE
--  scores under Diamond's default preferences and with GSR inference off.
-------------------------------------------------------------------------------

library ieee;
use ieee.std_logic_1164.all;

entity lm_synth_diamond_rst is
  port(
    clk_a_i  : in  std_logic;
    clk_b_i  : in  std_logic;
    arst_n_i : in  std_logic;
    din_a_i  : in  std_logic;
    din_b_i  : in  std_logic;
    q_pad_o  : out std_logic;
    q_reg_o  : out std_logic
    );
end lm_synth_diamond_rst;

architecture a_rtl of lm_synth_diamond_rst is
  -- clk_a_i register that drives the second synchronizer
  signal s_a_q         : std_logic;
  -- reset synchronizer cleared by the pad
  signal s_p_lmcdc_rst : std_logic_vector(1 downto 0);
  -- reset synchronizer cleared by s_a_q
  signal s_r_lmcdc_rst : std_logic_vector(1 downto 0);
  -- downstream registers
  signal s_p_q         : std_logic;
  signal s_r_q         : std_logic;

  attribute syn_preserve : boolean;
  attribute syn_preserve of s_p_lmcdc_rst : signal is true;
  attribute syn_preserve of s_r_lmcdc_rst : signal is true;
begin

  proc_a : process (clk_a_i)
  begin
    if rising_edge(clk_a_i) then
      s_a_q <= din_a_i;
    end if;
  end process proc_a;

  proc_sync_pad : process (clk_b_i, arst_n_i)
  begin
    if arst_n_i = '0' then
      s_p_lmcdc_rst <= (others => '0');
    elsif rising_edge(clk_b_i) then
      s_p_lmcdc_rst <= s_p_lmcdc_rst(0) & '1';
    end if;
  end process proc_sync_pad;

  proc_sync_reg : process (clk_b_i, s_a_q)
  begin
    if s_a_q = '0' then
      s_r_lmcdc_rst <= (others => '0');
    elsif rising_edge(clk_b_i) then
      s_r_lmcdc_rst <= s_r_lmcdc_rst(0) & '1';
    end if;
  end process proc_sync_reg;

  proc_down_pad : process (clk_b_i, s_p_lmcdc_rst)
  begin
    if s_p_lmcdc_rst(1) = '0' then
      s_p_q <= '0';
    elsif rising_edge(clk_b_i) then
      s_p_q <= din_b_i;
    end if;
  end process proc_down_pad;

  proc_down_reg : process (clk_b_i, s_r_lmcdc_rst)
  begin
    if s_r_lmcdc_rst(1) = '0' then
      s_r_q <= '0';
    elsif rising_edge(clk_b_i) then
      s_r_q <= din_b_i;
    end if;
  end process proc_down_reg;

  q_pad_o <= s_p_q;
  q_reg_o <= s_r_q;
end a_rtl;
