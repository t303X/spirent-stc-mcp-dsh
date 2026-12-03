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

proc stage2_open {chassis locations {mode offline} {break_locks 0}} {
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
        set opts [list -device $chassis -port_list $locations]
        if {$break_locks} {lappend opts -break_locks 1}
        if {[catch {
            set result [stage2_checked [sth::connect {*}$opts]]
            if {[keylget result offline]} {error "TestCenter stayed in offline mode for live request"}
            puts "CONNECT $result"
            set handles {}
            foreach port $locations {lappend handles [keylget result port_handle.$chassis.$port]}
        } openErr openOpts]} {
            set cspList {}
            foreach port $locations {lappend cspList "$chassis/$port"}
            catch {stc::perform ReleasePort -Location $cspList}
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

proc stage2_live_stop {} {
    set errors {}
    set seq {}
    catch {set seq [stc::get system1 -children-Sequencer]}
    set seqState "IDLE"
    if {[llength $seq] == 1} {
        catch {set seqState [stc::get $seq -State]}
        if {$seqState in {RUNNING WAIT}} {
            if {[catch {stc::perform SequencerStop} err]} {
                lappend errors [stage2_json_str "SequencerStop: $err"]
            }
        }
    }
    set ports {}
    set project ""
    catch {set project [stc::get system1 -children-Project]}
    if {$project ne ""} {
        catch {set ports [stc::get $project -children-Port]}
    }
    set runningGens {}
    set runningAnas {}
    foreach p $ports {
        set gen ""
        catch {set gen [stc::get $p -children-Generator]}
        if {$gen ne ""} {
            set gstate ""
            catch {set gstate [stc::get $gen -State]}
            if {$gstate ne "" && $gstate ne "STOPPED"} {lappend runningGens $gen}
        }
        set ana ""
        catch {set ana [stc::get $p -children-Analyzer]}
        if {$ana ne ""} {
            set astate ""
            catch {set astate [stc::get $ana -State]}
            if {$astate ne "" && $astate ne "STOPPED"} {lappend runningAnas $ana}
        }
    }
    if {[llength $runningGens]} {
        if {[catch {stc::perform GeneratorStop -GeneratorList $runningGens} err]} {
            lappend errors [stage2_json_str "GeneratorStop: $err"]
        }
    }
    if {[llength $runningAnas]} {
        if {[catch {stc::perform AnalyzerStop -AnalyzerList $runningAnas} err]} {
            lappend errors [stage2_json_str "AnalyzerStop: $err"]
        }
    }
    foreach cls {BgpRouterConfig Ospfv2RouterConfig Dhcpv4BlockConfig} {
        set objs {}
        catch {set objs [dict get [stc::perform GetObjectsCommand -ClassName $cls -RootList $project] -ObjectList]}
        if {[llength $objs]} {
            switch -- $cls {
                BgpRouterConfig {catch {sth::emulation_bgp_control -mode stop -handle all}}
                Ospfv2RouterConfig {catch {sth::emulation_ospf_control -mode stop -handle all}}
                Dhcpv4BlockConfig {catch {sth::emulation_dhcp_control -action abort -port_handle all}}
            }
        }
    }
    # Observe states up to 2s after issuing stop commands.
    for {set attempt 0} {$attempt < 10} {incr attempt} {
        if {[llength $seq] == 1} {catch {set seqState [stc::get $seq -State]}}
        set allStopped [expr {$seqState ni {RUNNING WAIT}}]
        foreach p $ports {
            set gen [stc::get $p -children-Generator]
            if {$gen ne ""} {
                set gs ""
                catch {set gs [stc::get $gen -State]}
                if {$gs ne "STOPPED"} {set allStopped 0}
            }
        }
        if {$allStopped} {break}
        after 200
    }
    set genItems {}
    set anaItems {}
    foreach p $ports {
        set loc $p
        catch {set loc [join [lrange [split [stc::get $p -Location] /] end-1 end] /]}
        set gen [stc::get $p -children-Generator]
        if {$gen ne ""} {
            set gs ""
            catch {set gs [stc::get $gen -State]}
            lappend genItems $loc [stage2_json_str $gs]
        }
        set ana [stc::get $p -children-Analyzer]
        if {$ana ne ""} {
            set as ""
            catch {set as [stc::get $ana -State]}
            lappend anaItems $loc [stage2_json_str $as]
        }
    }
    return [stage2_json_obj [list \
        stopped_observed [stage2_json_bool $allStopped] \
        sequencer_state [stage2_json_str $seqState] \
        generator_states [stage2_json_obj $genItems] \
        analyzer_states [stage2_json_obj $anaItems] \
        errors [stage2_json_arr $errors] \
    ]]
}

proc stage2_live_release {chassis locations ports} {
    set errors {}
    set released 1
    if {[catch {set res [sth::cleanup_session -port_list $ports -clean_dbfile 0]} err]} {
        set released 0
        lappend errors [stage2_json_str "cleanup_session: $err"]
    } elseif {![keylget res status]} {
        set released 0
        lappend errors [stage2_json_str "cleanup_session: $res"]
    }
    if {!$released} {
        set cspList {}
        foreach loc $locations {lappend cspList "$chassis/$loc"}
        if {[catch {stc::perform ReleasePort -Location $cspList} err]} {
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

proc stage2_emergency_release {chassis locations {revoke_owner 1}} {
    package require -exact SpirentTestCenter 5.18
    set cspList {}
    foreach loc $locations {lappend cspList "$chassis/$loc"}
    set released 1
    set errors {}
    if {[catch {stc::connect $chassis} err]} {
        set released 0
        lappend errors [stage2_json_str "connect: $err"]
    } else {
        # ReleasePortCommand has no -RevokeOwner attribute; if a dead session still holds
        # ownership and revoke_owner is enabled, take ownership via ReservePort -RevokeOwner TRUE
        # and immediately release.
        if {[catch {stc::perform ReleasePort -Location $cspList} err]} {
            if {$revoke_owner} {
                if {[catch {
                    stc::perform ReservePort -Location $cspList -RevokeOwner TRUE
                    stc::perform ReleasePort -Location $cspList
                } revErr]} {
                    set released 0
                    lappend errors [stage2_json_str "ReleasePort: $err; ReservePort+ReleasePort: $revErr"]
                }
            } else {
                set released 0
                lappend errors [stage2_json_str "ReleasePort: $err"]
            }
        }
        catch {stc::disconnect $chassis}
    }
    return [stage2_json_obj [list \
        ports_released [stage2_json_bool $released] \
        errors [stage2_json_arr $errors] \
    ]]
}

proc stage2_probe_chassis {chassis} {
    package require -exact SpirentTestCenter 5.18
    stc::perform ChassisConnect -Hostname $chassis -TimeoutInSec 15
    set chassisInfo {}
    set modules {}
    set ports {}
    try {
        set pcm [lindex [stc::get system1 -children-PhysicalChassisManager] 0]
        foreach ch [stc::get $pcm -children-PhysicalChassis] {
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
                        lappend ports [stage2_json_obj [list \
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
    return [stage2_json_obj [list \
        chassis [stage2_json_arr $chassisInfo] \
        modules [stage2_json_arr $modules] \
        ports [stage2_json_arr $ports] \
    ]]
}
