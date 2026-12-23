--=============================================================================
-- Module Name : lm_util_cdc_reset
-- Library     : lm_util_lib
-- Project     : lm_util
-- Company     : LogiMentor Srl
-------------------------------------------------------------------------------
-- Description:
--  Reset synchronizer: asynchronous assertion, synchronous release.
--  arst_i (active at g_arst_lvl) may come from a pad or from any clock
--  domain. rst_n_o, active low, goes low as soon as arst_i is active, with
--  no clock edge needed, and goes high on the g_stages-th rising edge of
--  clk_i after arst_i is released (one edge later when the release is too
--  close to an edge). rst_n_o is driven by the last stage, a register of
--  the clk_i domain: use it as the asynchronous or synchronous reset of the
--  clk_i logic, whose recovery and removal paths stay timed.
--
--  Constraints (rule R153): the only cut is a false path to the
--  asynchronous clear pins of the _lmcdc_rst stages, never from their
--  outputs. The LogiMentor CDC constraint files (constraints/<vendor>/)
--  hold it for Vivado, Quartus and Libero; Diamond needs no preference with
--  BLOCK ASYNCPATHS in the project LPF (see the files for related clocks).
--
--  Lattice Diamond: GSR inference must be off (strategy map_infer_gsr =
--  False, lse_force_gsr = No, syn_force_gsr = False). Otherwise Map may
--  move arst_i or rst_n_o onto the global set/reset network, which TRACE
--  does not time.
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

entity lm_util_cdc_reset is
  generic(
    -- synchronizer flip-flops, 2 to 8
    g_stages   : natural;
    -- active level of arst_i
    g_arst_lvl : std_logic
    );
  port(
    -- clock of the domain that receives the reset
    clk_i   : in  std_logic;
    -- asynchronous reset, active at g_arst_lvl
    arst_i  : in  std_logic;
    -- synchronized reset, active low, clk_i domain
    rst_n_o : out std_logic
    );
end lm_util_cdc_reset;

architecture a_rtl of lm_util_cdc_reset is
  -- stage 0 first; the last stage drives rst_n_o
  signal s_rst_lmcdc_rst : std_logic_vector(g_stages-1 downto 0);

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

  -- _lmcdc_rst: reset synchronizer stages
  attribute async_reg of s_rst_lmcdc_rst          : signal is "TRUE";
  attribute shreg_extract of s_rst_lmcdc_rst      : signal is "no";
  attribute iob of s_rst_lmcdc_rst                : signal is "FALSE";
  attribute altera_attribute of s_rst_lmcdc_rst   : signal is
    "-name SYNCHRONIZER_IDENTIFICATION FORCED_IF_ASYNCHRONOUS; -name AUTO_SHIFT_REGISTER_RECOGNITION OFF; " &
    "-name DONT_MERGE_REGISTER ON; -name PRESERVE_REGISTER ON";
  attribute syn_preserve of s_rst_lmcdc_rst       : signal is true;
  attribute syn_srlstyle of s_rst_lmcdc_rst       : signal is "registers";
  attribute syn_allow_retiming of s_rst_lmcdc_rst : signal is false;
  attribute syn_replicate of s_rst_lmcdc_rst      : signal is false;
  attribute syn_useioff of s_rst_lmcdc_rst        : signal is false;
begin

  assert g_stages >= 2 and g_stages <= 8
    report "lm_util_cdc_reset: g_stages must be in range 2 to 8"
    severity failure;

  proc_sync : process (clk_i, arst_i)
  begin
    if arst_i = g_arst_lvl then
      s_rst_lmcdc_rst <= (others => '0');
    elsif rising_edge(clk_i) then
      s_rst_lmcdc_rst <= s_rst_lmcdc_rst(g_stages-2 downto 0) & '1';
    end if;
  end process proc_sync;

  rst_n_o <= s_rst_lmcdc_rst(g_stages-1);

end a_rtl;
