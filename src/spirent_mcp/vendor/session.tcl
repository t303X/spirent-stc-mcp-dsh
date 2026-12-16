proc stage2_checked {result} {
    if {![keylget result status]} {error $result}
    return $result
}

proc stage2_json_str {value} {
    set escaped [string map [list \\ \\\\ \" \\\" \n \\n \r \\r \t \\t] $value]
    return "\"$escaped\""
}

proc stage2_json_bool {value} {
    if {$value} {return "true"}
    return "false"
}

proc stage2_is_json_num {value} {
    return [regexp {^-?(?:0|[1-9][0-9]*)(?:\.[0-9]+)?(?:[eE][+-]?[0-9]+)?$} [string trim $value]]
}

proc stage2_json_num {value {fallback "null"}} {
    set trimmed [string trim $value]
    if {[stage2_is_json_num $trimmed]} {
        return $trimmed
    }
    return $fallback
}

proc stage2_json_obj {kvpairs} {
    set items {}
    foreach {key val} $kvpairs {
        lappend items "[stage2_json_str $key]:$val"
    }
    return "\{[join $items ,]\}"
}

proc stage2_json_arr {items} {
    return "\[[join $items ,]\]"
}

proc stage2_open {chassis locations {mode offline}} {
    package require -exact SpirentTestCenter 5.18
    set session [stc::perform CSGetBllInfo]
    if {![dict get $session -Connected] || ![string match {*127.0.0.1:*} [dict get $session -Description]]} {
        error "Expected local TestCenter session: $session"
    }
    package require -exact SpirentHltApi 5.18
    if {$mode eq "offline"} {
        set result [stage2_checked [sth::connect -offline 1 -device $chassis -port_list $locations]]
        if {![keylget result offline]} {error "TestCenter did not confirm offline mode"}
    } elseif {$mode eq "live"} {
        # Check again just before reservation. A failed probe owns nothing to release.
        stage2_probe_chassis $chassis $locations
        if {[catch {
            set result [stage2_checked [sth::connect -device $chassis -port_list $locations]]
            if {[keylget result offline]} {error "TestCenter stayed in offline mode for live request"}
            puts "CONNECT $result"
            set handles {}
            foreach port $locations {lappend handles [keylget result port_handle.$chassis.$port]}
        } openErr openOpts]} {
            # An incomplete open cannot establish which requested ports we own.
            catch {stc::disconnect $chassis}
            return -options $openOpts $openErr
        }
        set ::stage2_chassis $chassis
        set ::stage2_locations $locations
        set ::stage2_ports $handles
        set ::stage2_mode $mode
        return $handles
    } else {
        error "Unsupported session mode: $mode"
    }
    puts "CONNECT $result"
    set handles {}
    foreach port $locations {lappend handles [keylget result port_handle.$chassis.$port]}
    set ::stage2_chassis $chassis
    set ::stage2_locations $locations
    set ::stage2_ports $handles
    set ::stage2_mode $mode
    return $handles
}

proc stage2_save {xml} {
    set receipt [stc::perform SaveAsXml -Config system1 -FileName $xml -SaveDefault true]
    if {![dict exists $receipt -State] || [dict get $receipt -State] ne "COMPLETED"
        || ![file isfile $xml] || [file size $xml] == 0} {
        error "SaveAsXml did not complete: $receipt"
    }
    return $receipt
}

proc stage2_find_summary_db {{pattern "*Summary*.db"}} {
    set candidates {}
    set queue [list [pwd]]
    while {[llength $queue] > 0} {
        set dir [lindex $queue 0]
        set queue [lrange $queue 1 end]
        foreach f [glob -nocomplain -directory $dir -types f $pattern] {
            if {[file size $f] > 0} {lappend candidates $f}
        }
        foreach sub [glob -nocomplain -directory $dir -types d *] {
            lappend queue $sub
        }
    }
    if {![llength $candidates]} {return ""}
    set best [lindex $candidates 0]
    set bestTime [file mtime $best]
    foreach f [lrange $candidates 1 end] {
        set mt [file mtime $f]
        if {$mt >= $bestTime} {
            set best $f
            set bestTime $mt
        }
    }
    return $best
}

proc stage2_live_attach_and_status {ports locations} {
    stc::apply
    set needAttach {}
    foreach p $ports {
        set on ""
        catch {set on [stc::get $p -Online]}
        if {$on ne "TRUE" && $on ne "true" && $on ne "1"} {
            lappend needAttach $p
        }
    }
    if {[llength $needAttach]} {
        stc::perform AttachPorts -portList $needAttach -autoConnect TRUE
        stc::apply
    }
    set rows {}
    foreach loc $locations p $ports {
        set online ""
        set linkStatus ""
        set lineSpeed ""
        catch {set online [stc::get $p -Online]}
        catch {
            set phy [stc::get $p -ActivePhy-targets]
            if {[llength $phy]} {
                set p0 [lindex $phy 0]
                catch {set linkStatus [stc::get $p0 -LinkStatus]}
                catch {set lineSpeed [stc::get $p0 -LineSpeedStatus]}
            }
        }
        lappend rows [stage2_json_obj [list \
            port [stage2_json_str $loc] \
            online [stage2_json_str $online] \
            link_status [stage2_json_str $linkStatus] \
            line_speed_status [stage2_json_str $lineSpeed] \
        ]]
    }
    return [stage2_json_arr $rows]
}

# Read one required handle or state without abandoning stop attempts on other ports.
proc stage2_stop_read {object attr} {
    upvar 1 errors errors
    if {$object eq ""} {return ""}
    if {[catch {stc::get $object $attr} value] || [llength $value] != 1} {
        lappend errors [stage2_json_str "Cannot read $object $attr: $value"]
        return ""
    }
    return $value
}

proc stage2_live_stop {ports locations} {
    set errors {}
    set seq [stage2_stop_read system1 -children-Sequencer]
    set seqState [stage2_stop_read $seq -State]
    if {$seq ne "" && $seqState ne "IDLE"} {
        if {[catch {stc::perform SequencerStop} err]} {
            lappend errors [stage2_json_str "SequencerStop: $err"]
        }
    }
    if {![llength $ports] || "" in $ports || [llength $ports] != [llength $locations]
        || [llength [lsort -unique $ports]] != [llength $ports]} {
        lappend errors [stage2_json_str "Missing handles for selected ports: $locations"]
    }
    foreach kind {Generator Analyzer} {
        set running {}
        foreach p $ports {
            set h [stage2_stop_read $p -children-$kind]
            set handles($p,$kind) $h
            if {$h ne "" && [stage2_stop_read $h -State] ne "STOPPED"} {
                lappend running $h
            }
        }
        if {[llength $running]} {
            set cmd "${kind}Stop"
            if {[catch {stc::perform $cmd -${kind}List $running} err]} {
                lappend errors [stage2_json_str "$cmd: $err"]
            }
        }
    }
    set project [stage2_stop_read system1 -children-Project]
    foreach cls {BgpRouterConfig Ospfv2RouterConfig Dhcpv4BlockConfig} {
        if {[catch {
            set objs [dict get [stc::perform GetObjectsCommand -ClassName $cls -RootList $project] -ObjectList]
            if {[llength $objs]} {
                switch -- $cls {
                    BgpRouterConfig {stage2_checked [sth::emulation_bgp_control -mode stop -handle all]}
                    Ospfv2RouterConfig {stage2_checked [sth::emulation_ospf_control -mode stop -handle all]}
                    Dhcpv4BlockConfig {stage2_checked [sth::emulation_dhcp_control -action abort -port_handle all]}
                }
            }
        } err]} {
            lappend errors [stage2_json_str "$cls stop: $err"]
        }
    }
    # Use the same observations for the boolean and the returned per-port states.
    for {set attempt 0} {$attempt < 10} {incr attempt} {
        set seqState [stage2_stop_read $seq -State]
        set allStopped [expr {$seqState eq "IDLE"}]
        foreach kind {Generator Analyzer} {
            set states($kind) {}
            foreach p $ports loc $locations {
                if {$p eq ""} {continue}
                set state [stage2_stop_read $handles($p,$kind) -State]
                if {$state ne "STOPPED"} {set allStopped 0}
                lappend states($kind) $loc [stage2_json_str $state]
            }
        }
        if {$allStopped || [llength $errors]} {break}
        after 200
    }
    return [stage2_json_obj [list \
        stopped_observed [stage2_json_bool [expr {$allStopped && ![llength $errors]}]] \
        sequencer_state [stage2_json_str $seqState] \
        generator_states [stage2_json_obj $states(Generator)] \
        analyzer_states [stage2_json_obj $states(Analyzer)] \
        errors [stage2_json_arr $errors] \
    ]]
}

proc stage2_release_locations {chassis locations} {
    set cspList {}
    foreach loc $locations {lappend cspList "$chassis/$loc"}
    set receipt [stc::perform ReleasePort -Location $cspList]
    if {![dict exists $receipt -State] || [dict get $receipt -State] ne "COMPLETED"} {
        error "ReleasePort did not complete: $receipt"
    }
}

proc stage2_live_release {chassis locations ports} {
    set errors {}
    set released 0
    if {[llength $ports]} {
        if {[catch {stage2_checked [sth::cleanup_session -port_list $ports -clean_dbfile 0]} err]} {
            lappend errors [stage2_json_str "cleanup_session: $err"]
        } else {
            set released 1
        }
    }
    if {!$released} {
        if {[catch {stage2_release_locations $chassis $locations} err]} {
            lappend errors [stage2_json_str "ReleasePort: $err"]
        } else {
            set released 1
        }
        catch {stc::disconnect $chassis}
    }
    return [stage2_json_obj [list \
        ports_released [stage2_json_bool $released] \
        errors [stage2_json_arr $errors] \
    ]]
}

proc stage2_sequencer_live_start {} {
    set seq [stc::get system1 -children-Sequencer]
    if {[llength $seq] != 1} {error "Expected one Sequencer object, found: $seq"}
    stc::perform SequencerStart
    return [stage2_json_obj [list started "true" kind [stage2_json_str "sequencer"]]]
}

proc stage2_sequencer_live_poll {} {
    set seq [stc::get system1 -children-Sequencer]
    set state [stc::get $seq -State]
    set testState [stc::get $seq -TestState]
    set currentCmd ""
    catch {set currentCmd [stc::get $seq -CurrentCommand]}
    if {[string match -nocase "*FAILED*" $testState] || $state eq "PAUSE"} {
        set stoppedCmd ""
        set stoppedReason ""
        set stopName ""
        catch {set stoppedCmd [stc::get $seq -StoppedCommand]}
        if {$stoppedCmd eq ""} {catch {set stoppedCmd [stc::get $seq -PausedCommand]}}
        if {$stoppedCmd ne ""} {
            catch {set stopName [stc::get $stoppedCmd -Name]}
            if {[catch {set stoppedReason [stc::get $stoppedCmd -StoppedReason]}] || $stoppedReason eq ""} {
                catch {set stoppedReason [stc::get $stoppedCmd -Status]}
            }
        }
        error "Sequencer halted ($state / $testState) at \"$stopName\" ($stoppedCmd): $stoppedReason"
    }
    # STC 5.18 Sequencer enters WAIT while executing sub-commands (e.g. WaitCommand),
    # so only IDLE/PAUSE/FINALIZE mean execution has ended.
    return [stage2_json_obj [list \
        running [stage2_json_bool [expr {$state in {RUNNING WAIT}}]] \
        state [stage2_json_str $state] \
        test_state [stage2_json_str $testState] \
        current_command [stage2_json_str $currentCmd] \
    ]]
}

# Fallback/stub helper only: live runs read .db files via Python live_results.py
# because TestCenter 5.18's tclsqlite3_64.dll corrupts SQLite REAL columns on 64-bit Tcl.
proc stage2_sqlite_query {dbFile query colMap} {
    package require sqlite3
    set rows {}
    sqlite3 stage2db $dbFile
    try {
        stage2db eval $query row {
            set kv {}
            foreach {col outKey kind} $colMap {
                if {[info exists row($col)]} {
                    set v $row($col)
                    if {$kind eq "num"} {
                        lappend kv $outKey [stage2_json_num $v]
                    } elseif {$kind eq "bool"} {
                        set b [expr {$v eq "1" || [string equal -nocase $v "TRUE"] || [string equal -nocase $v "PASSED"]}]
                        lappend kv $outKey [stage2_json_bool $b]
                    } else {
                        lappend kv $outKey [stage2_json_str $v]
                    }
                }
            }
            lappend rows [stage2_json_obj $kv]
        }
    } finally {
        catch {stage2db close}
    }
    return $rows
}

proc stage2_emergency_release {chassis locations} {
    package require -exact SpirentTestCenter 5.18
    set released 0
    set errors {}
    if {[catch {stc::connect $chassis} err]} {
        lappend errors [stage2_json_str "connect: $err"]
    } else {
        # A new session cannot prove ownership. Never reserve a port to release it.
        if {[catch {stage2_release_locations $chassis $locations} err]} {
            lappend errors [stage2_json_str "ReleasePort: $err"]
        } else {
            set released 1
        }
        catch {stc::disconnect $chassis}
    }
    return [stage2_json_obj [list \
        ports_released [stage2_json_bool $released] \
        errors [stage2_json_arr $errors] \
    ]]
}

proc stage2_probe_chassis {chassis {required {}}} {
    set available {}
    package require -exact SpirentTestCenter 5.18
    stc::perform ChassisConnect -Hostname $chassis -TimeoutInSec 15
    set chassisInfo {}
    set modules {}
    set ports {}
    try {
        set pcm [lindex [stc::get system1 -children-PhysicalChassisManager] 0]
        set chassisList [stc::get $pcm -children-PhysicalChassis]
        if {[llength $chassisList] != 1} {error "Expected one chassis for $chassis"}
        foreach ch $chassisList {
            set chHost ""; set chModel ""; set chSerial ""; set chFw ""; set chSlots ""; set chStatus ""
            catch {set chHost [stc::get $ch -Hostname]}
            catch {set chModel [stc::get $ch -Model]}
            catch {set chSerial [stc::get $ch -SerialNum]}
            catch {set chFw [stc::get $ch -FirmwareVersion]}
            catch {set chSlots [stc::get $ch -SlotCount]}
            catch {set chStatus [stc::get $ch -Status]}
            lappend chassisInfo [stage2_json_obj [list \
                hostname [stage2_json_str $chHost] \
                model [stage2_json_str $chModel] \
                serial [stage2_json_str $chSerial] \
                firmware [stage2_json_str $chFw] \
                slot_count [stage2_json_str $chSlots] \
                status [stage2_json_str $chStatus] \
            ]]
            foreach mod [stc::get $ch -children-PhysicalTestModule] {
                set mIdx ""; set mModel ""; set mDesc ""; set mPorts ""; set mLicSpeeds ""; set mStatus ""
                catch {set mIdx [stc::get $mod -Index]}
                catch {set mModel [stc::get $mod -Model]}
                catch {set mDesc [stc::get $mod -Description]}
                catch {set mPorts [stc::get $mod -PortCount]}
                catch {set mLicSpeeds [stc::get $mod -LicensedSpeeds]}
                catch {set mStatus [stc::get $mod -Status]}
                lappend modules [stage2_json_obj [list \
                    slot [stage2_json_str $mIdx] \
                    model [stage2_json_str $mModel] \
                    description [stage2_json_str $mDesc] \
                    port_count [stage2_json_str $mPorts] \
                    licensed_speeds [stage2_json_str $mLicSpeeds] \
                    status [stage2_json_str $mStatus] \
                ]]
                foreach pg [stc::get $mod -children-PhysicalPortGroup] {
                    set pgOwnState ""; set pgResBy ""; set pgOwnUser ""; set pgOwnHost ""; set pgStatus ""
                    catch {set pgOwnState [stc::get $pg -OwnershipState]}
                    catch {set pgResBy [stc::get $pg -ReservedByUser]}
                    catch {set pgOwnUser [stc::get $pg -OwnerUserId]}
                    catch {set pgOwnHost [stc::get $pg -OwnerHostname]}
                    catch {set pgStatus [stc::get $pg -Status]}
                    foreach pp [stc::get $pg -children-PhysicalPort] {
                        set pIdx ""; set loc ""; set pPeerCh ""; set pPeerPt ""; set pPeerAlive ""
                        catch {set pIdx [stc::get $pp -Index]}
                        catch {set loc [stc::get $pp -Location]}
                        catch {set pPeerCh [stc::get $pp -PeerChassisId]}
                        catch {set pPeerPt [stc::get $pp -PeerPortId]}
                        catch {set pPeerAlive [stc::get $pp -PeerIsAlive]}
                        set portId "$mIdx/$pIdx"
                        set free [expr {$pgStatus eq "MODULE_STATUS_UP" &&
                            $pgOwnState eq "OWNERSHIP_STATE_AVAILABLE" &&
                            [string is false -strict $pgResBy] &&
                            [string is false -strict $pPeerAlive]}]
                        if {$free} {lappend available $portId}
                        if {[llength $required]} {continue}
                        lappend ports [stage2_json_obj [list \
                            available_for_live [stage2_json_bool $free] \
                            port [stage2_json_str $portId] \
                            slot [stage2_json_str $mIdx] \
                            location [stage2_json_str $loc] \
                            pg_status [stage2_json_str $pgStatus] \
                            ownership_state [stage2_json_str $pgOwnState] \
                            reserved_by_user [stage2_json_str $pgResBy] \
                            owner_user [stage2_json_str $pgOwnUser] \
                            owner_host [stage2_json_str $pgOwnHost] \
                            peer_chassis [stage2_json_str $pPeerCh] \
                            peer_port [stage2_json_str $pPeerPt] \
                            peer_alive [stage2_json_str $pPeerAlive] \
                        ]]
                    }
                }
            }
        }
    } finally {
        catch {stc::perform ChassisDisconnect -Hostname $chassis}
    }
    foreach port $required {
        if {$port ni $available} {error "Port $port is unavailable or its status is unknown"}
    }
    return [stage2_json_obj [list \
        chassis [stage2_json_arr $chassisInfo] \
        modules [stage2_json_arr $modules] \
        ports [stage2_json_arr $ports] \
    ]]
}
