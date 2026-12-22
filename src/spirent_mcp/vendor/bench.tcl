# Invoke the installed 5.18 benchmark wizards with validated structured inputs.
proc stage2_benchmark_result {label result} {
    if {![keylget result status]} {
        error "$label failed: $result"
    }
    return $result
}

proc stage2_rfc2544_stream {stream source destination frameSize rate src dst} {
    set options [list -mode create -port_handle $source -dest_port_list $destination \
        -mac_src [dict get $stream ${src}_mac] \
        -length_mode fixed -frame_size $frameSize -rate_percent $rate]
    # HLTAPI trafficConfig.tcl / hlapiGen_python_RFC2544_FrameLoss.py.
    # On routed paths the Ethernet destination is local to the transmitting port.
    if {[dict exists $stream ${src}_gateway]} {
        set gw [dict get $stream ${src}_gateway]
        lappend options -mac_dst [dict get $gw mac] -mac_discovery_gw [dict get $gw ip]
    } else {
        lappend options -mac_dst [dict get $stream ${dst}_mac]
    }
    if {[dict exists $stream src_ip]} {
        lappend options -l3_protocol ipv4 -ip_src_addr [dict get $stream ${src}_ip] \
            -ip_dst_addr [dict get $stream ${dst}_ip]
    } elseif {[dict exists $stream ether_type]} {
        lappend options -ether_type [dict get $stream ether_type]
    }
    if {[dict exists $stream vlan_id]} {
        lappend options -l2_encap ethernet_ii_vlan -vlan_id [dict get $stream vlan_id] \
            -vlan_user_priority [dict get $stream vlan_pcp]
    } else {
        lappend options -l2_encap ethernet_ii
    }
    set result [stage2_benchmark_result "HLTAPI traffic_config" [sth::traffic_config {*}$options]]
    return [keylget result stream_id]
}

proc stage2_rfc2544 {params ports} {
    lassign $ports source destination
    set kind [dict get $params test_type]
    set vendorKind [dict get {throughput throughput latency latency frame_loss fl back_to_back b2b} $kind]
    set bidirectional [expr {[dict get $params direction] eq "bidirectional"}]
    set frameSizes [dict get $params frame_sizes]
    set learning [expr {[dict exists $params learning] ? [dict get $params learning] : "none"}]
    set options [list -mode create -test_type $vendorKind -traffic_pattern pair \
        -bidirectional $bidirectional -enable_learning [expr {$learning ne "none"}] -latency_type FIFO \
        -frame_size_mode custom -frame_size $frameSizes -iteration_count [dict get $params trials] \
        -test_duration_mode seconds -test_duration [dict get $params duration_sec]]
    if {$learning ne "none"} {
        lappend options -learning_mode $learning
    }
    switch -- $kind {
        throughput {
            set search [dict get $params search]
            set rate [dict get $search start_pct]
            lappend options -search_mode [dict get $search mode] -initial_rate $rate \
                -rate_lower_limit [dict get $search min_pct] -rate_upper_limit [dict get $search max_pct] \
                -resolution [dict get $search resolution_pct] -rate_step [dict get $search step_pct] \
                -ignore_limit 0
        }
        latency - frame_loss {
            set loads [dict get $params loads_pct]
            set rate [lindex $loads 0]
            lappend options -load_type custom -load_list $loads
        }
        back_to_back {
            set rate [dict get $params rate_pct]
            lappend options -load_type custom -load_list [list $rate]
        }
    }
    if {[dict exists $params stream]} {
        set stream [dict get $params stream]
        if {$learning eq "l3"} {
            if {![dict exists $params hosts]} {error "Custom L3 learning requires IPv4 hosts"}
            set ::stage2_traffic_arp_hosts {}
            set ::stage2_traffic_arp_streams {}
            stage2_traffic_hosts $params [stage2_traffic_ports $params $ports]
        }
        set frameSize [lindex $frameSizes 0]
        set handles [list [stage2_rfc2544_stream $stream $source $destination $frameSize $rate src dst]]
        if {$bidirectional} {
            lappend handles [stage2_rfc2544_stream $stream $destination $source $frameSize $rate dst src]
        }
        lappend options -endpoint_creation 0 -streamblock_handle $handles
    } else {
        lappend options -endpoint_creation 1 -src_port $source -dst_port $destination
    }
    return [stage2_benchmark_result "HLTAPI RFC 2544 $kind" [sth::test_rfc2544_config {*}$options]]
}

proc stage2_rfc2889_iteration_writers {container} {
    set writers {}
    foreach command [stc::get $container -CommandList] {
        if {[string match benchmarkrfc2889resultswriteiterationcommand* $command]} {
            lappend writers $command
        } elseif {[string match sequencerloopcommand* $command]} {
            lappend writers {*}[stage2_rfc2889_iteration_writers $command]
        }
    }
    return $writers
}

proc stage2_rfc2889 {params ports} {
    set kind [dict get $params test_type]
    lassign [dict get {
        forwarding {forwarding_test fwd}
        max_forwarding {max_forward_test max_fwd}
        addr_caching {addr_caching_capacity caching}
        addr_learning {addr_learn_rate learning}
    } $kind] vendorKind prefix
    set topology [expr {[dict exists $params topology] ? [dict get $params topology] : "pair"}]
    set monitor ""
    if {[dict exists $params monitor_port]} {
        set index [lsearch -exact [dict get $params ports] [dict get $params monitor_port]]
        set monitor [lindex $ports $index]
        set ports [lreplace $ports $index $index]
    } elseif {$topology eq "pair" && [llength $ports] == 3} {
        # Existing manifests reserved the final port for monitoring.
        set monitor [lindex $ports 2]
        set ports [lrange $ports 0 1]
    }
    set source [lindex $ports 0]
    set destination [lrange $ports 1 end]
    if {$topology eq "mesh"} {
        set source $ports
        set destination $ports
    }
    set bidirectional [expr {[dict get $params direction] eq "bidirectional"}]
    set options [list -mode create -test $vendorKind -src_hdl $source -dst_hdl $destination \
        -enable_bidirectional_traffic $bidirectional -traffic_pattern $topology \
        -${prefix}_frame_size_iteration_mode custom -${prefix}_custom_frame_size_list [dict get $params frame_sizes] \
        -${prefix}_num_of_trials [dict get $params trials]]
    if {$monitor ne ""} {
        lappend options -monitor_port $monitor
    }
    if {[dict exists $params duration_sec]} {
        lappend options -${prefix}_duration_mode seconds -${prefix}_duration_seconds [dict get $params duration_sec]
    }
    switch -- $kind {
        forwarding {
            set search [dict get $params search]
            lappend options -fwd_display_load_unit percent_line_rate \
                -fwd_search_mode [dict get $search mode] -fwd_rate_initial [dict get $search start_pct] \
                -fwd_rate_lower_limit [dict get $search min_pct] -fwd_rate_upper_limit [dict get $search max_pct] \
                -fwd_resolution [dict get $search resolution_pct] -fwd_rate_step [dict get $search step_pct] \
                -fwd_ignore_min_max_limits false
        }
        max_forwarding {
            lappend options -max_fwd_load_units percent_line_rate -max_fwd_load_type custom \
                -max_fwd_custom_load_list [dict get $params loads_pct]
        }
        addr_caching {
            set counts [dict get $params address_count]
            lappend options -min_num_addrs [dict get $counts min_count] -initial_num_addrs [dict get $counts initial_count] \
                -max_num_addrs [dict get $counts max_count] -learning_rate [dict get $counts learning_rate_fps]
        }
        addr_learning {
            set rates [dict get $params learning_rate]
            lappend options -mac_addr_count [dict get $rates mac_count] -min_learning_rate [dict get $rates min_fps] \
                -initial_learning_rate [dict get $rates initial_fps] -max_learning_rate [dict get $rates max_fps]
        }
    }
    set result [stage2_benchmark_result "HLTAPI RFC 2889 $kind" [sth::test_rfc2889_config {*}$options]]
    if {$monitor ne ""} {
        # HLTAPI 5.18 -monitor_port adds a writer outside the executable CommandList.
        # Bind the existing iteration writer built by ExpandBenchmarkConfig.
        set clone [keylget result test_config]
        set command [stc::get $clone -parent]
        set sequence [stc::get $command -parent]
        set writers [stage2_rfc2889_iteration_writers $sequence]
        if {[llength $writers] != 1} {
            error "Expected one executable RFC 2889 iteration writer, found $writers"
        }
        stc::config [lindex $writers 0] -MonitorPortList $monitor
        set commandList [stc::get $sequence -CommandList]
        foreach loop [stc::get $sequence -children-SequencerLoopCommand] {
            if {$loop ni $commandList && [stc::get $loop -CommandList] eq ""} {
                stc::delete $loop
            }
        }
        stc::apply
    }
    return $result
}

proc stage2_bench_live_collect {method params} {
    set kind [dict get $params test_type]
    set dbFile [stage2_find_summary_db "*Summary*.db"]
    if {$dbFile eq ""} {set dbFile [stage2_find_summary_db "*.db"]}
    if {$dbFile eq ""} {error "No TestCenter benchmark result database found after execution"}
    switch -- "$method:$kind" {
        rfc2544:throughput {
            set query "SELECT TrialNum, FrameSize, IntendedLoad, OfferedLoad, OfferedPCTLoad, ThroughputRate, ForwardingRate, MbpsLineRate, PercentLoss, MinLatency, AvgLatency, MaxLatency FROM Rfc2544ThroughputPerFrameSizeResult"
            set cols {
                TrialNum trial num FrameSize frame_size num
                IntendedLoad intended_load num OfferedLoad offered_load num
                ThroughputRate throughput_pct num ForwardingRate throughput_fps num
                MbpsLineRate throughput_mbps num PercentLoss frame_loss_pct num
                MinLatency min_latency_us num AvgLatency avg_latency_us num MaxLatency max_latency_us num
            }
        }
        rfc2544:latency {
            set query "SELECT TrialNum, FrameSize, IntendedLoad, MinLatency, AvgLatency, MaxLatency, TxSigFrameCount, RxSigFrameCount FROM Rfc2544LatencyPerLoadResult"
            set cols {
                TrialNum trial num FrameSize frame_size num IntendedLoad load_pct num
                MinLatency min_latency_us num AvgLatency avg_latency_us num MaxLatency max_latency_us num
                TxSigFrameCount tx_frames num RxSigFrameCount rx_frames num
            }
        }
        rfc2544:frame_loss {
            set query "SELECT TrialNum, FrameSize, IntendedLoad, TxSigFrameCount, RxSigFrameCount, FrameLoss, PercentLoss FROM Rfc2544FrameLossPerLoadResult"
            set cols {
                TrialNum trial num FrameSize frame_size num IntendedLoad load_pct num
                TxSigFrameCount tx_frames num RxSigFrameCount rx_frames num
                FrameLoss frame_lost num PercentLoss frame_loss_pct num
            }
        }
        rfc2544:back_to_back {
            set query "SELECT TrialNum, FrameSize, IntendedLoad, OfferedLoad, BurstSize, DurationInSec, TxSigFrameCount, RxSigFrameCount, FrameLoss, MinLatency, AvgLatency, MaxLatency FROM Rfc2544Back2BackPerFrameSizeResult"
            set cols {
                TrialNum trial num FrameSize frame_size num
                IntendedLoad intended_load num OfferedLoad offered_load num
                BurstSize burst_frames num DurationInSec burst_duration_sec num
                TxSigFrameCount tx_frames num RxSigFrameCount rx_frames num FrameLoss frame_lost num
                MinLatency min_latency_us num AvgLatency avg_latency_us num MaxLatency max_latency_us num
            }
        }
        rfc2889:forwarding {
            set query "SELECT IterationNum, FrameSize, OfferedPCTLoad, ForwardingRate, Throughput, TxFrameCount, RxFrameCount, FrameLoss, PercentLoss, FloodedFrameCount, MinLatency, AvgLatency, MaxLatency, Result FROM Rfc2889ForwardingPerFrameSizeResult"
            set cols {
                IterationNum iteration num FrameSize frame_size num OfferedPCTLoad offered_pct num
                ForwardingRate forwarding_fps num Throughput throughput_pct num
                TxFrameCount tx_frames num RxFrameCount rx_frames num
                FrameLoss frame_lost num PercentLoss frame_loss_pct num
                FloodedFrameCount flooded_frames num
                MinLatency min_latency_us num AvgLatency avg_latency_us num MaxLatency max_latency_us num
                Result vendor_result str
            }
        }
        rfc2889:max_forwarding {
            set query "SELECT IterationNum, FrameSize, OfferedPCTLoad, ForwardingRate, Throughput, TxFrameCount, RxFrameCount, FrameLoss, PercentLoss, FloodedFrameCount, MinLatency, AvgLatency, MaxLatency, Result FROM Rfc2889MaxForwardingRatePerLoadResult"
            set cols {
                IterationNum iteration num FrameSize frame_size num OfferedPCTLoad load_pct num
                ForwardingRate forwarding_fps num Throughput throughput_pct num
                TxFrameCount tx_frames num RxFrameCount rx_frames num
                FrameLoss frame_lost num PercentLoss frame_loss_pct num
                FloodedFrameCount flooded_frames num
                MinLatency min_latency_us num AvgLatency avg_latency_us num MaxLatency max_latency_us num
                Result vendor_result str
            }
        }
        rfc2889:addr_caching {
            set query "SELECT IterationNum, FrameSize, CachingCapacityPerIteration, TxFrameCount, RxFrameCount, FrameLoss, PercentLoss, FloodedFrameCount, Passed FROM Rfc2889AddrCachingPerFrameSizeResult"
            set cols {
                IterationNum iteration num FrameSize frame_size num
                CachingCapacityPerIteration address_count num
                TxFrameCount tx_frames num RxFrameCount rx_frames num
                FrameLoss frame_lost num PercentLoss frame_loss_pct num
                FloodedFrameCount flooded_frames num Passed vendor_passed bool
            }
        }
        rfc2889:addr_learning {
            set query "SELECT IterationNum, FrameSize, LearningRate, TxFrameCount, RxFrameCount, FrameLoss, PercentLoss, FloodedFrameCount, Passed FROM Rfc2889AddrLearningPerFrameSizeResult"
            set cols {
                IterationNum iteration num FrameSize frame_size num
                LearningRate learning_fps num
                TxFrameCount tx_frames num RxFrameCount rx_frames num
                FrameLoss frame_lost num PercentLoss frame_loss_pct num
                FloodedFrameCount flooded_frames num Passed vendor_passed bool
            }
        }
        default {error "Unsupported benchmark collection target $method:$kind"}
    }
    set rows {}
    if {$method eq "rfc2889" && $kind eq "max_forwarding"} {
        if {[catch {set rows [stage2_sqlite_query $dbFile $query $cols]}]} {
            set rows {}
        }
        if {![llength $rows]} {
            set fallback "SELECT IterationNum, FrameSize, OfferedPCTLoad, ForwardingRate, Throughput, TxFrameCount, RxFrameCount, FrameLoss, PercentLoss, FloodedFrameCount, MinLatency, AvgLatency, MaxLatency, Result FROM Rfc2889MaxForwardingRatePerFrameSizeResult"
            set rows [stage2_sqlite_query $dbFile $fallback $cols]
        }
    } else {
        set rows [stage2_sqlite_query $dbFile $query $cols]
    }
    return [stage2_json_arr $rows]
}
