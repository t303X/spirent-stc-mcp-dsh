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

proc stage2_traffic_hosts {params handles} {
    set hostReceipts {}
    if {![dict exists $params hosts]} {
        return $hostReceipts
    }
    set hostIdx 0
    foreach host [dict get $params hosts] {
        incr hostIdx
        set hport [dict get $handles [dict get $host port]]
        set hopts [list -mode create -port_handle $hport -ip_version ipv4 \
            -intf_ip_addr [dict get $host ip_addr] \
            -gateway_ip_addr [dict get $host gateway] \
            -intf_prefix_len [dict get $host prefix_length] \
            -mac_addr [dict get $host mac_addr] \
            -resolve_gateway_mac true \
            -name "traffic_host_${hostIdx}"]
        if {[dict exists $host enable_ping_response] && [string is true -strict [dict get $host enable_ping_response]]} {
            lappend hopts -enable_ping_response 1
        }
        if {[dict exists $host vlan_id]} {
            set pcp [expr {[dict exists $host vlan_user_priority] ? [dict get $host vlan_user_priority] : 0}]
            lappend hopts -encapsulation ethernet_ii_vlan -vlan_id [dict get $host vlan_id] -vlan_user_pri $pcp
        }
        set hres [stage2_checked [sth::emulation_device_config {*}$hopts]]
        set hostH [lindex [keylget hres handle_list] 0]
        if {$hostH eq ""} {error "HLT emulation_device_config did not return a host handle"}
        lappend ::stage2_traffic_arp_hosts $hostH
        lappend hostReceipts $hres
    }
    return $hostReceipts
}

proc stage2_traffic {params ports} {
    # Keep expect, duration_sec and stream thresholds in the request for live observation.
    set ::stage2_traffic_arp_hosts {}
    set ::stage2_traffic_arp_streams {}
    set ::stage2_traffic_arp_resolve 0
    set handles [stage2_traffic_ports $params $ports]
    set ::stage2_silent_ports {}
    if {[dict exists $params expect]} {
        dict for {location role} [dict get $params expect] {
            if {$role eq "silent"} {
                dict set ::stage2_silent_ports $location [dict get $handles $location]
            }
        }
    }
    set hostReceipts [stage2_traffic_hosts $params $handles]
    set receipts {}
    set ::stage2_tx_indices {}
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
        if {![dict exists $stream mac_dst]} {
            lappend options -mac_dst "00:00:01:00:00:01"
        }
        if {[dict exists $stream gateway]} {
            lappend options -mac_discovery_gw [dict get $stream gateway]
        }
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
        dict set ::stage2_tx_indices $tx $handle [llength $receipts]
        if {[dict exists $stream gateway]} {
            catch {stc::config $handle -EnableResolveDestMacAddress TRUE}
            lappend ::stage2_traffic_arp_streams $handle
        } else {
            catch {stc::config $handle -EnableResolveDestMacAddress FALSE}
        }
        set configured [stc::get $handle -ExpectedRx-targets]
        if {[lsort $configured] ne [lsort $receivers]} {
            error "HLT stream $handle did not retain the expected receiving ports"
        }
        lappend receipts $result
    }
    set hasArpTargets [expr {[llength $::stage2_traffic_arp_hosts] > 0 || [llength $::stage2_traffic_arp_streams] > 0}]
    if {[dict exists $params arp_resolve]} {
        set ::stage2_traffic_arp_resolve [expr {[string is true -strict [dict get $params arp_resolve]] && $hasArpTargets ? 1 : 0}]
    } else {
        set ::stage2_traffic_arp_resolve $hasArpTargets
    }
    if {[llength $hostReceipts]} {
        return [dict create hosts $hostReceipts streams $receipts]
    }
    return $receipts
}

proc stage2_protocol_session {session handles {streams {}}} {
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
            # Keep unicast OSPF replies on the MAC already used by raw IPv4 traffic.
            # HltAPI/SourceCode/ospfFunctions.tcl:145; HLTAPI_ScaleOSPF.tcl:317.
            set ip [dict get $session intf_ip_addr]
            set macs {}
            foreach stream $streams {
                if {[dict get $stream tx_port] eq $portLoc && [dict exists $stream ip_src_addr]
                        && [dict get $stream ip_src_addr] eq $ip} {
                    dict set macs [string tolower [dict get $stream mac_src]] 1
                }
            }
            if {[dict size $macs] > 1} {
                error "OSPF $portLoc $ip has conflicting stream source MACs: [join [dict keys $macs] {, }]"
            }
            if {[dict size $macs]} {
                lappend options -mac_address_start [lindex [dict keys $macs] 0]
            }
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
    set streams [expr {[dict exists $params streams] ? [dict get $params streams] : {}}]
    set receipts {}
    if {[dict exists $params sessions]} {
        set sessionReceipts {}
        foreach session [dict get $params sessions] {
            lappend sessionReceipts [stage2_protocol_session $session $handles $streams]
        }
        dict set receipts sessions $sessionReceipts
    } else {
        set one [stage2_protocol_session $params $handles $streams]
        dict set receipts [dict get $one protocol] [dict get $one result]
    }
    if {[llength $streams]} {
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

proc stage2_traffic_live_arp {ports {strict 1}} {
    set hosts [expr {[info exists ::stage2_traffic_arp_hosts] ? $::stage2_traffic_arp_hosts : {}}]
    set streams [expr {[info exists ::stage2_traffic_arp_streams] ? $::stage2_traffic_arp_streams : {}}]
    set targets [concat $hosts $streams]
    if {![llength $targets]} {
        return ""
    }
    set arpRes [sth::arp_control -arp_target device -handle $targets -port_handle $ports \
        -wait true -arpnd_report_retrieve 1 -arp_cache_retrieve 1]
    if {![keylget arpRes status]} {
        error "HLT arp_control failed: $arpRes"
    }
    set arpOk 1
    catch {set arpOk [keylget arpRes arpnd_status]}
    set locMap [stage2_port_loc_map $ports]
    set portReports {}
    set totalFailed 0
    set totalSuccess 0
    set totalAttempted 0
    foreach p $ports {
        set loc [dict get $locMap $p]
        set rep ""
        catch {set rep [keylget arpRes arpnd_report.$p]}
        if {$rep ne ""} {
            set st ""
            set att 0
            set suc 0
            set fail 0
            catch {set st [keylget rep arpnd_status]}
            catch {set att [keylget rep attempted_arpnd_count]}
            catch {set suc [keylget rep successful_arpnd_count]}
            catch {set fail [keylget rep failed_arpnd_count]}
            incr totalAttempted $att
            incr totalSuccess $suc
            incr totalFailed $fail
            lappend portReports [stage2_json_obj [list \
                port [stage2_json_str $loc] \
                status [stage2_json_str $st] \
                attempted [stage2_json_num $att 0] \
                successful [stage2_json_num $suc 0] \
                failed [stage2_json_num $fail 0] \
            ]]
        }
    }
    set cacheEntries {}
    foreach p $ports {
        set loc [dict get $locMap $p]
        set idx 0
        while {1} {
            set ip ""
            set gw ""
            set mac ""
            if {[catch {set ip [keylget arpRes $p.arpnd_cache$idx.ip]}]} {break}
            catch {set gw [keylget arpRes $p.arpnd_cache$idx.gateway_ip]}
            catch {set mac [keylget arpRes $p.arpnd_cache$idx.resolved_mac]}
            lappend cacheEntries [stage2_json_obj [list \
                port [stage2_json_str $loc] \
                ip [stage2_json_str $ip] \
                gateway_ip [stage2_json_str $gw] \
                resolved_mac [stage2_json_str $mac] \
            ]]
            incr idx
        }
    }
    set resolved [expr {$arpOk && $totalFailed == 0 && $totalSuccess == $totalAttempted && $totalAttempted > 0}]
    if {$strict && !$resolved} {
        error "ARP resolution failed (arpnd_status=$arpOk, attempted=$totalAttempted, successful=$totalSuccess, failed=$totalFailed)"
    }
    return [stage2_json_obj [list \
        arp_resolved [stage2_json_bool $resolved] \
        attempted [stage2_json_num $totalAttempted 0] \
        successful [stage2_json_num $totalSuccess 0] \
        failed [stage2_json_num $totalFailed 0] \
        ports [stage2_json_arr $portReports] \
        cache [stage2_json_arr $cacheEntries] \
    ]]
}

proc stage2_traffic_live_start {ports} {
    set arpInfo ""
    if {[info exists ::stage2_traffic_arp_resolve] && $::stage2_traffic_arp_resolve} {
        set arpInfo [stage2_traffic_live_arp $ports]
    }
    set project [stc::get system1 -children-Project]
    set ::stage2_traffic_datasets {}
    set txWarning ""
    foreach {cfg res} {
        Generator GeneratorPortResults
        Analyzer AnalyzerPortResults
        StreamBlock TxStreamResults
        StreamBlock RxStreamSummaryResults
        Analyzer RxStreamResults
    } {
        set opts [list -Parent $project -ConfigType $cfg -ResultType $res]
        # As in ProcessingRealtimeResults.tcl, subscribe explicitly to the
        # stream counters that are needed while the generator is running.
        if {$res eq "TxStreamResults"} {
            set fields {CounterTimestamp FrameRate BitRate L1BitRate FrameCount ExpectedRxFrameCount}
            if {![catch {stc::subscribe {*}$opts -ViewAttributeList $fields} ds]} {
                lappend ::stage2_traffic_datasets $ds
                continue
            }
            set txWarning $ds
        }
        catch {lappend ::stage2_traffic_datasets [stc::subscribe {*}$opts]}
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
    set fields [list started "true" kind [stage2_json_str "traffic"]]
    if {$txWarning ne ""} {lappend fields tx_subscription_error [stage2_json_str $txWarning]}
    if {$arpInfo ne ""} {
        lappend fields arp $arpInfo
    }
    return [stage2_json_obj $fields]
}

# Read the already subscribed results while the generator is running. The
# stop-time refresh can reset rates to zero. Each fixed HLT block has one stream.
proc stage2_tx_snapshot {sb} {
    set tx [stc::get $sb -children-TxStreamResults]
    if {[llength $tx] != 1} {return null}
    set data [dict create]
    dict for {key value} [stc::get [lindex $tx 0]] {
        dict set data [string tolower $key] $value
    }
    set values {}
    foreach field {CounterTimestamp FrameRate BitRate L1BitRate} {
        set value null
        set key [string tolower -$field]
        if {[dict exists $data $key]} {
            set value [stage2_json_num [dict get $data $key]]
        }
        lappend values $field $value
    }
    return [stage2_json_obj $values]
}

proc stage2_traffic_live_poll {ports} {
    # Process subscribed result notifications between requests on the stdio bridge.
    update
    set running 0
    set genItems {}
    set rates {}
    set locMap [stage2_port_loc_map $ports]
    foreach p $ports {
        set gen [stc::get $p -children-Generator]
        if {$gen ne ""} {
            set gs ""
            catch {set gs [stc::get $gen -State]}
            if {$gs eq "RUNNING"} {set running 1}
            lappend genItems [dict get $locMap $p] [stage2_json_str $gs]
            if {$gs eq "RUNNING" && [info exists ::stage2_tx_indices] &&
                [dict exists $::stage2_tx_indices $p]} {
                foreach sb [dict keys [dict get $::stage2_tx_indices $p]] {
                    if {![catch {stage2_tx_snapshot $sb} sample]} {
                        lappend rates $sb $sample
                    }
                }
            }
        }
    }
    # Sample existing analyzer counters without resetting the full-run verdict.
    set silent {}
    if {[info exists ::stage2_silent_ports]} {
        dict for {location p} $::stage2_silent_ports {
            set count ""
            catch {
                set a [stc::get $p -children-Analyzer]
                set result [lindex [stc::get $a -children-AnalyzerPortResults] 0]
                set count [stc::get $result -SigFrameCount]
            }
            lappend silent $location [stage2_json_num $count]
        }
    }
    return [stage2_json_obj [list \
        running [stage2_json_bool $running] \
        tx_rates [stage2_json_obj $rates] \
        silent_rx_sig_frames [stage2_json_obj $silent] \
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
        # Missing counters must remain null. A silent-port verdict requires a measured zero.
        set txTotal ""
        set rxSig ""
        set rxTotal ""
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
            tx_total_frames [stage2_json_num $txTotal] \
            rx_sig_frames [stage2_json_num $rxSig] \
            rx_total_frames [stage2_json_num $rxTotal] \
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
                    # STC 5.18 RxStreamSummaryResults and HLT *_delay both use microseconds.
                    catch {set minLat [stc::get $rs0 -MinLatency]}
                    catch {set avgLat [stc::get $rs0 -AvgLatency]}
                    catch {set maxLat [stc::get $rs0 -MaxLatency]}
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
                                set prev [expr {[dict exists $rxByPortDict $rLoc] ? [dict get $rxByPortDict $rLoc] : 0.0}]
                                if {$prev ne "" && [stage2_is_json_num $rCnt] && $rCnt >= 0} {
                                    dict set rxByPortDict $rLoc [expr {$prev + double($rCnt)}]
                                } else {
                                    dict set rxByPortDict $rLoc ""
                                }
                            }
                        }
                    }
                }
            }
            if {![stage2_is_json_num $rxFrames] || $rxFrames <= 0} {
                # A default zero without received frames is not a latency measurement.
                set minLat ""
                set avgLat ""
                set maxLat ""
            }
            set rxByPortPairs {}
            dict for {rLoc rTotal} $rxByPortDict {
                lappend rxByPortPairs $rLoc [stage2_json_num $rTotal]
            }
            set expectedTotal ""
            if {[stage2_is_json_num $expectedRxFrames] && double($expectedRxFrames) > 0} {
                set expectedTotal [expr {double($expectedRxFrames)}]
            } elseif {[stage2_is_json_num $txFrames] && $txFrames >= 0} {
                set expectedTotal [expr {double($txFrames) * [llength $rxLocs]}]
            }
            set lost ""
            set lossPct ""
            if {[stage2_is_json_num $txFrames] && $txFrames > 0 &&
                $expectedTotal ne "" && $expectedTotal > 0 &&
                [stage2_is_json_num $rxFrames] && $rxFrames >= 0} {
                set rxNum [expr {double($rxFrames)}]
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
            set binding {}
            if {[info exists ::stage2_tx_indices] && [dict exists $::stage2_tx_indices $p $sb]} {
                lappend binding request_index [dict get $::stage2_tx_indices $p $sb]
            }
            lappend rows [stage2_json_obj [list \
                row_type [stage2_json_str "stream"] \
                {*}$binding \
                stream_id [stage2_json_str $sb] \
                name [stage2_json_str $sbName] \
                tx_port [stage2_json_str $txLoc] \
                rx_ports [stage2_json_arr $rxLocs] \
                tx_frames [stage2_json_num $txFrames] \
                expected_rx_frames [stage2_json_num $expectedTotal] \
                rx_frames [stage2_json_num $rxFrames] \
                rx_by_port [stage2_json_obj $rxByPortPairs] \
                frame_lost [stage2_json_num $lost] \
                frame_loss_pct [stage2_json_num $lossPct] \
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

# HLTAPI 5.18 traffic.tcl clear_stats preserves stream blocks and port ownership.
proc stage2_prepare_repeat {ports} {
    foreach p $ports {
        set gen [stc::get $p -children-Generator]
        if {$gen eq "" || [stc::get $gen -State] ne "STOPPED"} {
            error "Cannot repeat before generator stop is confirmed on $p"
        }
    }
    stage2_checked [sth::traffic_control -action clear_stats -port_handle $ports]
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
                set upCnt ""
                set txOpen ""
                set rxOpen ""
                set txKa ""
                set rxKa ""
                set txUpd ""
                set rxUpd ""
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
                    session_up_count [stage2_json_num $upCnt] \
                    tx_open [stage2_json_num $txOpen] \
                    rx_open [stage2_json_num $rxOpen] \
                    tx_keepalive [stage2_json_num $txKa] \
                    rx_keepalive [stage2_json_num $rxKa] \
                    tx_update [stage2_json_num $txUpd] \
                    rx_update [stage2_json_num $rxUpd] \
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
                set upCnt ""
                set txHello ""
                set rxHello ""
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
                    session_up_count [stage2_json_num $upCnt] \
                    tx_hello [stage2_json_num $txHello] \
                    rx_hello [stage2_json_num $rxHello] \
                ]]
            }
            dhcp {
                set blockState ""
                catch {set blockState [stc::get $h -BlockState]}
                set attempted ""
                set bound ""
                set totalBound ""
                set failed ""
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
                    total_attempted [stage2_json_num $attempted] \
                    currently_bound [stage2_json_num $bound] \
                    total_bound [stage2_json_num $totalBound] \
                    total_failed [stage2_json_num $failed] \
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
