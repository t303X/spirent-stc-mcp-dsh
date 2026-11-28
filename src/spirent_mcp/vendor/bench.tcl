# Invoke the installed 5.18 benchmark wizards with validated structured inputs.
proc stage2_benchmark_result {label result} {
    if {![keylget result status]} {
        error "$label failed: $result"
    }
    return $result
}

proc stage2_rfc2544_stream {stream source destination frameSize rate} {
    set options [list -mode create -port_handle $source -dest_port_list $destination \
        -mac_src [dict get $stream src_mac] -mac_dst [dict get $stream dst_mac] \
        -l3_protocol ipv4 -ip_src_addr [dict get $stream src_ip] \
        -ip_dst_addr [dict get $stream dst_ip] -length_mode fixed \
        -frame_size $frameSize -rate_percent $rate]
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
    set options [list -mode create -test_type $vendorKind -traffic_pattern pair \
        -bidirectional $bidirectional -enable_learning 0 -latency_type FIFO \
        -frame_size_mode custom -frame_size $frameSizes -iteration_count [dict get $params trials] \
        -test_duration_mode seconds -test_duration [dict get $params duration_sec]]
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
        set stream [stage2_rfc2544_stream [dict get $params stream] $source $destination \
            [lindex $frameSizes 0] $rate]
        lappend options -endpoint_creation 0 -streamblock_handle $stream
    } else {
        lappend options -endpoint_creation 1 -src_port $source -dst_port $destination
    }
    return [stage2_benchmark_result "HLTAPI RFC 2544 $kind" [sth::test_rfc2544_config {*}$options]]
}

proc stage2_rfc2889 {params ports} {
    lassign $ports source destination monitor
    set kind [dict get $params test_type]
    lassign [dict get {
        forwarding {forwarding_test fwd}
        max_forwarding {max_forward_test max_fwd}
        addr_caching {addr_caching_capacity caching}
        addr_learning {addr_learn_rate learning}
    } $kind] vendorKind prefix
    set bidirectional [expr {[dict get $params direction] eq "bidirectional"}]
    set options [list -mode create -test $vendorKind -src_hdl $source -dst_hdl $destination \
        -enable_bidirectional_traffic $bidirectional -traffic_pattern pair \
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
    return [stage2_benchmark_result "HLTAPI RFC 2889 $kind" [sth::test_rfc2889_config {*}$options]]
}
