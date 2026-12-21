-- SPDX-License-Identifier: Apache-2.0
--=============================================================================
-- Module Name : tb_vu_lm_util_cdc_bits
-- Library     : lm_util_lib
-- Project     : lm_util
-- Company     : LogiMentor Srl
-------------------------------------------------------------------------------
-- Description: Testbench for lm_util_cdc_bits.
--
--  Two unrelated clocks with a random period, phase and jitter (seeded by
--  g_seed): the source clock is faster than the destination clock when
--  g_src_fast is true, slower otherwise. A launch register in the source
--  domain takes a new random value at random source edges and holds it
--  longer than the latency bound, as the unit requires.
--
--  Checks:
--   - latency: an output bit changes on the g_stages-th rising destination
--     edge after the change of the launch register, exactly (an RTL
--     simulation has no metastability); a destination edge at the very
--     time of the change does not sample the new value and is not counted;
--   - every output bit has the new value g_stages+1 destination periods
--     (with jitter) after the change;
--   - no spurious value: an output bit only ever changes to the current
--     value of its source bit (the stages start undefined, 'U', and are
--     not reset);
--   - every output change happens on a rising destination edge.
--=============================================================================

library ieee;
use ieee.std_logic_1164.all;

library vunit_lib;
context vunit_lib.vunit_context;

library lm_util_lib;
use lm_util_lib.tb_lm_cdc_pkg.all;

entity tb_vu_lm_util_cdc_bits is
  generic(
    g_width    : natural;
    g_stages   : natural;
    g_src_fast : boolean;
    g_seed     : natural;
    g_changes  : natural := 40;
    runner_cfg : string
    );
end tb_vu_lm_util_cdc_bits;

architecture a_tb of tb_vu_lm_util_cdc_bits is

  -- clock ranges: the fast clock in 2 to 7 ns, the slow one in 9 to 31 ns
  impure function f_clocks return t_lm_clk_pair is
    variable v_rng  : t_lm_rng := f_rng_init(g_seed, 1);
    variable v_fast : t_lm_clk;
    variable v_slow : t_lm_clk;
  begin
    p_rand_clk(v_rng, 2 ns, 7 ns, 10, v_fast);
    p_rand_clk(v_rng, 9 ns, 31 ns, 10, v_slow);
    if g_src_fast then
      return (src => v_fast, dst => v_slow);
    else
      return (src => v_slow, dst => v_fast);
    end if;
  end function f_clocks;

  constant C_CLOCKS : t_lm_clk_pair := f_clocks;
  constant C_SRC    : t_lm_clk      := C_CLOCKS.src;
  constant C_DST    : t_lm_clk      := C_CLOCKS.dst;
  -- longest latency of one change
  constant C_LAT_MAX : time := (g_stages + 1) * f_period_max(C_DST);

  signal clk_src_i  : std_logic;
  signal clk_dst_i  : std_logic;
  -- launch register of the testbench (source domain)
  signal s_src      : std_logic_vector(g_width-1 downto 0) := (others => '0');
  signal dst_data_o : std_logic_vector(g_width-1 downto 0);
  -- rising destination edges since the start, and at the last change of
  -- s_src; s_coincident: a destination edge at the time of that change
  signal s_dst_edges  : natural := 0;
  signal s_chg_edges  : natural := 0;
  signal s_coincident : boolean := false;
  signal s_changed    : boolean := false;
  signal s_done       : boolean := false;

begin

  p_clk_gen(clk_src_i, C_SRC, g_seed, 2);
  p_clk_gen(clk_dst_i, C_DST, g_seed, 3);

  inst_dut : entity lm_util_lib.lm_util_cdc_bits
    generic map(
      g_width  => g_width,
      g_stages => g_stages
      )
    port map(
      clk_dst_i  => clk_dst_i,
      src_data_i => s_src,
      dst_data_o => dst_data_o
      );

  proc_edges : process (clk_dst_i)
  begin
    if rising_edge(clk_dst_i) then
      s_dst_edges <= s_dst_edges + 1;
    end if;
  end process proc_edges;

  proc_main : process
    variable v_rng   : t_lm_rng := f_rng_init(g_seed, 4);
    variable v_value : integer;
    variable v_next  : std_logic_vector(g_width-1 downto 0);
    variable v_hold  : time;
    variable v_end   : time;
  begin
    test_runner_setup(runner, runner_cfg);
    info("seed=" & integer'image(g_seed) & " g_width=" & integer'image(g_width) &
         " g_stages=" & integer'image(g_stages));
    info("source " & f_to_string(C_SRC));
    info("destination " & f_to_string(C_DST));
    while test_suite loop
      if run("random_levels") then
        -- the outputs settle from 'U' to the initial source value
        wait for C_LAT_MAX + C_DST.phase;
        check(dst_data_o = s_src, "initial value not synchronized");
        for change in 1 to g_changes loop
          -- a new value, different in at least one bit
          loop
            for i in v_next'range loop
              p_rand_int(v_rng, 0, 1, v_value);
              if v_value = 1 then
                v_next(i) := '1';
              else
                v_next(i) := '0';
              end if;
            end loop;
            exit when v_next /= s_src;
          end loop;
          wait until rising_edge(clk_src_i);
          s_src        <= v_next;
          s_changed    <= true;
          s_chg_edges  <= s_dst_edges;
          s_coincident <= clk_dst_i = '1' and clk_dst_i'last_event = 0 ns;
          -- hold longer than the latency bound, plus a random part
          p_rand_time(v_rng, 0 ns, 3 * f_period_max(C_DST), v_hold);
          v_end := now + C_LAT_MAX + v_hold;
          -- latency: no output change before C_LAT_MIN, all bits at C_LAT_MAX
          wait for C_LAT_MAX;
          check(dst_data_o = v_next, "change " & integer'image(change) & ": output " &
                to_string(dst_data_o) & " expected " & to_string(v_next) & " after " &
                time'image(C_LAT_MAX));
          wait for v_end - now;
        end loop;
      end if;
    end loop;
    s_done <= true;
    test_runner_cleanup(runner);
  end process proc_main;

  -- every output change: on a destination edge, to the current source
  -- value, and not before the minimum latency after the last source change
  proc_monitor : process (dst_data_o)
    -- previous output value (an indexed 'last_value is not used: GHDL 6.0.0
    -- stops with an internal error on it)
    variable v_last  : std_logic_vector(g_width-1 downto 0) := (others => 'U');
    variable v_edges : natural;
  begin
    -- (a process with a sensitivity list also runs once at initialization)
    if dst_data_o'event and not s_done then
      for i in dst_data_o'range loop
        if dst_data_o(i) /= v_last(i) then
          check(dst_data_o(i) = s_src(i), "bit " & integer'image(i) & " changed to " &
                std_logic'image(dst_data_o(i)) & ", source is " & std_logic'image(s_src(i)));
        end if;
      end loop;
      check(clk_dst_i = '1' and clk_dst_i'last_event = 0 ns, "output changed outside a rising destination edge");
      if s_changed then
        if s_coincident then
          v_edges := g_stages + 1;
        else
          v_edges := g_stages;
        end if;
        check(s_dst_edges - s_chg_edges = v_edges, "output changed " & integer'image(s_dst_edges - s_chg_edges) &
              " destination edges after the source, expected " & integer'image(v_edges));
      end if;
    end if;
    v_last := dst_data_o;
  end process proc_monitor;

end a_tb;
