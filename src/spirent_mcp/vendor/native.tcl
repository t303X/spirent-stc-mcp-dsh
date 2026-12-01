proc stage2_native_handles {aliases refs} {
    set out {}
    foreach ref $refs {
        lappend out {*}[dict get $aliases $ref]
    }
    return $out
}

proc stage2_native_save_scoped {handle path label} {
    set receipt [stc::perform SaveAsXml -Config $handle -FileName $path -SaveDefault true]
    if {![dict exists $receipt -State] || [dict get $receipt -State] ne "COMPLETED"
        || ![file isfile $path] || [file size $path] == 0} {
        error "SaveAsXml did not complete for ${label}: $receipt"
    }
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
    set boundSteps {}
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
                set parentHandles [dict get $aliases $parentAlias]
                set alias [dict get $step name]
                if {[llength $parentHandles] != 1} {
                    error "Cannot create $alias under multi-handle parent $parentAlias ($parentHandles)"
                }
                set h [stc::create [dict get $step object_type] \
                    -under [lindex $parentHandles 0] {*}$args]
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
                set seqBefore 0
                set seq0 [stc::get system1 -children-Sequencer]
                if {[llength $seq0] == 1} {
                    set seqBefore [llength [stc::get $seq0 -CommandList]]
                }
                set before [stc::get $project -children]
                set r [stc::perform $cmd {*}$args]
                if {![dict exists $r -State] || [dict get $r -State] ne "COMPLETED"} {
                    error "$cmd did not complete: $r"
                }
                if {[regexp {Setup\w*Test$} $cmd]} {
                    set sequencer [stc::get system1 -children-Sequencer]
                    if {[llength $sequencer] != 1 || [llength [stc::get $sequencer -CommandList]] <= $seqBefore} {
                        error "$cmd sequencer setup incomplete: $r"
                    }
                }
                if {[dict exists $step bind] && [dict get $step bind] ne ""} {
                    if {![dict exists $r -ReturnList] || ![llength [dict get $r -ReturnList]]} {
                        error "$cmd did not return ReturnList for bind"
                    }
                    set bindAlias [dict get $step bind]
                    set boundHandles [dict get $r -ReturnList]
                    dict set aliases $bindAlias $boundHandles
                    lappend boundSteps [list $stepIndex $bindAlias $boundHandles]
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
            if {[catch {stc::get $h -Parent}]} {
                close [open [file join $readback_dir "${idx}.consumed"] w]
            } else {
                stage2_native_save_scoped $h [file join $readback_dir "${idx}.xml"] $alias
            }
        }
        foreach item $performCreated {
            lassign $item idx added
            set k 0
            foreach h $added {
                if {[catch {stc::get $h -Parent}]} {continue}
                incr k
                stage2_native_save_scoped $h [file join $readback_dir "perform-${idx}-${k}.xml"] "perform step $idx ($h)"
            }
        }
        foreach item $boundSteps {
            lassign $item idx bindAlias boundHandles
            set k 0
            foreach h $boundHandles {
                if {[catch {stc::get $h -Parent}]} {continue}
                incr k
                stage2_native_save_scoped $h [file join $readback_dir "bind-${idx}-${k}.xml"] "bind $bindAlias ($h)"
            }
        }
    }
    return $aliases
}
