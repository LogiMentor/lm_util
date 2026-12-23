# SPDX-License-Identifier: Apache-2.0
#
# LogiMentor CDC constraints for AMD Vivado: lm_util_cdc_* units and their
# renamed copies (coding standard R150 to R156, constraints/README.md).
#
# Use exactly one LogiMentor CDC constraint file per vendor in a design, the
# newest among the copied units. The file selects registers by their
# _lmcdc_ name tokens only, never by library, entity or instance names, and
# computes every value from the clocks of each crossing:
#
#  - a set_max_delay -datapath_only from the _lmcdc_src launch registers
#    (or any other register of another clock) into each group of _lmcdc_s1
#    (ASYNC_REG) and _lmcdc_dst registers;
#  - a set_bus_skew from each multi-bit _lmcdc_src group to the _lmcdc_s1
#    and _lmcdc_dst registers it drives, per destination clock set;
#  - a set_false_path to the CLR and PRE pins of the _lmcdc_rst stages
#    (asynchronous assertion), never from their outputs.
#
# The bound is min(T) over every clock of the crossing: a register reached
# by several clocks (a multiplexed clock) counts with all of them, and the
# log names the set ("clk_a+clk_b"). A group is the set of bits of one
# register signal of one instance. An input port driving a first stage is
# logged as "input_port" and gets no delay requirement (R154); a port
# driving an _lmcdc_dst, a register that no clock reaches, or an _lmcdc_s1
# without ASYNC_REG stops the file with an "lmcdc:" error that names the
# registers, before any constraint is applied. Registers of the same clock
# are logged as "same_clock" and left to the clock constraint. No clock
# groups and no false path may cut a clock pair with _lmcdc_ crossings: they
# override the delays without an error (TIMING-24).
#
# Include it as an unmanaged Tcl constraint file, read after the clocks are
# defined, for implementation only:
#   add_files -fileset constrs_1 lm_util_cdc.tcl
#   set_property used_in_synthesis false [get_files lm_util_cdc.tcl]
#   set_property processing_order LATE [get_files lm_util_cdc.tcl]
# or, in a non-project flow after synth_design: read_xdc -unmanaged lm_util_cdc.tcl
# ::lmcdc::log lists the applied constraints, one entry per command.

namespace eval ::lmcdc {
  variable log {}

  # the token registers of a role, selected by the leaf name of the cell
  # only (<signal>_reg[i][j], after the last "/" or generate "."), so that a
  # wrapper or instance whose name contains a token adds nothing (R150)
  proc token_cells {role} {
    set result {}
    set re [format {(^|[/.])[A-Za-z0-9_]*_lmcdc_%s_reg(\[[0-9]+\])*$} $role]
    foreach cell [get_cells -hier -quiet -filter "IS_SEQUENTIAL && NAME =~ *_lmcdc_${role}_reg*"] {
      if {[regexp $re [get_property NAME $cell]]} { lappend result $cell }
    }
    return $result
  }

  # register cells grouped by signal: <hierarchy>/<signal>_reg[i][j] -> <hierarchy>/<signal>
  proc groups {cells} {
    set result [dict create]
    foreach cell $cells {
      regsub {_reg(\[[0-9]+\])*$} [get_property NAME $cell] {} base
      dict lappend result $base $cell
    }
    return $result
  }

  # every clock that reaches the clock pins of the cells (sorted names);
  # a multiplexed clock gives several
  proc clocks_of {cells} {
    set names {}
    foreach clock [get_clocks -quiet -of_objects [get_pins -quiet -of_objects $cells -filter {IS_CLOCK}]] {
      lappend names [get_property NAME $clock]
    }
    return [lsort -unique $names]
  }

  # the most conservative bound: the shortest period of all the clocks
  proc bound {clocks} {
    set periods {}
    foreach clock $clocks { lappend periods [get_property PERIOD [get_clocks $clock]] }
    return [format %.3f [tcl::mathfunc::min {*}$periods]]
  }

  proc names {cells} {
    set result {}
    foreach cell $cells { lappend result [get_property NAME $cell] }
    return $result
  }

  # plan every command first and apply only when nothing is unresolved:
  # a register without a clock, an _lmcdc_dst driven by a port or an
  # _lmcdc_s1 without ASYNC_REG stops the file with an error
  proc apply {} {
    variable log
    set log {}
    set errors {}
    set plan {}
    set s1 [token_cells s1]
    set dst [token_cells dst]
    foreach cell $s1 {
      if {![get_property ASYNC_REG $cell]} { lappend errors "[get_property NAME $cell] is an _lmcdc_s1 register without ASYNC_REG" }
    }
    set is_end [dict create]
    foreach cell [concat $s1 $dst] { dict set is_end [get_property NAME $cell] 1 }

    # bounded delay into each group of first stages and capture registers,
    # from the launch registers of each set of other clocks
    set end_groups [groups [concat $s1 $dst]]
    foreach base [lsort [dict keys $end_groups]] {
      set cells [dict get $end_groups $base]
      set to [clocks_of $cells]
      if {[llength $to] == 0} { lappend errors "$base: no clock reaches the register"; continue }
      set pins [get_pins -of_objects $cells -filter {REF_PIN_NAME == D}]
      set ports 0
      set sources [dict create]
      foreach start [all_fanin -quiet -flat -startpoints_only $pins] {
        if {[get_property CLASS $start] eq "port"} { incr ports; continue }
        set cell [get_cells -of_objects $start]
        set from [clocks_of $cell]
        if {[llength $from] == 0} { lappend errors "[get_property NAME $cell], launching into $base: no clock reaches the register"; continue }
        dict lappend sources [join $from +] $cell
      }
      if {$ports > 0} {
        if {[string match *_lmcdc_dst $base]} {
          lappend errors "$base: an _lmcdc_dst register is driven by an input port (R154)"
        } else {
          # an asynchronous input (R154): no clock, no delay requirement
          lappend log "input_port ->[join $to +] from=$ports to=[llength $pins] group=$base"
        }
      }
      foreach key [lsort [dict keys $sources]] {
        set starts [lsort -unique [dict get $sources $key]]
        set from [split $key +]
        set counts "from=[llength $starts] to=[llength $pins] group=$base"
        if {[llength $from] == 1 && $from eq $to} {
          # not a crossing: the normal timing of the clock applies
          lappend log "same_clock $key $counts"
          continue
        }
        set value [bound [concat $from $to]]
        lappend plan [list set_max_delay -datapath_only -from $starts -to $pins $value]
        lappend log "set_max_delay -datapath_only $value $key->[join $to +] $counts"
      }
    }

    # skew bound per multi-bit launch register group and set of destination clocks
    set src_groups [groups [token_cells src]]
    foreach base [lsort [dict keys $src_groups]] {
      set cells [dict get $src_groups $base]
      if {[llength $cells] < 2} { continue }
      set from [clocks_of $cells]
      if {[llength $from] == 0} { lappend errors "$base: no clock reaches the register"; continue }
      set qpins [get_pins -of_objects $cells -filter {REF_PIN_NAME == Q}]
      set targets [dict create]
      foreach end [all_fanout -quiet -flat -endpoints_only -only_cells $qpins] {
        if {![dict exists $is_end [get_property NAME $end]]} { continue }
        dict lappend targets [join [clocks_of $end] +] $end
      }
      foreach key [lsort [dict keys $targets]] {
        set to [split $key +]
        if {[llength $to] == 0} { continue }
        if {[llength $from] == 1 && $from eq $to} { continue }
        set ends [dict get $targets $key]
        set value [bound [concat $from $to]]
        lappend plan [list set_bus_skew -from $cells -to $ends $value]
        lappend log "set_bus_skew $value [join $from +]->$key from=[llength $cells] to=[llength $ends] group=$base"
      }
    }

    # reset synchronizers: assertion only, to the asynchronous pins
    set rst_pins {}
    foreach cell [token_cells rst] {
      if {![get_property ASYNC_REG $cell]} { lappend errors "[get_property NAME $cell] is an _lmcdc_rst register without ASYNC_REG" }
      set pins [get_pins -quiet -of_objects $cell -filter {REF_PIN_NAME == CLR || REF_PIN_NAME == PRE}]
      if {[llength $pins] == 0} { lappend errors "[get_property NAME $cell] is an _lmcdc_rst register without an asynchronous clear or preset" }
      lappend rst_pins {*}$pins
    }
    if {[llength $rst_pins] > 0} {
      lappend plan [list set_false_path -to $rst_pins]
      lappend log "set_false_path to=[llength $rst_pins]"
    }

    if {[llength $errors] > 0} {
      set log {}
      error "lmcdc: [join $errors {; }]"
    }
    foreach command $plan { {*}$command }
    foreach entry $log { puts "LMCDC: $entry" }
  }
}

::lmcdc::apply
