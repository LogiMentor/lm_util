# SPDX-License-Identifier: Apache-2.0
create_clock -name clk_clk_a_i -period 10.000 [get_ports {clk_a_i}]
create_clock -name clk_clk_b_i -period 7.300 [get_ports {clk_b_i}]
set_max_delay 7.300 -ignore_clock_latency -from [get_clocks {clk_clk_a_i}] -to [get_pins {*_lmcdc_s1*/D}]
set_min_delay 0.000 -ignore_clock_latency -from [get_clocks {clk_clk_a_i}] -to [get_pins {*_lmcdc_s1*/D}]
set_max_delay 7.300 -ignore_clock_latency -from [get_clocks {clk_clk_b_i}] -to [get_pins {*_lmcdc_s1*/D}]
set_min_delay 0.000 -ignore_clock_latency -from [get_clocks {clk_clk_b_i}] -to [get_pins {*_lmcdc_s1*/D}]
