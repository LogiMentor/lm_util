-- SPDX-License-Identifier: Apache-2.0
--=============================================================================
-- Module Name : lm_synth_cdc_reset_fanout
-- Library     : lm_util_lib
-- Project     : lm_util
-- Company     : LogiMentor Srl
-------------------------------------------------------------------------------
-- Description:
--  Synthesis fixture, not part of the library: one lm_util_cdc_reset
--  instance (two stages, cleared by the active-low pin arst_n_i) whose
--  output rst_n_o is the asynchronous reset of 64 clk_i registers, a shift
--  register s_q. With GSR inference off, the synchronized reset is an
--  ordinary net whose recovery and removal paths to every s_q register are
--  timed; with Diamond's default settings Map may move it, or the pin reset,
--  onto the global set/reset network, which TRACE does not time.
-------------------------------------------------------------------------------

library ieee;
use ieee.std_logic_1164.all;

entity lm_synth_cdc_reset_fanout is
  port(
    clk_i    : in  std_logic;
    arst_n_i : in  std_logic;
    din_i    : in  std_logic;
    q_o      : out std_logic
    );
end lm_synth_cdc_reset_fanout;

architecture a_rtl of lm_synth_cdc_reset_fanout is
  signal s_rst_n : std_logic;
  -- downstream registers, all reset by s_rst_n
  signal s_q     : std_logic_vector(63 downto 0);
begin

  inst_sync : entity work.lm_util_cdc_reset
    generic map(
      g_stages   => 2,
      g_arst_lvl => '0'
      )
    port map(
      clk_i   => clk_i,
      arst_i  => arst_n_i,
      rst_n_o => s_rst_n
      );

  proc_q : process (clk_i, s_rst_n)
  begin
    if s_rst_n = '0' then
      s_q <= (others => '0');
    elsif rising_edge(clk_i) then
      s_q <= s_q(62 downto 0) & din_i;
    end if;
  end process proc_q;

  q_o <= s_q(63);

end a_rtl;
