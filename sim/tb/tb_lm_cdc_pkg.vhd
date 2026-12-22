-- SPDX-License-Identifier: Apache-2.0
--=============================================================================
-- Module Name : tb_lm_cdc_pkg
-- Library     : lm_util_lib
-- Project     : lm_util
-- Company     : LogiMentor Srl
-------------------------------------------------------------------------------
-- Description: Testbench utilities for the clock-domain crossing units.
--
--  Seeded random numbers (ieee.math_real.uniform) and clocks with a random
--  period, phase and jitter. Every random choice derives from one seed and
--  a stream number, so a failing configuration is reproduced by running it
--  again with the seed it prints.
--
--  A clock (t_lm_clk) has a nominal period, the time of its first rising
--  edge (phase) and a jitter: every half period deviates from period/2 by
--  a uniform random amount in [-jitter, +jitter]. Any single period is
--  therefore within [period - 2*jitter, period + 2*jitter].
--=============================================================================

library ieee;
use ieee.std_logic_1164.all;
use ieee.math_real.all;

package tb_lm_cdc_pkg is

  -- state of the uniform generator of ieee.math_real
  type t_lm_rng is record
    seed1 : positive;
    seed2 : positive;
  end record;

  type t_lm_clk is record
    period : time;
    phase  : time;
    jitter : time;
  end record;

  -- the two clocks of a crossing
  type t_lm_clk_pair is record
    src : t_lm_clk;
    dst : t_lm_clk;
  end record;

  -- generator state for one seed and one stream (independent sequences for
  -- the processes of a testbench)
  function f_rng_init(seed : natural; stream : natural) return t_lm_rng;

  -- uniform real in (0, 1)
  procedure p_rand(variable rng : inout t_lm_rng; variable value : out real);

  -- uniform integer in [lo, hi]
  procedure p_rand_int(variable rng : inout t_lm_rng; lo, hi : integer; variable value : out integer);

  -- uniform time in [lo, hi], 1 ps resolution
  procedure p_rand_time(variable rng : inout t_lm_rng; lo, hi : time; variable value : out time);

  -- random clock: period in [period_lo, period_hi], phase in [0, period),
  -- jitter up to jitter_pct percent of the half period, rounded down to
  -- whole picoseconds
  procedure p_rand_clk(
    variable rng       : inout t_lm_rng;
    period_lo          : time;
    period_hi          : time;
    jitter_pct         : natural;
    variable clk       : out t_lm_clk
  );

  -- shortest and longest single period of a clock
  function f_period_min(clk : t_lm_clk) return time;
  function f_period_max(clk : t_lm_clk) return time;

  function f_to_string(clk : t_lm_clk) return string;

  -- drive a clock forever: '0' until the phase, then a rising edge every
  -- period with the jitter of the configuration (seeded by seed and stream)
  procedure p_clk_gen(
    signal clk      : out std_logic;
    constant cfg    : in  t_lm_clk;
    constant seed   : in  natural;
    constant stream : in  natural
  );

end package tb_lm_cdc_pkg;

package body tb_lm_cdc_pkg is

  function f_rng_init(seed : natural; stream : natural) return t_lm_rng is
    variable v_rng : t_lm_rng;
  begin
    -- uniform needs seed1 in 1 to 2147483562 and seed2 in 1 to 2147483398
    v_rng.seed1 := 1 + (seed mod 2147483561);
    v_rng.seed2 := 1 + ((stream * 7919 + 104729) mod 2147483397);
    return v_rng;
  end function f_rng_init;

  procedure p_rand(variable rng : inout t_lm_rng; variable value : out real) is
    variable v_s1 : positive := rng.seed1;
    variable v_s2 : positive := rng.seed2;
    variable v_r  : real;
  begin
    uniform(v_s1, v_s2, v_r);
    rng.seed1 := v_s1;
    rng.seed2 := v_s2;
    value     := v_r;
  end procedure p_rand;

  procedure p_rand_int(variable rng : inout t_lm_rng; lo, hi : integer; variable value : out integer) is
    variable v_r : real;
    variable v_i : integer;
  begin
    assert lo <= hi report "p_rand_int: lo > hi" severity failure;
    p_rand(rng, v_r);
    v_i := lo + integer(floor(v_r * real(hi - lo + 1)));
    if v_i > hi then
      v_i := hi;
    end if;
    value := v_i;
  end procedure p_rand_int;

  procedure p_rand_time(variable rng : inout t_lm_rng; lo, hi : time; variable value : out time) is
    variable v_ps : integer;
  begin
    p_rand_int(rng, lo / 1 ps, hi / 1 ps, v_ps);
    value := v_ps * 1 ps;
  end procedure p_rand_time;

  procedure p_rand_clk(
    variable rng       : inout t_lm_rng;
    period_lo          : time;
    period_hi          : time;
    jitter_pct         : natural;
    variable clk       : out t_lm_clk
  ) is
    variable v_period : time;
    variable v_phase  : time;
  begin
    assert jitter_pct < 50 report "p_rand_clk: jitter_pct must be below 50" severity failure;
    -- an even number of ps, so that the half period is exact
    p_rand_time(rng, period_lo, period_hi, v_period);
    v_period   := (v_period / 2 ps) * 2 ps;
    p_rand_time(rng, 0 ps, v_period - 1 ps, v_phase);
    clk.period := v_period;
    clk.phase  := v_phase;
    -- whole picoseconds, like every random time: the half periods and the
    -- bounds of f_period_min and f_period_max are then exact
    clk.jitter := (((v_period / 2 ps) * jitter_pct) / 100) * 1 ps;
  end procedure p_rand_clk;

  function f_period_min(clk : t_lm_clk) return time is
  begin
    return clk.period - 2 * clk.jitter;
  end function f_period_min;

  function f_period_max(clk : t_lm_clk) return time is
  begin
    return clk.period + 2 * clk.jitter;
  end function f_period_max;

  function f_to_string(clk : t_lm_clk) return string is
  begin
    return "period=" & time'image(clk.period) & " phase=" & time'image(clk.phase) &
      " jitter=" & time'image(clk.jitter);
  end function f_to_string;

  procedure p_clk_gen(
    signal clk      : out std_logic;
    constant cfg    : in  t_lm_clk;
    constant seed   : in  natural;
    constant stream : in  natural
  ) is
    variable v_rng  : t_lm_rng := f_rng_init(seed, stream);
    variable v_half : time;
  begin
    clk <= '0';
    if cfg.phase > 0 ps then
      wait for cfg.phase;
    end if;
    loop
      clk <= '1';
      p_rand_time(v_rng, cfg.period / 2 - cfg.jitter, cfg.period / 2 + cfg.jitter, v_half);
      wait for v_half;
      clk <= '0';
      p_rand_time(v_rng, cfg.period / 2 - cfg.jitter, cfg.period / 2 + cfg.jitter, v_half);
      wait for v_half;
    end loop;
  end procedure p_clk_gen;

end package body tb_lm_cdc_pkg;
