# Read raw frame counters, latency and jitter from the realtime result data sets.
# Returns first line
#   "<tx>\t<rx>\t<states>\t<lat_avg>\t<lat_min>\t<lat_max>\t<jit_avg>\t<jit_min>\t<jit_max>"
# then "U\t<unmapped>" and one "P\t<location>\t<tx>\t<rx>" line per traffic port.
# Latency/jitter values are in microseconds; min/max stay empty until the
# instrument reports a non-zero sample. Per-port rows are port-level counters
# (AnalyzerPortResults / GeneratorPortResults), not flow-level totals.
# Directional E evidence records the complete, unpaged RX subscription state.
# Variables injected by native_tcl.py: locations, directional.
set ::mcp_tx 0
set ::mcp_direction_lines {}
if {[info exists ::mcp_txds] && $::mcp_txds ne ""} {
    foreach h [stc::get $::mcp_txds -ResultHandleList] {
        set v [stc::get $h -FrameCount]
        if {![string is entier -strict $v] || $v < 0} { error "invalid TX FrameCount on $h" }
        incr ::mcp_tx $v
        if {$::mcp_directional} {
            set index [stc::get $h -StreamIndex]
            set stream_id [stc::get $h -StreamId]
            set position [lsearch -exact $::mcp_sb [stc::get $h -parent]]
            lappend ::mcp_direction_lines "T\t$position\t$index\t$stream_id\t$v"
        }
    }
} else { error "missing TX stream results subscription" }
set ::mcp_rx 0
set metricSpecs {
    lat_avg TotalLatency sum
    lat_min MinLatency   min
    lat_max MaxLatency   max
    jit_avg AvgJitter    weighted
    jit_min MinJitter    min
    jit_max MaxJitter    max
}
set metricValues [dict create]
set metricFrames [dict create]
if {[info exists ::mcp_rxds] && $::mcp_rxds ne ""} {
    foreach h [stc::get $::mcp_rxds -ResultHandleList] {
        set v [stc::get $h -FrameCount]
        if {![string is entier -strict $v] || $v < 0} { error "invalid RX FrameCount on $h" }
        incr ::mcp_rx $v
        if {$::mcp_directional} {
            set index [stc::get $h -StreamIndex]
            set comp32 [stc::get $h -Comp32]
            set position [lsearch -exact $::mcp_sb [stc::get $h -parent]]
            set children [stc::get $h -resultchild-Targets]
            foreach child $children {
                set analyzer [stc::get $child -parent]
                set location ""
                if {[info exists ::mcp_an_loc($analyzer)]} {
                    set location $::mcp_an_loc($analyzer)
                }
                set sig [stc::get $child -SigFrameCount]
                set dup [stc::get $child -DuplicateFrameCount]
                foreach {field attr} {lat AvgLatency lmin MinLatency lmax MaxLatency} {
                    if {[catch {stc::get $child -$attr} value]} { set value "" }
                    set $field $value
                }
                lappend ::mcp_direction_lines "R\t$position\t$index\t$comp32\t$location\t$sig\t$dup\t$lat\t$lmin\t$lmax"
            }
            if {[llength $children] == 0 && $v > 0} {
                lappend ::mcp_direction_lines "X\tmissing-rx-port-relation"
            }
        }
        if {$v == 0} { continue }
        foreach {metric attribute operation} $metricSpecs {
            if {[catch {stc::get $h -$attribute} sample] ||
                ![string is double -strict $sample] || !($sample >= 0 && $sample < Inf)} { continue }
            if {$operation in {min max} && $sample == 0} { continue }
            if {$operation eq "weighted"} { set sample [expr {$sample * $v}] }
            if {[dict exists $metricValues $metric]} {
                set previous [dict get $metricValues $metric]
                switch -- $operation {
                    min { set sample [expr {min($previous, $sample)}] }
                    max { set sample [expr {max($previous, $sample)}] }
                    default { set sample [expr {$previous + $sample}] }
                }
            }
            dict set metricValues $metric $sample
            dict incr metricFrames $metric $v
        }
    }
} else { error "missing RX stream results subscription" }
# Emit a metric only when every stream with received frames provided the value.
foreach {metric attribute operation} $metricSpecs {
    set ::mcp_$metric ""
    if {![dict exists $metricFrames $metric] || [dict get $metricFrames $metric] != $::mcp_rx} { continue }
    set value [dict get $metricValues $metric]
    if {$operation in {sum weighted}} { set value [expr {double($value) / $::mcp_rx}] }
    set ::mcp_$metric $value
}
set ::mcp_states {}
if {[info exists ::mcp_gens]} {
    foreach gen $::mcp_gens { lappend ::mcp_states [stc::get $gen -State] }
}
# Per-port counters: analyzer side gives RX totals, generator side gives TX.
array unset ::mcp_pp_tx
array unset ::mcp_pp_rx
set ::mcp_unmapped 0
if {[info exists ::mcp_anads] && $::mcp_anads ne ""} {
    set handles {}
    catch {set handles [stc::get $::mcp_anads -ResultHandleList]}
    foreach h $handles {
        set v ""
        catch {set v [stc::get $h -TotalFrameCount]}
        if {![string is entier -strict $v] || $v < 0} { set v "" }
        set loc ""
        set srcs {}
        catch {set srcs [stc::get $h -resultchild-Sources]}
        foreach src $srcs {
            if {[info exists ::mcp_an_loc($src)]} {
                set loc $::mcp_an_loc($src)
                break
            }
        }
        if {$::mcp_directional && $loc ne ""} {
            set sig ""
            catch {set sig [stc::get $h -SigFrameCount]}
            lappend ::mcp_direction_lines "A\t$loc\t$sig"
        }
        if {$loc eq ""} {
            incr ::mcp_unmapped
        } elseif {[info exists ::mcp_pp_rx($loc)]} {
            if {$::mcp_pp_rx($loc) eq "" || $v eq ""} {
                set ::mcp_pp_rx($loc) ""
            } else {
                incr ::mcp_pp_rx($loc) $v
            }
        } else {
            set ::mcp_pp_rx($loc) $v
        }
    }
}
if {[info exists ::mcp_gends] && $::mcp_gends ne ""} {
    set handles {}
    catch {set handles [stc::get $::mcp_gends -ResultHandleList]}
    foreach h $handles {
        set v ""
        catch {set v [stc::get $h -GeneratorFrameCount]}
        if {![string is entier -strict $v] || $v < 0} { set v "" }
        set loc ""
        set srcs {}
        catch {set srcs [stc::get $h -resultchild-Sources]}
        foreach src $srcs {
            if {[info exists ::mcp_gen_loc($src)]} {
                set loc $::mcp_gen_loc($src)
                break
            }
        }
        if {$::mcp_directional && $loc ne ""} {
            set duration ""
            catch {set duration [stc::get $h -TxDuration]}
            lappend ::mcp_direction_lines "D\t$loc\t$duration\t$v"
        }
        if {$loc eq ""} {
            incr ::mcp_unmapped
        } elseif {[info exists ::mcp_pp_tx($loc)]} {
            if {$::mcp_pp_tx($loc) eq "" || $v eq ""} {
                set ::mcp_pp_tx($loc) ""
            } else {
                incr ::mcp_pp_tx($loc) $v
            }
        } else {
            set ::mcp_pp_tx($loc) $v
        }
    }
}
set ::mcp_pp_lines {}
if {![info exists ::mcp_locations]} { set ::mcp_locations {} }
foreach loc $::mcp_locations {
    set ptx ""
    set prx ""
    if {[info exists ::mcp_pp_tx($loc)]} { set ptx $::mcp_pp_tx($loc) }
    if {[info exists ::mcp_pp_rx($loc)]} { set prx $::mcp_pp_rx($loc) }
    lappend ::mcp_pp_lines "P\t$loc\t$ptx\t$prx"
}
set ::mcp_head "$::mcp_tx\t$::mcp_rx\t[join $::mcp_states ,]\t$::mcp_lat_avg\t$::mcp_lat_min\t$::mcp_lat_max\t$::mcp_jit_avg\t$::mcp_jit_min\t$::mcp_jit_max"
if {$::mcp_directional} {
    set rx_pages [stc::get $::mcp_rxds -TotalPageCount]
    set rx_state [stc::get $::mcp_rxds -ResultState]
    lappend ::mcp_direction_lines "E\t$rx_pages\t$rx_state"
}
set ::mcp_unmapped_line "U\t$::mcp_unmapped"
return "$::mcp_head\n$::mcp_unmapped_line\n[join [concat $::mcp_pp_lines $::mcp_direction_lines] \n]"
