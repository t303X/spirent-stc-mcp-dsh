# Invoke the installed 5.18 benchmark wizards with validated structured inputs.
proc stage2_benchmark_result {label result} {
    if {![keylget result status]} {
        error "$label failed: $result"
    }
    return $result
}

proc stage2_rfc2544_stream {stream source destination frameSize rate src dst} {
    set options [list -mode create -port_handle $source -dest_port_list $destination \
        -mac_src [dict get $stream ${src}_mac] -mac_dst [dict get $stream ${dst}_mac] \
        -length_mode fixed -frame_size $frameSize -rate_percent $rate]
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
