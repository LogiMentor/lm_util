-- SPDX-License-Identifier: Apache-2.0
--=============================================================================
-- Module Name : lm_synth_cdc_fixture
-- Library     : lm_util_lib
-- Project     : lm_util
-- Company     : LogiMentor Srl
-------------------------------------------------------------------------------
-- Description:
--  Synthesis fixture, not part of the library: two unrelated clocks with a
--  single-bit synchronizer (clk_a_i to clk_b_i) and a 4-bit bus captured in
--  clk_b_i. The registers carry the _lmcdc_ name tokens and the
--  synchronizer attributes of every supported tool, so that
--  tools/synth/run_vendor_synth.py can check the constraint examples below
--  on all four vendors: every collection must match objects, every
--  exception must be listed (and scored by Diamond TRACE) and none may be
--  ignored or overridden.
--
--  Constraint examples (clk_a_i 10 ns, clk_b_i 7.3 ns: min(T) = 7.3 ns):
--
--   Vivado (XDC):
--     set_max_delay -datapath_only 7.300 -from [get_cells -hier -filter {NAME =~ *_lmcdc_src_reg*}] -to [get_cells -hier -filter {NAME =~ *_lmcdc_s1_reg*}]
--     set_max_delay -datapath_only 7.300 -from [get_cells -hier -filter {NAME =~ *_lmcdc_src_reg*}] -to [get_cells -hier -filter {NAME =~ *_lmcdc_dst_reg*}]
--     set_bus_skew -from [get_cells -hier -filter {NAME =~ *_lmcdc_src_reg*}] -to [get_cells -hier -filter {NAME =~ *_lmcdc_dst_reg*}] 7.300
--
--   Quartus (SDC):
--     set_max_delay -from [get_registers {*_lmcdc_src*}] -to [get_registers {*_lmcdc_s1*}] 7.300
--     set_min_delay -from [get_registers {*_lmcdc_src*}] -to [get_registers {*_lmcdc_s1*}] 0.000
--     set_max_delay -from [get_registers {*_lmcdc_src*}] -to [get_registers {*_lmcdc_dst*}] 7.300
--     set_min_delay -from [get_registers {*_lmcdc_src*}] -to [get_registers {*_lmcdc_dst*}] 0.000
--     set_max_skew -from [get_registers {*_lmcdc_src*}] -to [get_registers {*_lmcdc_dst*}] 7.300
--
--   Libero (SDC):
--     set_max_delay 7.300 -ignore_clock_latency -from [get_pins {*_lmcdc_src*/CLK}] -to [get_pins {*_lmcdc_s1*/D}]
--     set_min_delay 0.000 -ignore_clock_latency -from [get_pins {*_lmcdc_src*/CLK}] -to [get_pins {*_lmcdc_s1*/D}]
--     set_max_delay 7.300 -ignore_clock_latency -from [get_pins {*_lmcdc_src*/CLK}] -to [get_pins {*_lmcdc_dst*/D}]
--     set_min_delay 0.000 -ignore_clock_latency -from [get_pins {*_lmcdc_src*/CLK}] -to [get_pins {*_lmcdc_dst*/D}]
--
--   Diamond (LPF):
--     MAXDELAY FROM CELL "*_lmcdc_src*" TO CELL "*_lmcdc_s1*" 7.300000 ns MIN 0.000000 ns DATAPATH_ONLY;
--     MAXDELAY FROM CELL "*_lmcdc_src*" TO CELL "*_lmcdc_dst*" 7.300000 ns MIN 0.000000 ns DATAPATH_ONLY;
-------------------------------------------------------------------------------

library ieee;
use ieee.std_logic_1164.all;

entity lm_synth_cdc_fixture is
  port(
    clk_a_i  : in  std_logic;
    clk_b_i  : in  std_logic;
    bit_a_i  : in  std_logic;
    data_a_i : in  std_logic_vector(3 downto 0);
    bit_b_o  : out std_logic;
    data_b_o : out std_logic_vector(3 downto 0)
    );
end lm_synth_cdc_fixture;

architecture a_rtl of lm_synth_cdc_fixture is
  -- clk_a_i launch registers
  signal s_bit_lmcdc_src  : std_logic;
  signal s_data_lmcdc_src : std_logic_vector(3 downto 0);
  -- clk_b_i synchronizer stages and capture register
  signal s_bit_lmcdc_s1   : std_logic;
  signal s_bit_lmcdc_sn   : std_logic;
  signal s_data_lmcdc_dst : std_logic_vector(3 downto 0);

  -- Vivado
  attribute async_reg     : string;
  attribute shreg_extract : string;
  attribute keep          : string;
  attribute async_reg of s_bit_lmcdc_s1     : signal is "TRUE";
  attribute async_reg of s_bit_lmcdc_sn     : signal is "TRUE";
  attribute shreg_extract of s_bit_lmcdc_s1 : signal is "no";
  attribute shreg_extract of s_bit_lmcdc_sn : signal is "no";
  attribute keep of s_bit_lmcdc_src         : signal is "TRUE";
  attribute keep of s_data_lmcdc_src        : signal is "TRUE";

  -- Quartus
  attribute altera_attribute : string;
  attribute altera_attribute of s_bit_lmcdc_s1 : signal is
    "-name SYNCHRONIZER_IDENTIFICATION FORCED; -name AUTO_SHIFT_REGISTER_RECOGNITION OFF; " &
    "-name DONT_MERGE_REGISTER ON; -name PRESERVE_REGISTER ON";
  attribute altera_attribute of s_bit_lmcdc_sn : signal is
    "-name AUTO_SHIFT_REGISTER_RECOGNITION OFF; -name DONT_MERGE_REGISTER ON; -name PRESERVE_REGISTER ON";
  attribute altera_attribute of s_bit_lmcdc_src : signal is
    "-name DONT_MERGE_REGISTER ON; -name PRESERVE_REGISTER ON";
  attribute altera_attribute of s_data_lmcdc_src : signal is
    "-name DONT_MERGE_REGISTER ON; -name PRESERVE_REGISTER ON";
  attribute altera_attribute of s_data_lmcdc_dst : signal is
    "-name DONT_MERGE_REGISTER ON; -name PRESERVE_REGISTER ON";

  -- Synplify Pro (Libero, Diamond) and Lattice LSE
  attribute syn_preserve       : boolean;
  attribute syn_srlstyle       : string;
  attribute syn_allow_retiming : boolean;
  attribute syn_replicate      : boolean;
  attribute syn_preserve of s_bit_lmcdc_src        : signal is true;
  attribute syn_preserve of s_data_lmcdc_src       : signal is true;
  attribute syn_preserve of s_bit_lmcdc_s1         : signal is true;
  attribute syn_preserve of s_bit_lmcdc_sn         : signal is true;
  attribute syn_preserve of s_data_lmcdc_dst       : signal is true;
  attribute syn_srlstyle of s_bit_lmcdc_s1         : signal is "registers";
  attribute syn_srlstyle of s_bit_lmcdc_sn         : signal is "registers";
  attribute syn_allow_retiming of s_bit_lmcdc_src  : signal is false;
  attribute syn_allow_retiming of s_data_lmcdc_src : signal is false;
  attribute syn_allow_retiming of s_bit_lmcdc_s1   : signal is false;
  attribute syn_allow_retiming of s_bit_lmcdc_sn   : signal is false;
  attribute syn_allow_retiming of s_data_lmcdc_dst : signal is false;
  attribute syn_replicate of s_bit_lmcdc_src       : signal is false;
  attribute syn_replicate of s_data_lmcdc_src      : signal is false;
  attribute syn_replicate of s_bit_lmcdc_s1        : signal is false;
  attribute syn_replicate of s_bit_lmcdc_sn        : signal is false;
  attribute syn_replicate of s_data_lmcdc_dst      : signal is false;
  -- no synchronizer stage in an I/O register, also when it drives or is
  -- driven by a top-level port (Synplify for Lattice packs it otherwise)
  attribute syn_useioff : boolean;
  attribute syn_useioff of s_bit_lmcdc_s1          : signal is false;
  attribute syn_useioff of s_bit_lmcdc_sn          : signal is false;
begin

  proc_src : process (clk_a_i)
  begin
    if rising_edge(clk_a_i) then
      s_bit_lmcdc_src  <= bit_a_i;
      s_data_lmcdc_src <= data_a_i;
    end if;
  end process proc_src;

  proc_dst : process (clk_b_i)
  begin
    if rising_edge(clk_b_i) then
      s_bit_lmcdc_s1   <= s_bit_lmcdc_src;
      s_bit_lmcdc_sn   <= s_bit_lmcdc_s1;
      s_data_lmcdc_dst <= s_data_lmcdc_src;
    end if;
  end process proc_dst;

  bit_b_o  <= s_bit_lmcdc_sn;
  data_b_o <= s_data_lmcdc_dst;
end a_rtl;
