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

proc stage2_native_live_kind {ports} {
    set seq [stc::get system1 -children-Sequencer]
    if {[llength $seq] == 1 && [llength [stc::get $seq -CommandList]] > 0} {
        return "sequencer"
    }
    foreach p $ports {
        if {[llength [stc::get $p -children-StreamBlock]] > 0} {
            return "traffic"
        }
    }
    return "static"
}

proc stage2_native_live_collect {params ports} {
    set kind [expr {[dict exists $params kind] ? [dict get $params kind] : "objects"}]
    set execKind [stage2_native_live_kind $ports]
    if {$execKind eq "traffic"} {
        return [stage2_traffic_live_collect $ports]
    }
    if {$execKind eq "static"} {
        set project [stc::get system1 -children-Project]
        set rows {}
        foreach dev [stc::get $project -children-EmulatedDevice] {
            set name ""
            catch {set name [stc::get $dev -Name]}
            set ip ""
            set ifs [stc::get $dev -children-Ipv4If]
            if {[llength $ifs]} {catch {set ip [stc::get [lindex $ifs 0] -Address]}}
            lappend rows [stage2_json_obj [list \
                row_type [stage2_json_str "device"] \
                handle [stage2_json_str $dev] \
                name [stage2_json_str $name] \
                ipv4 [stage2_json_str $ip] \
            ]]
        }
        return [stage2_json_arr $rows]
    }
    set dbFile [stage2_find_summary_db "*Summary*.db"]
    if {$dbFile eq ""} {set dbFile [stage2_find_summary_db "*.db"]}
    if {$dbFile eq ""} {error "No TestCenter native result database found after execution"}
    switch -- $kind {
        broadcast_forwarding {
            set query "SELECT IterationNum, FrameSize, OfferedPCTLoad, ForwardingRate, Throughput, TxFrameCount, RxFrameCount, FrameLoss, PercentLoss, FloodedFrameCount, MinLatency, AvgLatency, MaxLatency, Result FROM Rfc2889BroadcastFrameForwardingPerFrameSizeResult"
            set cols {
                IterationNum iteration num FrameSize frame_size num OfferedPCTLoad offered_pct num
                ForwardingRate forwarding_fps num Throughput throughput_pct num
                TxFrameCount tx_frames num RxFrameCount rx_frames num
                FrameLoss frame_lost num PercentLoss frame_loss_pct num
                FloodedFrameCount flooded_frames num
                MinLatency min_latency_us num AvgLatency avg_latency_us num MaxLatency max_latency_us num
                Result vendor_result str
            }
            return [stage2_json_arr [stage2_sqlite_query $dbFile $query $cols]]
        }
        errored_frames_filtering {
            set query "SELECT IterationNum, ErrorType, FrameSize, OfferedPCTLoad, TxFrameCount, RxFrameCount, RxSigFrameCount, CrcErrorCount, UndersizeCount, OversizeCount, Passed FROM Rfc2889ErroredFramesFilteringPerErrorTypeResult"
            set cols {
                IterationNum iteration num ErrorType error_type str FrameSize frame_size num
                OfferedPCTLoad load_pct num TxFrameCount tx_frames num
                RxFrameCount rx_frames num RxSigFrameCount rx_sig_frames num
                CrcErrorCount crc_error_count num UndersizeCount undersize_count num
                OversizeCount oversize_count num Passed vendor_passed bool
            }
            return [stage2_json_arr [stage2_sqlite_query $dbFile $query $cols]]
        }
        igmpv2_join_leave {
            set query "SELECT TrialNum, MulticastGroupCount, MulticastAvgFrameSize, MulticastIntendedPCTLoad, MulticastRxGroupCount, MinJoinLatency, AvgJoinLatency, MaxJoinLatency, MinLeaveLatency, AvgLeaveLatency, MaxLeaveLatency, TxFrameCount, ExpectedRxFrameCount, RxFrameCount, DroppedFrameCount, DroppedFramePct, FailedJoins, Result FROM Rfc3918JoinLeaveLatencyPerIterationResult"
            set cols {
                TrialNum trial num MulticastGroupCount group_count num
                MulticastAvgFrameSize frame_size num MulticastIntendedPCTLoad load_pct num
                MulticastRxGroupCount rx_group_count num
                MinJoinLatency min_join_latency_us num AvgJoinLatency avg_join_latency_us num
                MaxJoinLatency max_join_latency_us num
                MinLeaveLatency min_leave_latency_us num AvgLeaveLatency avg_leave_latency_us num
                MaxLeaveLatency max_leave_latency_us num
                TxFrameCount tx_frames num ExpectedRxFrameCount expected_rx_frames num
                RxFrameCount rx_frames num DroppedFrameCount frame_lost num
                DroppedFramePct frame_loss_pct num FailedJoins failed_joins num Result vendor_result str
            }
            return [stage2_json_arr [stage2_sqlite_query $dbFile $query $cols]]
        }
        default {
            package require sqlite3
            set rows {}
            sqlite3 stage2natdb $dbFile
            try {
                set tables [stage2natdb eval "SELECT name FROM sqlite_master WHERE type='table' AND name LIKE 'Rfc%Per%Result'"]
                if {![llength $tables]} {
                    set tables [stage2natdb eval "SELECT name FROM sqlite_master WHERE type='table' AND name LIKE 'Rfc%TestResult'"]
                }
                foreach tbl $tables {
                    stage2natdb eval "SELECT * FROM \"$tbl\"" row {
                        set kv [list table [stage2_json_str $tbl]]
                        foreach col $row(*) {
                            set val $row($col)
                            set trimmed [string trim $val]
                            if {[stage2_is_json_num $trimmed]} {
                                lappend kv [stage2_json_str $col] $trimmed
                            } else {
                                lappend kv [stage2_json_str $col] [stage2_json_str $val]
                            }
                        }
                        lappend rows [stage2_json_obj $kv]
                    }
                }
            } finally {
                catch {stage2natdb close}
            }
            return [stage2_json_arr $rows]
        }
    }
}
