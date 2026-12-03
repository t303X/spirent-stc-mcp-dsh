# Configure HLT raw streams and protocol emulation in the current offline session.

proc stage2_traffic_options {params fields} {
    set options {}
    foreach field $fields {
        if {[dict exists $params $field]} {
            lappend options -$field [dict get $params $field]
        }
    }
    return $options
}

proc stage2_traffic_ports {params ports} {
    set handles {}
    foreach location [dict get $params ports] handle $ports {
        dict set handles $location $handle
    }
    return $handles
}

proc stage2_traffic {params ports} {
    # Keep expect, duration_sec and max_loss_pct in the saved request for live observation.
    set handles [stage2_traffic_ports $params $ports]
    set receipts {}
    foreach stream [dict get $params streams] {
        set tx [dict get $handles [dict get $stream tx_port]]
        set receivers {}
        foreach location [dict get $stream rx_ports] {
            lappend receivers [dict get $handles $location]
        }
        set encap [expr {[dict exists $stream vlan_id] ? "ethernet_ii_vlan" : "ethernet_ii"}]
        set options [stage2_traffic_options $stream {
            name frame_size rate_pps rate_percent rate_bps mac_src mac_dst ether_type
            vlan_id vlan_user_priority l3_protocol l4_protocol ip_src_addr ip_dst_addr ip_dscp
            ipv6_src_addr ipv6_dst_addr tcp_src_port tcp_dst_port udp_src_port udp_dst_port
        }]
        if {[llength $receivers]} {lappend options -dest_port_list $receivers}
        if {[dict exists $stream l3_protocol]} {
            set family [dict get $stream l3_protocol]
            set prefix [expr {$family eq "ipv6" ? "ipv6" : "ip"}]
            lappend options -${prefix}_src_mode fixed -${prefix}_dst_mode fixed
        }
        set result [stage2_checked [sth::traffic_config -mode create -port_handle $tx \
            -l2_encap $encap -length_mode fixed \
            -transmit_mode continuous -disable_signature 0 {*}$options]]
        set handle [keylget result stream_id]
        if {[llength $handle] != 1} {error "HLT traffic_config did not return one stream ID"}
        set configured [stc::get $handle -ExpectedRx-targets]
        if {[lsort $configured] ne [lsort $receivers]} {
            error "HLT stream $handle did not retain the expected receiving ports"
        }
        lappend receipts $result
    }
    return $receipts
}

proc stage2_protocol_session {session handles} {
    set portLoc [dict get $session port]
    set port [dict get $handles $portLoc]
    set protocol [dict get $session protocol]
    switch -- $protocol {
        bgp {
            set options [stage2_traffic_options $session {
                local_as remote_as local_ip_addr remote_ip_addr next_hop_ip netmask local_router_id
            }]
            set result [stage2_checked [sth::emulation_bgp_config -mode enable -port_handle $port \
                -count 1 -ip_version 4 -active_connect_enable 1 -ipv4_unicast_nlri 1 {*}$options]]
            set devHandle [lindex [keylget result handles] 0]
            lappend ::stage2_proto_sessions [dict create protocol bgp port $portLoc \
                port_handle $port handle $devHandle session $session]
        }
        ospf {
            set options [stage2_traffic_options $session {
                intf_ip_addr gateway_ip_addr intf_prefix_length router_id area_id network_type
            }]
            set result [stage2_checked [sth::emulation_ospf_config -mode create -port_handle $port \
                -count 1 -session_type ospfv2 {*}$options]]
            set devHandle [lindex [keylget result handles] 0]
            lappend ::stage2_proto_sessions [dict create protocol ospf port $portLoc \
                port_handle $port handle $devHandle session $session]
        }
        dhcp {
            set options [stage2_traffic_options $session {request_rate release_rate}]
            set portResult [stage2_checked [sth::emulation_dhcp_config -mode create \
                -port_handle $port {*}$options]]
            set mac [string map {: .} [dict get $session mac_addr]]
            set groupResult [stage2_checked [sth::emulation_dhcp_group_config -mode create \
                -handle [keylget portResult handles] -encap ethernet_ii -protocol dhcpoe \
                -num_sessions [dict get $session num_sessions] -mac_addr $mac \
                -mac_addr_step 00.00.00.00.00.01]]
            set grpHandle [lindex [keylget groupResult handles] 0]
            lappend ::stage2_proto_sessions [dict create protocol dhcp port $portLoc \
                port_handle $port handle $grpHandle session $session]
            set result [dict create port $portResult group $groupResult]
        }
        default {error "Unsupported HLT protocol $protocol"}
    }
    return [dict create protocol $protocol port_location $portLoc port_handle $port result $result]
}

proc stage2_protocol {params ports} {
    set ::stage2_proto_sessions {}
    set handles [stage2_traffic_ports $params $ports]
    set receipts {}
    if {[dict exists $params sessions]} {
        set sessionReceipts {}
        foreach session [dict get $params sessions] {
            lappend sessionReceipts [stage2_protocol_session $session $handles]
        }
        dict set receipts sessions $sessionReceipts
    } else {
        set one [stage2_protocol_session $params $handles]
        dict set receipts [dict get $one protocol] [dict get $one result]
    }
    if {[dict exists $params streams] && [llength [dict get $params streams]]} {
        dict set receipts traffic [stage2_traffic $params $ports]
    }
    return $receipts
}

proc stage2_port_loc_map {ports} {
    set locMap {}
    foreach p $ports {
        set loc $p
        catch {set loc [join [lrange [split [stc::get $p -Location] /] end-1 end] /]}
        dict set locMap $p $loc
    }
    return $locMap
}

proc stage2_traffic_live_start {ports} {
    set project [stc::get system1 -children-Project]
    set ::stage2_traffic_datasets {}
    foreach {cfg res} {
        Generator GeneratorPortResults
        Analyzer AnalyzerPortResults
        StreamBlock TxStreamResults
        StreamBlock RxStreamSummaryResults
        Analyzer RxStreamResults
    } {
        catch {
            lappend ::stage2_traffic_datasets [stc::subscribe -Parent $project \
                -ConfigType $cfg -ResultType $res]
        }
    }
    catch {stc::perform ResultsClearAll -PortList $ports}
    set analyzers {}
    set generators {}
    foreach p $ports {
        set ana [stc::get $p -children-Analyzer]
        if {$ana ne ""} {lappend analyzers $ana}
        if {[llength [stc::get $p -children-StreamBlock]]} {
            set gen [stc::get $p -children-Generator]
            if {$gen ne ""} {lappend generators $gen}
        }
    }
    if {[llength $analyzers]} {stc::perform AnalyzerStart -AnalyzerList $analyzers}
    if {[llength $generators]} {stc::perform GeneratorStart -GeneratorList $generators}
    return [stage2_json_obj [list started "true" kind [stage2_json_str "traffic"]]]
}

proc stage2_traffic_live_poll {ports} {
    set running 0
    set genItems {}
    set locMap [stage2_port_loc_map $ports]
    foreach p $ports {
        set gen [stc::get $p -children-Generator]
        if {$gen ne ""} {
            set gs ""
            catch {set gs [stc::get $gen -State]}
            if {$gs eq "RUNNING"} {set running 1}
            lappend genItems [dict get $locMap $p] [stage2_json_str $gs]
        }
    }
    return [stage2_json_obj [list \
        running [stage2_json_bool $running] \
        generator_states [stage2_json_obj $genItems] \
    ]]
}

proc stage2_traffic_live_stop_streams {ports} {
    set generators {}
    set analyzers {}
    foreach p $ports {
        set gen [stc::get $p -children-Generator]
        if {$gen ne ""} {
            set gs ""
            catch {set gs [stc::get $gen -State]}
            if {$gs eq "RUNNING"} {lappend generators $gen}
        }
        set ana [stc::get $p -children-Analyzer]
        if {$ana ne ""} {
            set as ""
            catch {set as [stc::get $ana -State]}
            if {$as eq "RUNNING"} {lappend analyzers $ana}
        }
    }
    if {[llength $generators]} {catch {stc::perform GeneratorStop -GeneratorList $generators}}
    after 500
    if {[info exists ::stage2_traffic_datasets]} {
        foreach ds $::stage2_traffic_datasets {
            catch {stc::perform RefreshResultView -ResultDataSet $ds}
        }
    }
    if {[llength $analyzers]} {catch {stc::perform AnalyzerStop -AnalyzerList $analyzers}}
}

proc stage2_traffic_live_rows {ports} {
    if {[info exists ::stage2_traffic_datasets]} {
        foreach ds $::stage2_traffic_datasets {
            catch {stc::perform RefreshResultView -ResultDataSet $ds}
        }
    }
    set locMap [stage2_port_loc_map $ports]
    set rows {}
    foreach p $ports {
        set loc [dict get $locMap $p]
        set txTotal 0
        set rxSig 0
        set rxTotal 0
        set gen [stc::get $p -children-Generator]
        if {$gen ne ""} {
            set gres [stc::get $gen -children-GeneratorPortResults]
            if {[llength $gres]} {
                catch {set txTotal [stc::get [lindex $gres 0] -TotalFrameCount]}
            }
        }
        set ana [stc::get $p -children-Analyzer]
        if {$ana ne ""} {
            set ares [stc::get $ana -children-AnalyzerPortResults]
            if {[llength $ares]} {
                catch {set rxSig [stc::get [lindex $ares 0] -SigFrameCount]}
                catch {set rxTotal [stc::get [lindex $ares 0] -TotalFrameCount]}
            }
        }
        lappend rows [stage2_json_obj [list \
            row_type [stage2_json_str "port"] \
            port [stage2_json_str $loc] \
            tx_total_frames [stage2_json_num $txTotal 0] \
            rx_sig_frames [stage2_json_num $rxSig 0] \
            rx_total_frames [stage2_json_num $rxTotal 0] \
        ]]
    }
    set stats ""
    catch {set stats [sth::traffic_stats -mode streams -port_handle $ports]}
    foreach p $ports {
        set txLoc [dict get $locMap $p]
        foreach sb [stc::get $p -children-StreamBlock] {
            set sbName ""
            catch {set sbName [stc::get $sb -Name]}
            set rxLocs {}
            foreach rxH [stc::get $sb -ExpectedRx-targets] {
                if {[dict exists $locMap $rxH]} {
                    lappend rxLocs [stage2_json_str [dict get $locMap $rxH]]
                }
            }
            set txFrames ""
            set rxFrames ""
            set expectedRxFrames ""
            set nativeLost ""
            set nativeLossPct ""
            set minLat ""
            set avgLat ""
            set maxLat ""
            set rxByPortDict [dict create]
            set statsOk 0
            catch {set statsOk [expr {$stats ne "" && [keylget stats status]}]}
            if {$statsOk} {
                catch {set txFrames [keylget stats $p.stream.$sb.tx.total_pkts]}
                catch {set rxFrames [keylget stats $p.stream.$sb.rx.total_pkts]}
                catch {set minLat [keylget stats $p.stream.$sb.rx.min_delay]}
                catch {set avgLat [keylget stats $p.stream.$sb.rx.avg_delay]}
                catch {set maxLat [keylget stats $p.stream.$sb.rx.max_delay]}
            }
            catch {
                # Prefer native TxStreamResults/RxStreamSummaryResults counts over
                # sth::traffic_stats, which can double-count tx_frames on live runs.
                set txResList [stc::get $sb -children-TxStreamResults]
                if {[llength $txResList]} {
                    set tr0 [lindex $txResList 0]
                    set nativeTx ""
                    catch {set nativeTx [stc::get $tr0 -FrameCount]}
                    if {[stage2_is_json_num $nativeTx]} {
                        set txFrames $nativeTx
                    }
                    catch {set expectedRxFrames [stc::get $tr0 -ExpectedRxFrameCount]}
                }
                set rxSumList [stc::get $sb -children-RxStreamSummaryResults]
                if {[llength $rxSumList]} {
                    set rs0 [lindex $rxSumList 0]
                    set nativeRx ""
                    catch {set nativeRx [stc::get $rs0 -FrameCount]}
                    if {[stage2_is_json_num $nativeRx]} {
                        set rxFrames $nativeRx
                    }
                    catch {set nativeLost [stc::get $rs0 -DroppedFrameCount]}
                    catch {set nativeLossPct [stc::get $rs0 -DroppedFramePercent]}
                    if {[catch {set perRx [stc::get $rs0 -summaryresultchild-Targets]}] == 0} {
                        foreach rxRes $perRx {
                            set ana ""
                            set rxP ""
                            set rCnt ""
                            catch {set ana [stc::get $rxRes -parent]}
                            if {$ana ne ""} {catch {set rxP [stc::get $ana -parent]}}
                            if {$rxP ne "" && [dict exists $locMap $rxP]} {
                                catch {set rCnt [stc::get $rxRes -FrameCount]}
                                set rLoc [dict get $locMap $rxP]
                                set rNum [expr {[stage2_is_json_num $rCnt] ? double($rCnt) : 0.0}]
                                set prev [expr {[dict exists $rxByPortDict $rLoc] ? [dict get $rxByPortDict $rLoc] : 0.0}]
                                dict set rxByPortDict $rLoc [expr {$prev + $rNum}]
                            }
                        }
                    }
                }
            }
            set rxByPortPairs {}
            dict for {rLoc rTotal} $rxByPortDict {
                lappend rxByPortPairs $rLoc [stage2_json_num $rTotal 0]
            }
            set txNum [expr {[stage2_is_json_num $txFrames] ? double($txFrames) : 0.0}]
            set rxNum [expr {[stage2_is_json_num $rxFrames] ? double($rxFrames) : 0.0}]
            if {[stage2_is_json_num $expectedRxFrames] && double($expectedRxFrames) >= 0} {
                set expectedTotal [expr {double($expectedRxFrames)}]
            } else {
                set expectedTotal [expr {$txNum * [llength $rxLocs]}]
            }
            if {$expectedTotal <= 0} {
                set lost 0.0
                set lossPct 0.0
            } else {
                # Do not trust DroppedFrameCount=0 on total/tail loss: RxStreamSummaryResults
                # reports 0 dropped when 0 frames arrive (no sequence gap is observed).
                set computedLost [expr {$expectedTotal > $rxNum ? ($expectedTotal - $rxNum) : 0.0}]
                set computedPct [expr {$computedLost * 100.0 / $expectedTotal}]
                if {[stage2_is_json_num $nativeLost] && double($nativeLost) > $computedLost} {
                    set lost [expr {double($nativeLost)}]
                    if {[stage2_is_json_num $nativeLossPct] && double($nativeLossPct) >= 0} {
                        set lossPct [expr {double($nativeLossPct)}]
                    } else {
                        set lossPct [expr {$lost * 100.0 / $expectedTotal}]
                    }
                } else {
                    set lost $computedLost
                    set lossPct $computedPct
                }
            }
            lappend rows [stage2_json_obj [list \
                row_type [stage2_json_str "stream"] \
                stream_id [stage2_json_str $sb] \
                name [stage2_json_str $sbName] \
                tx_port [stage2_json_str $txLoc] \
                rx_ports [stage2_json_arr $rxLocs] \
                tx_frames [stage2_json_num $txFrames 0] \
                expected_rx_frames [stage2_json_num $expectedTotal 0] \
                rx_frames [stage2_json_num $rxFrames 0] \
                rx_by_port [stage2_json_obj $rxByPortPairs] \
                frame_lost [stage2_json_num $lost 0] \
                frame_loss_pct [stage2_json_num $lossPct 0] \
                min_latency_us [stage2_json_num $minLat] \
                avg_latency_us [stage2_json_num $avgLat] \
                max_latency_us [stage2_json_num $maxLat] \
            ]]
        }
    }
    if {[info exists ::stage2_traffic_datasets]} {
        foreach ds $::stage2_traffic_datasets {
            catch {stc::unsubscribe $ds}
        }
        set ::stage2_traffic_datasets {}
    }
    return $rows
}

proc stage2_traffic_live_collect {ports} {
    stage2_traffic_live_stop_streams $ports
    return [stage2_json_arr [stage2_traffic_live_rows $ports]]
}

proc stage2_protocol_live_start {} {
    set project [stc::get system1 -children-Project]
    set ::stage2_proto_datasets {}
    foreach {cfg res} {
        BgpRouterConfig BgpRouterResults
        Ospfv2RouterConfig Ospfv2RouterResults
        Dhcpv4BlockConfig Dhcpv4BlockResults
    } {
        catch {
            lappend ::stage2_proto_datasets [stc::subscribe -Parent $project \
                -ConfigType $cfg -ResultType $res]
        }
    }
    foreach entry $::stage2_proto_sessions {
        set proto [dict get $entry protocol]
        set h [dict get $entry handle]
        switch -- $proto {
            bgp {stage2_checked [sth::emulation_bgp_control -mode start -handle $h]}
            ospf {stage2_checked [sth::emulation_ospf_control -mode start -handle $h]}
            dhcp {stage2_checked [sth::emulation_dhcp_control -action bind -handle $h]}
        }
    }
    return [stage2_json_obj [list started "true" kind [stage2_json_str "protocol"]]]
}

proc stage2_protocol_live_poll {} {
    if {[info exists ::stage2_proto_datasets]} {
        foreach ds $::stage2_proto_datasets {
            catch {stc::perform RefreshResultView -ResultDataSet $ds}
        }
    }
    set allUp 1
    set items {}
    foreach entry $::stage2_proto_sessions {
        set proto [dict get $entry protocol]
        set loc [dict get $entry port]
        set h [dict get $entry handle]
        set session [dict get $entry session]
        set up 0
        set state ""
        switch -- $proto {
            bgp {
                set cfg ""
                catch {set cfg [stc::get $h -children-BgpRouterConfig]}
                if {$cfg ne ""} {catch {set state [stc::get $cfg -RouterState]}}
                set up [expr {[string equal -nocase $state "ESTABLISHED"]}]
            }
            ospf {
                set cfg ""
                catch {set cfg [stc::get $h -children-Ospfv2RouterConfig]}
                if {$cfg ne ""} {catch {set state [stc::get $cfg -AdjacencyStatus]}}
                set up [expr {[string equal -nocase $state "FULL"]}]
            }
            dhcp {
                set target [dict get $session num_sessions]
                set bound 0
                set stats ""
                set statsOk 0
                if {![catch {set stats [sth::emulation_dhcp_stats -handle $h -action collect -mode session]}]} {
                    catch {set statsOk [expr {$stats ne "" && [keylget stats status]}]}
                }
                if {$statsOk} {
                    catch {set bound [keylget stats group.$h.currently_bound]}
                }
                set state "bound:$bound/$target"
                set up [expr {$bound == $target}]
            }
        }
        if {!$up} {set allUp 0}
        lappend items [stage2_json_obj [list \
            protocol [stage2_json_str $proto] \
            port [stage2_json_str $loc] \
            state [stage2_json_str $state] \
            up [stage2_json_bool $up] \
        ]]
    }
    return [stage2_json_obj [list \
        all_up [stage2_json_bool $allUp] \
        sessions [stage2_json_arr $items] \
    ]]
}

proc stage2_protocol_live_collect {params ports} {
    if {[info exists ::stage2_proto_datasets]} {
        foreach ds $::stage2_proto_datasets {
            catch {stc::perform RefreshResultView -ResultDataSet $ds}
        }
    }
    set rows {}
    foreach entry $::stage2_proto_sessions {
        set proto [dict get $entry protocol]
        set loc [dict get $entry port]
        set h [dict get $entry handle]
        set session [dict get $entry session]
        switch -- $proto {
            bgp {
                set cfg ""
                catch {set cfg [stc::get $h -children-BgpRouterConfig]}
                set state ""
                set res {}
                if {$cfg ne ""} {
                    catch {set state [stc::get $cfg -RouterState]}
                    catch {set res [stc::get $cfg -children-BgpRouterResults]}
                }
                set upCnt 0
                set txOpen 0
                set rxOpen 0
                set txKa 0
                set rxKa 0
                set txUpd 0
                set rxUpd 0
                if {[llength $res]} {
                    set r0 [lindex $res 0]
                    catch {set upCnt [stc::get $r0 -SessionUpCount]}
                    catch {set txOpen [stc::get $r0 -TxOpenCount]}
                    catch {set rxOpen [stc::get $r0 -RxOpenCount]}
                    catch {set txKa [stc::get $r0 -TxKeepAliveCount]}
                    catch {set rxKa [stc::get $r0 -RxKeepAliveCount]}
                    catch {set txUpd [stc::get $r0 -TxAdvertisedUpdateCount]}
                    catch {set rxUpd [stc::get $r0 -RxAdvertisedUpdateCount]}
                }
                lappend rows [stage2_json_obj [list \
                    row_type [stage2_json_str "protocol"] \
                    protocol [stage2_json_str "bgp"] \
                    port [stage2_json_str $loc] \
                    router_id [stage2_json_str [dict get $session local_router_id]] \
                    local_as [stage2_json_num [dict get $session local_as]] \
                    remote_as [stage2_json_num [dict get $session remote_as]] \
                    peer_ip [stage2_json_str [dict get $session remote_ip_addr]] \
                    router_state [stage2_json_str $state] \
                    session_up_count [stage2_json_num $upCnt 0] \
                    tx_open [stage2_json_num $txOpen 0] \
                    rx_open [stage2_json_num $rxOpen 0] \
                    tx_keepalive [stage2_json_num $txKa 0] \
                    rx_keepalive [stage2_json_num $rxKa 0] \
                    tx_update [stage2_json_num $txUpd 0] \
                    rx_update [stage2_json_num $rxUpd 0] \
                ]]
            }
            ospf {
                set cfg ""
                catch {set cfg [stc::get $h -children-Ospfv2RouterConfig]}
                set rstate ""
                set adj ""
                set res {}
                if {$cfg ne ""} {
                    catch {set rstate [stc::get $cfg -RouterState]}
                    catch {set adj [stc::get $cfg -AdjacencyStatus]}
                    catch {set res [stc::get $cfg -children-Ospfv2RouterResults]}
                }
                set upCnt 0
                set txHello 0
                set rxHello 0
                if {[llength $res]} {
                    set r0 [lindex $res 0]
                    catch {set upCnt [stc::get $r0 -SessionUpCount]}
                    catch {set txHello [stc::get $r0 -TxHello]}
                    catch {set rxHello [stc::get $r0 -RxHello]}
                }
                lappend rows [stage2_json_obj [list \
                    row_type [stage2_json_str "protocol"] \
                    protocol [stage2_json_str "ospf"] \
                    port [stage2_json_str $loc] \
                    router_id [stage2_json_str [dict get $session router_id]] \
                    area_id [stage2_json_str [dict get $session area_id]] \
                    router_state [stage2_json_str $rstate] \
                    adjacency_status [stage2_json_str $adj] \
                    session_up_count [stage2_json_num $upCnt 0] \
                    tx_hello [stage2_json_num $txHello 0] \
                    rx_hello [stage2_json_num $rxHello 0] \
                ]]
            }
            dhcp {
                set blockState ""
                catch {set blockState [stc::get $h -BlockState]}
                set attempted 0
                set bound 0
                set totalBound 0
                set failed 0
                set stats ""
                set statsOk 0
                if {![catch {set stats [sth::emulation_dhcp_stats -handle $h -action collect -mode session]}]} {
                    catch {set statsOk [expr {$stats ne "" && [keylget stats status]}]}
                }
                if {$statsOk} {
                    catch {set attempted [keylget stats group.$h.total_attempted]}
                    catch {set bound [keylget stats group.$h.currently_bound]}
                    catch {set totalBound [keylget stats group.$h.total_bound]}
                    catch {set failed [keylget stats group.$h.total_failed]}
                }
                lappend rows [stage2_json_obj [list \
                    row_type [stage2_json_str "protocol"] \
                    protocol [stage2_json_str "dhcp"] \
                    port [stage2_json_str $loc] \
                    num_sessions [stage2_json_num [dict get $session num_sessions]] \
                    block_state [stage2_json_str $blockState] \
                    total_attempted [stage2_json_num $attempted 0] \
                    currently_bound [stage2_json_num $bound 0] \
                    total_bound [stage2_json_num $totalBound 0] \
                    total_failed [stage2_json_num $failed 0] \
                ]]
            }
        }
    }
    if {[dict exists $params streams] && [llength [dict get $params streams]]} {
        stage2_traffic_live_stop_streams $ports
        foreach trow [stage2_traffic_live_rows $ports] {
            lappend rows $trow
        }
    }
    if {[info exists ::stage2_proto_datasets]} {
        foreach ds $::stage2_proto_datasets {
            catch {stc::unsubscribe $ds}
        }
        set ::stage2_proto_datasets {}
    }
    return [stage2_json_arr $rows]
}
