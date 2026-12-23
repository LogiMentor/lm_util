-- SPDX-License-Identifier: Apache-2.0
--=============================================================================
-- Module Name : lm_synth_cdc_bits
-- Library     : lm_util_lib
-- Project     : lm_util
-- Company     : LogiMentor Srl
-------------------------------------------------------------------------------
-- Description:
--  Synthesis fixture, not part of the library: lm_util_cdc_bits as a
--  consumer uses it, between two unrelated clocks.
--   - inst_bus: four bits from the consumer launch register
--     s_data_lmcdc_src (clk_a_i, rule R154) into clk_b_i, two stages.
--   - inst_pad: one asynchronous input pin into clk_b_i, three stages.
--  Both outputs drive output pins directly and inst_pad's first stage is
--  driven by an input pin, so a tool that packs registers next to the pins
--  into I/O registers would do it here. s_data_a keeps the launch register
--  away from the input pins.
-------------------------------------------------------------------------------

library ieee;
use ieee.std_logic_1164.all;

entity lm_synth_cdc_bits is
  port(
    clk_a_i  : in  std_logic;
    clk_b_i  : in  std_logic;
    data_a_i : in  std_logic_vector(3 downto 0);
    bit_i    : in  std_logic;
    data_b_o : out std_logic_vector(3 downto 0);
    bit_b_o  : out std_logic
    );
end lm_synth_cdc_bits;

architecture a_rtl of lm_synth_cdc_bits is
  signal s_data_a         : std_logic_vector(3 downto 0);
  -- consumer launch register of inst_bus
  signal s_data_lmcdc_src : std_logic_vector(3 downto 0);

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

  -- _lmcdc_src: launch register
  attribute keep of s_data_lmcdc_src               : signal is "TRUE";
  attribute altera_attribute of s_data_lmcdc_src   : signal is "-name DONT_MERGE_REGISTER ON; -name PRESERVE_REGISTER ON";
  attribute syn_preserve of s_data_lmcdc_src       : signal is true;
  attribute syn_allow_retiming of s_data_lmcdc_src : signal is false;
  attribute syn_replicate of s_data_lmcdc_src      : signal is false;
begin

  proc_a : process (clk_a_i)
  begin
    if rising_edge(clk_a_i) then
      s_data_a         <= data_a_i;
      s_data_lmcdc_src <= s_data_a;
    end if;
  end process proc_a;

  inst_bus : entity work.lm_util_cdc_bits
    generic map(
      g_width  => 4,
      g_stages => 2
      )
    port map(
      clk_dst_i  => clk_b_i,
      src_data_i => s_data_lmcdc_src,
      dst_data_o => data_b_o
      );

  inst_pad : entity work.lm_util_cdc_bits
    generic map(
      g_width  => 1,
      g_stages => 3
      )
    port map(
      clk_dst_i     => clk_b_i,
      src_data_i(0) => bit_i,
      dst_data_o(0) => bit_b_o
      );

end a_rtl;
