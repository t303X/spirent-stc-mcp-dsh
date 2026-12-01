proc stage2_native_handles {aliases refs} {
    set out {}
    foreach ref $refs {
        lappend out {*}[dict get $aliases $ref]
    }
    return $out
}

proc stage2_native {params ports {readback_dir {}}} {
    if {![dict exists $params steps]} {
        error "Native plan has no steps"
    }
    set project [stc::get system1 -children-Project]
    set aliases [dict create project $project]
    set index 0
    foreach port $ports {dict set aliases port[incr index] $port}
    set createdSteps {}
    set performCreated {}
    set stepIndex 0
    foreach step [dict get $params steps] {
        incr stepIndex
        set op [expr {[dict exists $step op] ? [dict get $step op] : "create"}]
        switch -- $op {
            create {
                set args {}
                if {[dict exists $step attributes]} {
                    dict for {key value} [dict get $step attributes] {lappend args -$key $value}
                }
                if {[dict exists $step targets]} {
                    dict for {relation refs} [dict get $step targets] {
                        lappend args -${relation}-targets [stage2_native_handles $aliases $refs]
                    }
                }
                set parentAlias [expr {[dict exists $step parent] ? [dict get $step parent] : "project"}]
                set h [stc::create [dict get $step object_type] \
                    -under [dict get $aliases $parentAlias] {*}$args]
                set alias [dict get $step name]
                dict set aliases $alias $h
                lappend createdSteps [list $stepIndex $alias]
            }
            config {
                set h [dict get $aliases [dict get $step ref]]
                set args {}
                if {[dict exists $step attributes]} {
                    dict for {key value} [dict get $step attributes] {lappend args -$key $value}
                }
                if {[dict exists $step targets]} {
                    dict for {relation refs} [dict get $step targets] {
                        lappend args -${relation}-targets [stage2_native_handles $aliases $refs]
                    }
                }
                stc::config $h {*}$args
            }
            perform {
                set cmd [dict get $step command]
                set args {}
                if {[dict exists $step args]} {
                    dict for {key value} [dict get $step args] {lappend args -$key $value}
                }
                if {[dict exists $step refs]} {
                    dict for {key refs} [dict get $step refs] {
                        lappend args -$key [stage2_native_handles $aliases $refs]
                    }
                }
                set before [stc::get $project -children]
                set r [stc::perform $cmd {*}$args]
                if {![dict exists $r -State] || [dict get $r -State] ne "COMPLETED"} {
                    error "$cmd did not complete: $r"
                }
                if {[regexp {Setup\w*Test$} $cmd]} {
                    set sequencer [stc::get system1 -children-Sequencer]
                    if {[llength $sequencer] != 1 || ![llength [stc::get $sequencer -CommandList]]} {
                        error "$cmd sequencer setup incomplete: $r"
                    }
                }
                if {[dict exists $step bind] && [dict get $step bind] ne ""} {
                    if {![dict exists $r -ReturnList] || ![llength [dict get $r -ReturnList]]} {
                        error "$cmd did not return ReturnList for bind"
                    }
                    dict set aliases [dict get $step bind] [dict get $r -ReturnList]
                }
                set after [stc::get $project -children]
                set added {}
                foreach child $after {
                    if {$child ni $before} {lappend added $child}
                }
                lappend performCreated [list $stepIndex $added]
            }
            default {error "Unsupported native step op: $op"}
        }
    }
    if {$readback_dir ne ""} {
        # A scoped export yields each created handle's persisted XML ID, even for duplicate names.
        foreach item $createdSteps {
            lassign $item idx alias
            set h [dict get $aliases $alias]
            if {[catch {stc::get $h -Name}]} {
                close [open [file join $readback_dir "${idx}.consumed"] w]
            } else {
                set xml [file join $readback_dir "${idx}.xml"]
                set receipt [stc::perform SaveAsXml -Config $h -FileName $xml -SaveDefault true]
                if {[dict get $receipt -State] ne "COMPLETED" || ![file isfile $xml] || [file size $xml] == 0} {
                    error "SaveAsXml did not complete for $alias: $receipt"
                }
            }
        }
        foreach item $performCreated {
            lassign $item idx added
            set k 0
            foreach h $added {
                incr k
                set xml [file join $readback_dir "perform-${idx}-${k}.xml"]
                set receipt [stc::perform SaveAsXml -Config $h -FileName $xml -SaveDefault true]
                if {[dict get $receipt -State] ne "COMPLETED" || ![file isfile $xml] || [file size $xml] == 0} {
                    error "SaveAsXml did not complete for perform step $idx ($h): $receipt"
                }
            }
        }
    }
    return $aliases
}
