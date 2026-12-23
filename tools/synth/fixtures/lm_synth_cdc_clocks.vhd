-- SPDX-License-Identifier: Apache-2.0
--=============================================================================
-- Module Name : lm_synth_cdc_clocks
-- Library     : lm_util_lib
-- Project     : lm_util
-- Company     : LogiMentor Srl
-------------------------------------------------------------------------------
-- Description:
--  Synthesis fixture, not part of the library: lm_util_cdc_bits between a
--  generated clock and a multiplexed clock, for the procedural constraint
--  files of Vivado and Quartus.
--   - clk_c: clk_a_i divided by two in the fabric (s_div); the case defines
--     it as a generated clock, or leaves it undefined to check that the
--     constraint file stops with an error.
--   - clk_m: clk_a_i or clk_b_i, selected by sel_i (one LUT), so its
--     registers have both clocks.
--   - inst_am: clk_a_i -> clk_m, a destination with two clocks;
--     inst_mc: clk_m -> clk_c, a source with two clocks;
--     inst_cb: clk_c -> clk_b_i; inst_bb: clk_b_i -> clk_b_i (the same
--     clock, not a crossing); inst_pad: an input pin -> clk_c.
-------------------------------------------------------------------------------

library ieee;
use ieee.std_logic_1164.all;

entity lm_synth_cdc_clocks is
  port(
    clk_a_i  : in  std_logic;
    clk_b_i  : in  std_logic;
    sel_i    : in  std_logic;
    data_a_i : in  std_logic_vector(3 downto 0);
    data_m_i : in  std_logic_vector(1 downto 0);
    bit_c_i  : in  std_logic;
    bit_b_i  : in  std_logic;
    bit_i    : in  std_logic;
    am_o     : out std_logic_vector(3 downto 0);
    mc_o     : out std_logic_vector(1 downto 0);
    cb_o     : out std_logic;
    bb_o     : out std_logic;
    pad_o    : out std_logic
    );
end lm_synth_cdc_clocks;

architecture a_rtl of lm_synth_cdc_clocks is
  signal s_div         : std_logic;
  signal s_clk_m       : std_logic;
  -- consumer launch registers
  signal s_a_lmcdc_src : std_logic_vector(3 downto 0);
  signal s_m_lmcdc_src : std_logic_vector(1 downto 0);
  signal s_c_lmcdc_src : std_logic;
  signal s_b_lmcdc_src : std_logic;

  -- lmcdc attribute declarations: begin (identical in every lm_util_cdc unit,
  -- checked by tools/check_cdc_attrs.py; each tool ignores the others)
  -- AMD Vivado
  attribute async_reg          : string;
  attribute shreg_extract      : string;
  attribute iob                : string;
  attribute keep               : string;
  -- Intel Quartus
  attribute altera_attribute   : string;
  -- Synplify Pro (Microchip Libero, Lattice Diamond) and Lattice LSE
  attribute syn_preserve       : boolean;
  attribute syn_srlstyle       : string;
  attribute syn_allow_retiming : boolean;
  attribute syn_replicate      : boolean;
  attribute syn_useioff        : boolean;
  -- lmcdc attribute declarations: end

  -- _lmcdc_src: launch registers
  attribute keep of s_a_lmcdc_src, s_m_lmcdc_src, s_c_lmcdc_src, s_b_lmcdc_src : signal is "TRUE";
  attribute altera_attribute of s_a_lmcdc_src, s_m_lmcdc_src, s_c_lmcdc_src, s_b_lmcdc_src :
    signal is "-name DONT_MERGE_REGISTER ON; -name PRESERVE_REGISTER ON";
  attribute syn_preserve of s_a_lmcdc_src, s_m_lmcdc_src, s_c_lmcdc_src, s_b_lmcdc_src       : signal is true;
  attribute syn_allow_retiming of s_a_lmcdc_src, s_m_lmcdc_src, s_c_lmcdc_src, s_b_lmcdc_src : signal is false;
  attribute syn_replicate of s_a_lmcdc_src, s_m_lmcdc_src, s_c_lmcdc_src, s_b_lmcdc_src      : signal is false;
begin

  -- clk_c: clk_a_i divided by two
  proc_div : process (clk_a_i)
  begin
    if rising_edge(clk_a_i) then
      s_div <= not s_div;
    end if;
  end process proc_div;

  -- clk_m: clk_a_i or clk_b_i
  s_clk_m <= clk_a_i when sel_i = '1' else clk_b_i;

  proc_a : process (clk_a_i)
  begin
    if rising_edge(clk_a_i) then
      s_a_lmcdc_src <= data_a_i;
    end if;
  end process proc_a;

  proc_m : process (s_clk_m)
  begin
    if rising_edge(s_clk_m) then
      s_m_lmcdc_src <= data_m_i;
    end if;
  end process proc_m;

  proc_c : process (s_div)
  begin
    if rising_edge(s_div) then
      s_c_lmcdc_src <= bit_c_i;
    end if;
  end process proc_c;

  proc_b : process (clk_b_i)
  begin
    if rising_edge(clk_b_i) then
      s_b_lmcdc_src <= bit_b_i;
    end if;
  end process proc_b;

  inst_am : entity work.lm_util_cdc_bits
    generic map(g_width => 4, g_stages => 2)
    port map(clk_dst_i => s_clk_m, src_data_i => s_a_lmcdc_src, dst_data_o => am_o);

  inst_mc : entity work.lm_util_cdc_bits
    generic map(g_width => 2, g_stages => 2)
    port map(clk_dst_i => s_div, src_data_i => s_m_lmcdc_src, dst_data_o => mc_o);

  inst_cb : entity work.lm_util_cdc_bits
    generic map(g_width => 1, g_stages => 2)
    port map(clk_dst_i => clk_b_i, src_data_i(0) => s_c_lmcdc_src, dst_data_o(0) => cb_o);

  inst_bb : entity work.lm_util_cdc_bits
    generic map(g_width => 1, g_stages => 2)
    port map(clk_dst_i => clk_b_i, src_data_i(0) => s_b_lmcdc_src, dst_data_o(0) => bb_o);

  inst_pad : entity work.lm_util_cdc_bits
    generic map(g_width => 1, g_stages => 2)
    port map(clk_dst_i => s_div, src_data_i(0) => bit_i, dst_data_o(0) => pad_o);

end a_rtl;
