-- SPDX-License-Identifier: Apache-2.0
--=============================================================================
-- Module Name : tb_vu_lm_util_cdc_reset
-- Library     : lm_util_lib
-- Project     : lm_util
-- Company     : LogiMentor Srl
-------------------------------------------------------------------------------
-- Description: Testbench for lm_util_cdc_reset.
--
--  A clock with a random period, phase and jitter (seeded by g_seed) and an
--  asynchronous reset input driven at random times, unrelated to the
--  clock: pulses shorter and longer than a clock period, releases followed
--  by a new assertion before the output is released, and complete
--  assertion and release cycles.
--
--  Checks:
--   - assertion: rst_n_o goes low at the very time arst_i becomes active,
--     with no clock edge;
--   - release: rst_n_o goes high only on a rising clock edge, exactly the
--     g_stages-th after arst_i is released (an RTL simulation has no
--     metastability; in hardware it may be one edge later), and never while
--     arst_i is active;
--   - no glitch: rst_n_o never goes low while arst_i is inactive and never
--     takes a value other than '0' or '1' once arst_i has been active.
--=============================================================================

library ieee;
use ieee.std_logic_1164.all;

library vunit_lib;
context vunit_lib.vunit_context;

library lm_util_lib;
use lm_util_lib.tb_lm_cdc_pkg.all;

entity tb_vu_lm_util_cdc_reset is
  generic(
    g_stages   : natural;
    -- active level of arst_i: 0 or 1
    g_arst_lvl : natural;
    g_seed     : natural;
    g_cycles   : natural := 40;
    runner_cfg : string
    );
end tb_vu_lm_util_cdc_reset;

architecture a_tb of tb_vu_lm_util_cdc_reset is

  impure function f_clock return t_lm_clk is
    variable v_rng : t_lm_rng := f_rng_init(g_seed, 1);
    variable v_clk : t_lm_clk;
  begin
    p_rand_clk(v_rng, 2 ns, 31 ns, 10, v_clk);
    return v_clk;
  end function f_clock;

  function f_level(value : natural) return std_logic is
  begin
    if value = 0 then
      return '0';
    end if;
    return '1';
  end function f_level;

  constant C_CLK      : t_lm_clk  := f_clock;
  constant C_ACTIVE   : std_logic := f_level(g_arst_lvl);
  constant C_INACTIVE : std_logic := not C_ACTIVE;
  -- longest release: g_stages+1 edges after the release
  constant C_RELEASE  : time      := (g_stages + 1) * f_period_max(C_CLK);

  signal clk_i      : std_logic;
  signal arst_i     : std_logic := C_ACTIVE;
  signal rst_n_o    : std_logic;
  -- rising clock edges since the start, and at the last release of arst_i
  signal s_edges    : natural := 0;
  signal s_released : natural := 0;
  signal s_done     : boolean := false;

begin

  p_clk_gen(clk_i, C_CLK, g_seed, 2);

  inst_dut : entity lm_util_lib.lm_util_cdc_reset
    generic map(
      g_stages   => g_stages,
      g_arst_lvl => C_ACTIVE
      )
    port map(
      clk_i   => clk_i,
      arst_i  => arst_i,
      rst_n_o => rst_n_o
      );

  proc_edges : process (clk_i)
  begin
    if rising_edge(clk_i) then
      s_edges <= s_edges + 1;
    end if;
  end process proc_edges;

  proc_main : process
    variable v_rng   : t_lm_rng := f_rng_init(g_seed, 3);
    variable v_kind  : integer;
    variable v_delay : time;

    -- assert arst_i at a random time and check the immediate assertion
    procedure p_assert(lo, hi : time) is
    begin
      p_rand_time(v_rng, lo, hi, v_delay);
      wait for v_delay;
      arst_i <= C_ACTIVE;
      wait for 1 ps;
      check(rst_n_o = '0', "rst_n_o is " & std_logic'image(rst_n_o) & " 1 ps after the assertion");
    end procedure p_assert;

    -- release arst_i at a random time
    procedure p_release(lo, hi : time) is
    begin
      p_rand_time(v_rng, lo, hi, v_delay);
      wait for v_delay;
      arst_i     <= C_INACTIVE;
      s_released <= s_edges;
    end procedure p_release;
  begin
    test_runner_setup(runner, runner_cfg);
    info("seed=" & integer'image(g_seed) & " g_stages=" & integer'image(g_stages) &
         " g_arst_lvl=" & integer'image(g_arst_lvl));
    info("clock " & f_to_string(C_CLK));
    while test_suite loop
      if run("assert_release") then
        -- active from the start: the output must be low before any clock edge
        wait for 1 ps;
        check(rst_n_o = '0', "rst_n_o is " & std_logic'image(rst_n_o) & " at start-up with arst_i active");
        -- every cycle starts and ends with arst_i active
        for cycle in 1 to g_cycles loop
          p_rand_int(v_rng, 0, 3, v_kind);
          case v_kind is
            when 0 =>
              -- complete cycle after a short pulse (below half a period)
              p_release(1 ps, C_CLK.period / 2);
              wait until rst_n_o = '1' for C_RELEASE;
              check(rst_n_o = '1', "rst_n_o not released within " & time'image(C_RELEASE));
              p_assert(1 ps, 3 * C_CLK.period);
            when 1 =>
              -- release, then a new assertion before the output is released
              p_release(1 ps, 3 * C_CLK.period);
              p_assert(1 ps, f_period_min(C_CLK) * (g_stages - 1));
            when others =>
              -- complete cycle with a long pulse
              p_release(C_CLK.period, 5 * C_CLK.period);
              wait until rst_n_o = '1' for C_RELEASE;
              check(rst_n_o = '1', "rst_n_o not released within " & time'image(C_RELEASE));
              p_assert(1 ps, 3 * C_CLK.period);
          end case;
        end loop;
        p_release(1 ps, C_CLK.period);
        wait until rst_n_o = '1' for C_RELEASE;
        check(rst_n_o = '1', "rst_n_o not released at the end");
      end if;
    end loop;
    s_done <= true;
    test_runner_cleanup(runner);
  end process proc_main;

  proc_monitor : process (rst_n_o)
  begin
    -- (a process with a sensitivity list also runs once at initialization)
    if rst_n_o'event and not s_done then
      if rst_n_o = '0' then
        check(arst_i = C_ACTIVE, "rst_n_o went low while arst_i is inactive");
        check(arst_i'last_event = 0 ns or now = 0 ns, "rst_n_o went low " & time'image(arst_i'last_event) &
              " after the assertion of arst_i");
      elsif rst_n_o = '1' then
        check(arst_i = C_INACTIVE, "rst_n_o went high while arst_i is active");
        check(clk_i = '1' and clk_i'last_event = 0 ns, "rst_n_o went high outside a rising clock edge");
        check(s_edges - s_released = g_stages,
              "rst_n_o went high " & integer'image(s_edges - s_released) &
              " rising edges after the release, expected " & integer'image(g_stages));
      else
        check(now = 0 ns, "rst_n_o is " & std_logic'image(rst_n_o));
      end if;
    end if;
  end process proc_monitor;

end a_tb;
