--=============================================================================
-- Module Name : lm_util_cdc_bits
-- Library     : lm_util_lib
-- Project     : lm_util
-- Company     : LogiMentor Srl
-------------------------------------------------------------------------------
-- Description:
--  Per-bit multi-flop synchronizer: each bit of src_data_i crosses into the
--  clk_dst_i domain through g_stages flip-flops of its own.
--
--  Use it for levels, quasi-static flags and slow single-bit signals only.
--  The bits are synchronized independently: when several bits change
--  together, the output may show them changing on different clk_dst_i
--  edges, so a bus or a counter needs a Gray-code or handshake crossing
--  instead (lm_util_cdc_gray and lm_util_cdc_handshake are planned, not yet
--  in lm_util). A level must stay stable for at least
--  two clk_dst_i periods to be seen.
--
--  Latency: g_stages clk_dst_i edges after the input changes, one more
--  when the change is too close to an edge (metastability resolution).
--
--  Clock and reset: clk_dst_i only. The synchronizer stages have no reset
--  (they settle within g_stages edges of a running clock); the outputs are
--  undefined until then.
--
--  Launch register (rule R154): every bit of src_data_i must come directly
--  from a register of the source domain, with no logic in between. That
--  register belongs to the consumer: name it s_<name>_lmcdc_src and give it
--  the _lmcdc_src attribute set (Vivado keep "TRUE", see the coding
--  standard). The LogiMentor CDC constraint files (constraints/<vendor>/)
--  then bound every path from it to the first stage, whatever the library,
--  entity or instance names. The one exception is an asynchronous signal
--  from outside the FPGA, which may come directly from an input pin.
--
--  Stages: 2 is the normal choice, 3 for high clock rates or tight MTBF
--  requirements (g_stages in 2 to 8).
--
--  Copy and rename (rules R150 to R156): rename the library, entity and file
--  only; keep the _lmcdc_ signal names and the attribute block, and record
--  the origin repository and commit in this header.
-------------------------------------------------------------------------------
-- Copyright 2026 LogiMentor Srl
--
-- SPDX-License-Identifier: Apache-2.0
--
-- Licensed under the Apache License, Version 2.0 (the "License");
-- you may not use this file except in compliance with the License.
-- You may obtain a copy of the License at
--
--     http://www.apache.org/licenses/LICENSE-2.0
--
-- Unless required by applicable law or agreed to in writing, software
-- distributed under the License is distributed on an "AS IS" BASIS,
-- WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
-- See the License for the specific language governing permissions and
-- limitations under the License.
--=============================================================================

library ieee;
use ieee.std_logic_1164.all;

entity lm_util_cdc_bits is
  generic(
    -- number of bits, 1 to 1024
    g_width  : natural;
    -- synchronizer flip-flops per bit, 2 to 8
    g_stages : natural
    );
  port(
    -- destination clock
    clk_dst_i  : in  std_logic;
    -- bits from launch registers of the source domain
    src_data_i : in  std_logic_vector(g_width-1 downto 0);
    -- synchronized bits, clk_dst_i domain
    dst_data_o : out std_logic_vector(g_width-1 downto 0)
    );
end lm_util_cdc_bits;

architecture a_rtl of lm_util_cdc_bits is
  -- the stages after the first one, oldest last
  type t_stages is array (0 to g_stages-2) of std_logic_vector(g_width-1 downto 0);

  signal s_data_lmcdc_s1 : std_logic_vector(g_width-1 downto 0);
  signal s_data_lmcdc_sn : t_stages;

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

  -- _lmcdc_s1: first synchronizer stage
  attribute async_reg of s_data_lmcdc_s1          : signal is "TRUE";
  attribute shreg_extract of s_data_lmcdc_s1      : signal is "no";
  attribute iob of s_data_lmcdc_s1                : signal is "FALSE";
  attribute altera_attribute of s_data_lmcdc_s1   : signal is
    "-name SYNCHRONIZER_IDENTIFICATION FORCED; -name AUTO_SHIFT_REGISTER_RECOGNITION OFF; " &
    "-name DONT_MERGE_REGISTER ON; -name PRESERVE_REGISTER ON";
  attribute syn_preserve of s_data_lmcdc_s1       : signal is true;
  attribute syn_srlstyle of s_data_lmcdc_s1       : signal is "registers";
  attribute syn_allow_retiming of s_data_lmcdc_s1 : signal is false;
  attribute syn_replicate of s_data_lmcdc_s1      : signal is false;
  attribute syn_useioff of s_data_lmcdc_s1        : signal is false;

  -- _lmcdc_sn: further synchronizer stages
  attribute async_reg of s_data_lmcdc_sn          : signal is "TRUE";
  attribute shreg_extract of s_data_lmcdc_sn      : signal is "no";
  attribute iob of s_data_lmcdc_sn                : signal is "FALSE";
  attribute altera_attribute of s_data_lmcdc_sn   : signal is
    "-name AUTO_SHIFT_REGISTER_RECOGNITION OFF; -name DONT_MERGE_REGISTER ON; -name PRESERVE_REGISTER ON";
  attribute syn_preserve of s_data_lmcdc_sn       : signal is true;
  attribute syn_srlstyle of s_data_lmcdc_sn       : signal is "registers";
  attribute syn_allow_retiming of s_data_lmcdc_sn : signal is false;
  attribute syn_replicate of s_data_lmcdc_sn      : signal is false;
  attribute syn_useioff of s_data_lmcdc_sn        : signal is false;
begin

  assert g_width >= 1 and g_width <= 1024
    report "lm_util_cdc_bits: g_width must be in range 1 to 1024"
    severity failure;
  assert g_stages >= 2 and g_stages <= 8
    report "lm_util_cdc_bits: g_stages must be in range 2 to 8"
    severity failure;

  -- outside the range the chain is not built, so that the assertion above
  -- reports the error instead of an index out of bounds
  gen_sync : if g_stages >= 2 and g_stages <= 8 generate
    proc_sync : process (clk_dst_i)
      -- the stage before stage i (no null range when g_stages = 2)
      variable v_prev : std_logic_vector(g_width-1 downto 0);
    begin
      if rising_edge(clk_dst_i) then
        s_data_lmcdc_s1 <= src_data_i;
        v_prev          := s_data_lmcdc_s1;
        for i in 0 to g_stages-2 loop
          s_data_lmcdc_sn(i) <= v_prev;
          v_prev             := s_data_lmcdc_sn(i);
        end loop;
      end if;
    end process proc_sync;

    dst_data_o <= s_data_lmcdc_sn(g_stages-2);
  end generate gen_sync;

end a_rtl;
