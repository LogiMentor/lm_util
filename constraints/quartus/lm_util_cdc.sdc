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
#  - set_max_delay and set_min_delay 0 from the _lmcdc_src launch registers
#    (or any other register of another clock) into each group of _lmcdc_s1
#    and _lmcdc_dst registers, and set_net_delay -max on the same crossing
#    nets: the routing delay itself is bounded, whatever the clock skew;
#  - set_max_skew from each multi-bit _lmcdc_src group to the _lmcdc_s1 and
#    _lmcdc_dst registers it drives, per destination clock set;
#  - set_false_path to the clear and preset pins of the _lmcdc_rst stages
#    (asynchronous assertion), never from their outputs.
#
# The bound is min(T) over every clock of the crossing: the clocks of a
# register are found by walking its clock network back to the clock
# targets, so a register reached by several clocks (a multiplexed clock)
# counts with all of them, and the log names the set ("clk_a+clk_b"). A
# group is the set of bits of one register signal of one instance. An
# input pin driving a first stage is logged as "input_port" and gets no
# delay requirement (R154); a pin driving an _lmcdc_dst or a register that
# no clock reaches stops the file with an "lmcdc:" error that names the
# registers, before any constraint is applied (the Fitter stops on it).
# Registers of the same clock are logged as "same_clock" and left to the
# clock constraint. No clock groups and no false path may cut a clock pair
# with _lmcdc_ crossings: Quartus then reports the delays "Fully
# overridden" and drops the skew bound, without an error.
#
# Include it after the SDC file that defines the clocks:
#   set_global_assignment -name SDC_FILE lm_util_cdc.sdc
# The Timing Analyzer reads SDC files in the order of the assignments.
# ::lmcdc::log lists the applied constraints, one entry per command.

namespace eval ::lmcdc {
  variable log {}

  # the token registers of a role, selected by the leaf name only
  # (<signal>[i][j] after the last "|"), so that a wrapper or instance
  # whose name contains a token adds nothing (R150)
  proc token_registers {role} {
    set result {}
    set re [format {(^|[|.])[A-Za-z0-9_]*_lmcdc_%s(\[[0-9]+\])*$} $role]
    foreach_in_collection reg [get_registers -nowarn "*_lmcdc_${role}*"] {
      set name [get_object_info -name $reg]
      if {[regexp $re $name]} { lappend result $name }
    }
    return $result
  }

  # register names grouped by signal: <hierarchy>|<signal>[i][j] -> <hierarchy>|<signal>
  proc groups {names} {
    set result [dict create]
    foreach name $names {
      regsub {(\[[0-9]+\])+$} $name {} base
      dict lappend result $base $name
    }
    return $result
  }

  # every clock that reaches the clock input of the registers (sorted
  # names). The walk goes backwards through the clock network from each
  # register clock input and stops at a node that is the target of a clock
  # (a port, a register or a pin with create_clock or
  # create_generated_clock: as in SDC, a clock defined on a node replaces
  # the clocks that arrive there), at a register and at a port. A
  # multiplexed clock gives several clocks; a register output without a
  # clock definition gives none.
  variable targets {}
  variable memo {}
  proc clock_targets {} {
    variable targets
    if {[dict size $targets] == 0} {
      foreach_in_collection clock [all_clocks] {
        foreach_in_collection target [get_clock_info -targets $clock] {
          dict lappend targets [get_object_info -name $target] [get_clock_info -name $clock]
        }
      }
    }
    return $targets
  }
  proc node_clocks {node} {
    variable memo
    set name [get_object_info -name $node]
    if {[dict exists $memo $name]} { return [dict get $memo $name] }
    dict set memo $name {}
    set targets [clock_targets]
    set result {}
    if {[dict exists $targets $name]} {
      set result [dict get $targets $name]
    } elseif {[get_object_info -type $node] ni {reg port}} {
      foreach edge [concat [get_node_info -synch_edges $node] [get_node_info -clock_edges $node]] {
        lappend result {*}[node_clocks [get_edge_info -src $edge]]
      }
    }
    set result [lsort -unique $result]
    dict set memo $name $result
    return $result
  }
  proc clocks_of {names} {
    set result {}
    foreach name $names {
      foreach_in_collection reg [get_registers $name] {
        foreach edge [get_register_info -clock_edges $reg] {
          lappend result {*}[node_clocks [get_edge_info -src $edge]]
        }
      }
    }
    return [lsort -unique $result]
  }

  # the most conservative bound: the shortest period of all the clocks
  proc bound {clocks} {
    set periods {}
    foreach clock $clocks { lappend periods [get_clock_info -period [get_clocks $clock]] }
    return [format %.3f [tcl::mathfunc::min {*}$periods]]
  }

  # plan every command first and apply only when nothing is unresolved: a
  # register without a clock, an _lmcdc_dst driven by a pin or a launch
  # that is neither a register nor a pin stops the file with an error
  proc apply {} {
    variable log
    variable targets
    variable memo
    set log {}
    # empty the clock target cache and the walk memo of an earlier reading
    set targets {}
    set memo {}
    set errors {}
    set plan {}
    set ends [concat [token_registers s1] [token_registers dst]]
    set is_end [dict create]
    foreach name $ends { dict set is_end $name 1 }

    # bounded delay into each group of first stages and capture registers,
    # from the launch registers of each set of other clocks
    set end_groups [groups $ends]
    foreach base [lsort [dict keys $end_groups]] {
      set regs [dict get $end_groups $base]
      set to [clocks_of $regs]
      if {[llength $to] == 0} { lappend errors "$base: no clock reaches the register"; continue }
      set ports 0
      set sources [dict create]
      foreach reg $regs {
        foreach_in_collection node [get_fanins -synch [get_registers $reg]] {
          set name [get_object_info -name $node]
          if {[get_collection_size [get_registers -nowarn $name]] > 0} {
            set from [clocks_of [list $name]]
            if {[llength $from] == 0} { lappend errors "$name, launching into $base: no clock reaches the register"; continue }
            dict set sources [join $from +] $name 1
          } elseif {[get_collection_size [get_ports -nowarn $name]] > 0} {
            incr ports
          } else {
            lappend errors "$name, launching into $base: neither a register nor a pin"
          }
        }
      }
      if {$ports > 0} {
        if {[string match *_lmcdc_dst $base]} {
          lappend errors "$base: an _lmcdc_dst register is driven by an input pin (R154)"
        } else {
          # an asynchronous input (R154): no clock, no delay requirement
          lappend log "input_port ->[join $to +] from=$ports to=[llength $regs] group=$base"
        }
      }
      foreach key [lsort [dict keys $sources]] {
        set starts [dict keys [dict get $sources $key]]
        set from [split $key +]
        set counts "from=[llength $starts] to=[llength $regs] group=$base"
        if {[llength $from] == 1 && $from eq $to} {
          # not a crossing: the normal timing of the clock applies
          lappend log "same_clock $key $counts"
          continue
        }
        set value [bound [concat $from $to]]
        set arrow "$key->[join $to +]"
        lappend plan [list set_max_delay -from $starts -to $regs $value]
        lappend plan [list set_min_delay -from $starts -to $regs 0.000]
        # the routing delay alone, independent of the clock skew
        lappend plan [list set_net_delay -max -from $starts -to $regs $value]
        lappend log "set_max_delay $value $arrow $counts"
        lappend log "set_min_delay 0.000 $arrow $counts"
        lappend log "set_net_delay -max $value $arrow $counts"
      }
    }

    # skew bound per multi-bit launch register group and set of destination clocks
    set src_groups [groups [token_registers src]]
    foreach base [lsort [dict keys $src_groups]] {
      set regs [dict get $src_groups $base]
      if {[llength $regs] < 2} { continue }
      set from [clocks_of $regs]
      if {[llength $from] == 0} { lappend errors "$base: no clock reaches the register"; continue }
      # the destinations per clock set; a local name, so that the clock
      # target cache (namespace variable targets) is never overwritten
      set fanout_ends [dict create]
      foreach_in_collection node [get_fanouts [get_registers $regs]] {
        set name [get_object_info -name $node]
        if {![dict exists $is_end $name]} { continue }
        dict set fanout_ends [join [clocks_of [list $name]] +] $name 1
      }
      foreach key [lsort [dict keys $fanout_ends]] {
        set to [split $key +]
        if {[llength $to] == 0} { continue }
        if {[llength $from] == 1 && $from eq $to} { continue }
        set ends [dict keys [dict get $fanout_ends $key]]
        set value [bound [concat $from $to]]
        lappend plan [list set_max_skew -from $regs -to $ends $value]
        lappend log "set_max_skew $value [join $from +]->$key from=[llength $regs] to=[llength $ends] group=$base"
      }
    }

    # reset synchronizers: assertion only, to the asynchronous pins
    set rst_pins {}
    foreach reg [token_registers rst] {
      set pins {}
      foreach pin {clrn prn} {
        foreach_in_collection item [get_pins -nowarn -compatibility_mode "$reg|$pin"] { lappend pins [get_object_info -name $item] }
      }
      if {[llength $pins] == 0} { lappend errors "$reg is an _lmcdc_rst register without an asynchronous clear or preset" }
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
    foreach command $plan { ::lmcdc::run {*}$command }
    foreach entry $log { post_message -type info "LMCDC: $entry" }
  }

  # a command with registers (and pins) given by name
  proc run {command args} {
    set result {}
    set kind registers
    foreach arg $args {
      if {[string match -* $arg] || [llength $arg] == 1 && [string is double -strict $arg]} {
        lappend result $arg
      } elseif {$command eq "set_false_path"} {
        lappend result [get_pins -compatibility_mode $arg]
      } else {
        lappend result [get_registers $arg]
      }
    }
    $command {*}$result
  }
}

::lmcdc::apply
