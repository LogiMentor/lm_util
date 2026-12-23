-- SPDX-License-Identifier: Apache-2.0
--=============================================================================
-- Module Name : lm_synth_cdc_src_groups
-- Library     : lm_util_lib
-- Project     : lm_util
-- Company     : LogiMentor Srl
-------------------------------------------------------------------------------
-- Description:
--  Synthesis fixture, not part of the library: two multi-bit launch register
--  groups in different clock domains, for the procedural constraint files.
--   - s_a_lmcdc_src: two bits on clk_a_i, into inst_ab (lm_util_cdc_bits,
--     clk_b_i): a crossing with a delay and a skew bound.
--   - s_c_lmcdc_src: two bits on clk_c_i, a launch register group whose
--     crossing leaves the device (output pins): no _lmcdc_ destination, so
--     no constraint. No other register uses clk_c_i, so its clock is first
--     resolved while the skew bounds are planned, after the group of clk_a_i.
-------------------------------------------------------------------------------

library ieee;
use ieee.std_logic_1164.all;

entity lm_synth_cdc_src_groups is
  port(
    clk_a_i  : in  std_logic;
    clk_b_i  : in  std_logic;
    clk_c_i  : in  std_logic;
    data_a_i : in  std_logic_vector(1 downto 0);
    data_c_i : in  std_logic_vector(1 downto 0);
    ab_o     : out std_logic_vector(1 downto 0);
    data_c_o : out std_logic_vector(1 downto 0)
    );
end lm_synth_cdc_src_groups;

architecture a_rtl of lm_synth_cdc_src_groups is
  -- consumer launch registers
  signal s_a_lmcdc_src : std_logic_vector(1 downto 0);
  signal s_c_lmcdc_src : std_logic_vector(1 downto 0);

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
  attribute keep of s_a_lmcdc_src, s_c_lmcdc_src               : signal is "TRUE";
  attribute altera_attribute of s_a_lmcdc_src, s_c_lmcdc_src   : signal is "-name DONT_MERGE_REGISTER ON; -name PRESERVE_REGISTER ON";
  attribute syn_preserve of s_a_lmcdc_src, s_c_lmcdc_src       : signal is true;
  attribute syn_allow_retiming of s_a_lmcdc_src, s_c_lmcdc_src : signal is false;
  attribute syn_replicate of s_a_lmcdc_src, s_c_lmcdc_src      : signal is false;
begin

  proc_a : process (clk_a_i)
  begin
    if rising_edge(clk_a_i) then
      s_a_lmcdc_src <= data_a_i;
    end if;
  end process proc_a;

  proc_c : process (clk_c_i)
  begin
    if rising_edge(clk_c_i) then
      s_c_lmcdc_src <= data_c_i;
    end if;
  end process proc_c;

  data_c_o <= s_c_lmcdc_src;

  inst_ab : entity work.lm_util_cdc_bits
    generic map(g_width => 2, g_stages => 2)
    port map(clk_dst_i => clk_b_i, src_data_i => s_a_lmcdc_src, dst_data_o => ab_o);

end a_rtl;
