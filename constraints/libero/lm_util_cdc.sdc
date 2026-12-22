# SPDX-License-Identifier: Apache-2.0
#
# LogiMentor CDC constraints for Microchip Libero SoC (SmartTime): template
# for the lm_util_cdc_* units and their renamed copies (coding standard R150
# to R156, constraints/README.md).
#
# Use exactly one LogiMentor CDC constraint file per vendor in a design, the
# newest among the copied units. The pins are selected by their _lmcdc_
# name tokens only, never by library, entity or instance names. SmartTime
# has no procedural constraint form, so the values are set by the consumer:
#
#  1. Keep the sections of the roles that the design uses (constraints/
#     README.md lists the roles of each lm_util_cdc unit) and delete the
#     others.
#  2. Replace <max_delay_ns> of each section with the smallest min(T_src,
#     T_dst) of its crossings: from _lmcdc_src to _lmcdc_s1 for s1, from
#     _lmcdc_src to _lmcdc_dst for dst.
#
# Sections s1 and dst start at the clock pins of the _lmcdc_src launch
# registers, never at a clock: a clock that launches no crossing gets no
# requirement, and neither does an _lmcdc_s1 driven by an input pin (R154),
# which has no launch register. In a design whose _lmcdc_s1 stages are all
# driven by input pins (no _lmcdc_src at all), delete section s1: its
# -from collection would be empty, which SmartTime reports as an error.
#
# SmartTime has no register-to-register skew constraint: the window
# [0, max_delay] bounds the skew between the bits of a group to
# <max_delay_ns>, a conservative bound for Gray and handshake transfers. No
# clock groups and no false path may cut a clock pair with _lmcdc_
# crossings. Pins are written <cell>/<pin>: the <cell>:<pin> form is an SDC
# error that stops place and route.
#
# Include it after the SDC file that defines the clocks, for place and route
# and timing verification:
#   create_links -sdc lm_util_cdc.sdc
#   organize_tool_files -tool {PLACEROUTE} -file lm_util_cdc.sdc ... -input_type {constraint}
#   organize_tool_files -tool {VERIFYTIMING} -file lm_util_cdc.sdc ... -input_type {constraint}
#
# Lines between "# lmcdc section: <role>" and "# lmcdc section end" belong
# to that role; tools/synth/run_vendor_synth.py fills in the placeholders
# the same way for its test cases.

# lmcdc section: s1
set_max_delay <max_delay_ns> -ignore_clock_latency -from [get_pins {*_lmcdc_src*/CLK}] -to [get_pins {*_lmcdc_s1*/D}]
set_min_delay 0.000 -ignore_clock_latency -from [get_pins {*_lmcdc_src*/CLK}] -to [get_pins {*_lmcdc_s1*/D}]
# lmcdc section end

# lmcdc section: dst
set_max_delay <max_delay_ns> -ignore_clock_latency -from [get_pins {*_lmcdc_src*/CLK}] -to [get_pins {*_lmcdc_dst*/D}]
set_min_delay 0.000 -ignore_clock_latency -from [get_pins {*_lmcdc_src*/CLK}] -to [get_pins {*_lmcdc_dst*/D}]
# lmcdc section end

# lmcdc section: rst
# reset synchronizers: assertion only, to the asynchronous pins
set_false_path -to [get_pins {*_lmcdc_rst*/ALn}]
# lmcdc section end
