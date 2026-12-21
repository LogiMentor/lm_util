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
#  - a set_max_delay -datapath_only of min(T_src, T_dst) from the registers
#    of every other clock into each group of _lmcdc_s1 (ASYNC_REG) and
#    _lmcdc_dst registers;
#  - a set_bus_skew of min(T_src, T_dst) from each multi-bit _lmcdc_src
#    group to the _lmcdc_s1 and _lmcdc_dst registers it drives, per
#    destination clock;
#  - a set_false_path to the CLR and PRE pins of the _lmcdc_rst stages
#    (asynchronous assertion), never from their outputs.
#
# A group is the set of bits of one register signal of one instance. Input
# ports have no clock: a first stage driven by a port is not constrained.
# No clock groups and no false path may cut a clock pair with _lmcdc_
# crossings: they override the delays without an error (TIMING-24).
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

  # the clock of a register (its clock pin)
  proc clock_of {cell} {
    return [get_clocks -quiet -of_objects [get_pins -quiet -of_objects $cell -filter {IS_CLOCK}]]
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

  proc period {clock} {
    return [get_property PERIOD [get_clocks $clock]]
  }

  proc bound {src dst} {
    return [format %.3f [expr {min([period $src], [period $dst])}]]
  }

  proc single_clock {cell} {
    set clocks [clock_of $cell]
    if {[llength $clocks] != 1} {
      error "lmcdc: [get_property NAME $cell] has [llength $clocks] clocks; each _lmcdc_ register needs exactly one"
    }
    return [get_property NAME $clocks]
  }

  proc apply {} {
    variable log
    set log {}
    set ends_filter {(NAME =~ *_lmcdc_s1_reg* && ASYNC_REG == TRUE) || NAME =~ *_lmcdc_dst_reg*}

    # bounded delay into each group of first stages and capture registers,
    # from the registers of every other clock
    set ends [get_cells -hier -quiet -filter "IS_SEQUENTIAL && ($ends_filter)"]
    dict for {base cells} [groups $ends] {
      set dst [single_clock [lindex $cells 0]]
      set pins [get_pins -of_objects $cells -filter {REF_PIN_NAME == D}]
      set sources [dict create]
      foreach start [all_fanin -quiet -flat -startpoints_only -only_cells $pins] {
        set clocks [clock_of $start]
        if {[llength $clocks] == 1 && [get_property NAME $clocks] ne $dst} {
          dict lappend sources [get_property NAME $clocks] $start
        }
      }
      dict for {src starts} $sources {
        set value [bound $src $dst]
        set_max_delay -datapath_only -from $starts -to $pins $value
        lappend log "set_max_delay -datapath_only $value $src->$dst from=[llength $starts] to=[llength $pins]"
      }
    }

    # skew bound per multi-bit launch register group and destination clock
    dict for {base cells} [groups [get_cells -hier -quiet -filter {IS_SEQUENTIAL && NAME =~ *_lmcdc_src_reg*}]] {
      if {[llength $cells] < 2} { continue }
      set src [single_clock [lindex $cells 0]]
      set qpins [get_pins -of_objects $cells -filter {REF_PIN_NAME == Q}]
      set targets [dict create]
      foreach end [filter -quiet [all_fanout -quiet -flat -endpoints_only -only_cells $qpins] $ends_filter] {
        set clocks [clock_of $end]
        if {[llength $clocks] == 1 && [get_property NAME $clocks] ne $src} {
          dict lappend targets [get_property NAME $clocks] $end
        }
      }
      dict for {dst ends_of_dst} $targets {
        set value [bound $src $dst]
        set_bus_skew -from $cells -to $ends_of_dst $value
        lappend log "set_bus_skew $value $src->$dst from=[llength $cells] to=[llength $ends_of_dst]"
      }
    }

    # reset synchronizers: assertion only, to the asynchronous pins
    set rst [get_cells -hier -quiet -filter {IS_SEQUENTIAL && NAME =~ *_lmcdc_rst_reg* && ASYNC_REG == TRUE}]
    set pins [get_pins -quiet -of_objects $rst -filter {REF_PIN_NAME == CLR || REF_PIN_NAME == PRE}]
    if {[llength $pins] > 0} {
      set_false_path -to $pins
      lappend log "set_false_path to=[llength $pins]"
    }

    foreach entry $log { puts "LMCDC: $entry" }
  }
}

::lmcdc::apply
