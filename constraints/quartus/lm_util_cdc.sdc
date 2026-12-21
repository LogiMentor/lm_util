# SPDX-License-Identifier: Apache-2.0
#
# LogiMentor CDC constraints for Intel Quartus Prime (Timing Analyzer):
# lm_util_cdc_* units and their renamed copies (coding standard R150 to
# R156, constraints/README.md).
#
# Use exactly one LogiMentor CDC constraint file per vendor in a design, the
# newest among the copied units. The file selects registers by their
# _lmcdc_ name tokens only, never by library, entity or instance names, and
# computes every value from the clocks of each crossing:
#
#  - set_max_delay min(T_src, T_dst) and set_min_delay 0 from the registers
#    of every other clock into each group of _lmcdc_s1 and _lmcdc_dst
#    registers;
#  - set_max_skew min(T_src, T_dst) from each multi-bit _lmcdc_src group to
#    the _lmcdc_s1 and _lmcdc_dst registers it drives, per destination
#    clock;
#  - set_false_path to the clear and preset pins of the _lmcdc_rst stages
#    (asynchronous assertion), never from their outputs.
#
# A group is the set of bits of one register signal of one instance. Input
# pins have no clock: a first stage driven by a pin is not constrained. No
# clock groups and no false path may cut a clock pair with _lmcdc_
# crossings: Quartus then reports the delays "Fully overridden" and drops
# the skew bound, without an error.
#
# Include it after the SDC file that defines the clocks:
#   set_global_assignment -name SDC_FILE lm_util_cdc.sdc
# The Timing Analyzer reads SDC files in the order of the assignments.
# ::lmcdc::log lists the applied constraints, one entry per command.

namespace eval ::lmcdc {
  variable log {}

  # the clock of a register: the clock whose target feeds its clock pin
  proc clock_of {reg} {
    set names {}
    foreach_in_collection node [get_fanins -clock $reg] { lappend names [get_object_info -name $node] }
    foreach_in_collection clock [all_clocks] {
      foreach_in_collection target [get_clock_info -targets $clock] {
        if {[lsearch -exact $names [get_object_info -name $target]] >= 0} { return [get_clock_info -name $clock] }
      }
    }
    return ""
  }

  # register names grouped by signal: <hierarchy>|<signal>[i][j] -> <hierarchy>|<signal>
  proc groups {pattern} {
    set result [dict create]
    foreach_in_collection reg [get_registers -nowarn $pattern] {
      set name [get_object_info -name $reg]
      regsub {(\[[0-9]+\])+$} $name {} base
      dict lappend result $base $name
    }
    return $result
  }

  proc bound {src dst} {
    return [format %.3f [expr {min([get_clock_info -period $src], [get_clock_info -period $dst])}]]
  }

  proc is_end {name} {
    return [expr {[string match {*_lmcdc_s1*} $name] || [string match {*_lmcdc_dst*} $name]}]
  }

  proc apply {} {
    variable log
    set log {}

    # bounded delay into each group of first stages and capture registers,
    # from the registers of every other clock
    dict for {base regs} [dict merge [groups {*_lmcdc_s1*}] [groups {*_lmcdc_dst*}]] {
      set dst [clock_of [get_registers [lindex $regs 0]]]
      if {$dst eq ""} { error "lmcdc: $base has no clock" }
      set sources [dict create]
      foreach reg $regs {
        foreach_in_collection node [get_fanins -synch [get_registers $reg]] {
          set name [get_object_info -name $node]
          set start [get_registers -nowarn $name]
          if {[get_collection_size $start] == 0} { continue }
          set src [clock_of $start]
          if {$src ne "" && $src ne $dst} { dict set sources $src $name 1 }
        }
      }
      dict for {src starts} $sources {
        set value [bound $src $dst]
        set from [get_registers [dict keys $starts]]
        set to [get_registers $regs]
        set_max_delay -from $from -to $to $value
        set_min_delay -from $from -to $to 0.000
        lappend log "set_max_delay $value $src->$dst from=[dict size $starts] to=[llength $regs]"
        lappend log "set_min_delay 0.000 $src->$dst from=[dict size $starts] to=[llength $regs]"
      }
    }

    # skew bound per multi-bit launch register group and destination clock
    dict for {base regs} [groups {*_lmcdc_src*}] {
      if {[llength $regs] < 2} { continue }
      set src [clock_of [get_registers [lindex $regs 0]]]
      set targets [dict create]
      foreach_in_collection node [get_fanouts [get_registers $regs]] {
        set name [get_object_info -name $node]
        if {![is_end $name]} { continue }
        set dst [clock_of [get_registers $name]]
        if {$dst ne "" && $dst ne $src} { dict set targets $dst $name 1 }
      }
      dict for {dst ends} $targets {
        set value [bound $src $dst]
        set_max_skew -from [get_registers $regs] -to [get_registers [dict keys $ends]] $value
        lappend log "set_max_skew $value $src->$dst from=[llength $regs] to=[dict size $ends]"
      }
    }

    # reset synchronizers: assertion only, to the asynchronous pins
    foreach pin {clrn prn} {
      set pins [get_pins -nowarn -compatibility_mode "*_lmcdc_rst*|$pin"]
      if {[get_collection_size $pins] > 0} {
        set_false_path -to $pins
        lappend log "set_false_path to=[get_collection_size $pins]"
      }
    }

    foreach entry $log { post_message -type info "LMCDC: $entry" }
  }
}

::lmcdc::apply
