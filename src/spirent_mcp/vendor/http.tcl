# Classic HTTP HLTAPI in TestCenter 5.18 (http.tcl, httpTable.tcl, httpFunctions.tcl).
# No HTTP control, result polling or benchmark search in an offline configuration.
proc stage2_http_device {port endpoint name} {
    set res [stage2_checked [sth::emulation_device_config -mode create -port_handle $port \
        -ip_version ipv4 -name $name -intf_ip_addr [dict get $endpoint ip_addr] \
        -intf_prefix_len [dict get $endpoint prefix_length] -gateway_ip_addr [dict get $endpoint gateway] \
        -mac_addr [dict get $endpoint mac_addr]]]
    set handles [keylget res handle_list]
    if {[llength $handles] != 1} {error "Expected one HTTP device: $res"}
    return [lindex $handles 0]
}

proc stage2_http {params ports} {
    if {$::stage2_mode ne "offline"} {error "HTTP profiles are offline only"}
    lassign $ports clientPort serverPort
    set units [dict create cps connections_per_time_unit concurrent connections tps transactions_per_time_unit]
    set receipts {}
    set index 0
    foreach profile [dict get $params profiles] {
        incr index
        set metric [dict get $profile metric]
        set base "http_${index}_$metric"
        set client [stage2_http_device $clientPort [dict get $profile client] "${base}_client"]
        set server [stage2_http_device $serverPort [dict get $profile server] "${base}_server"]
        set res [stage2_checked [sth::emulation_http_profile_config -mode create -profile_type load \
            -profile_name "${base}_load" -load_type [dict get $units $metric] \
            -max_open_connections [dict get $profile max_open_connections]]]
        set load [keylget res load_profile_handle]
        set number 0
        foreach phase [dict get $profile phases] {
            stage2_checked [sth::emulation_http_phase_config -mode create -profile_handle $load \
                -phase_num $number -load_pattern flat -duration_units seconds \
                -height [dict get $phase target] -ramp_time [dict get $phase ramp_sec] \
                -steady_time [dict get $phase steady_sec]]
            incr number
        }
        set res [stage2_checked [sth::emulation_http_profile_config -mode create -profile_type server \
            -profile_name "${base}_server" -server_port_num [dict get $profile server_port] \
            -body_size_type fixed -fixed_body_size [dict get $profile response_bytes]]]
        set serverProfile [keylget res server_profile_handle]
        set res [stage2_checked [sth::emulation_http_profile_config -mode create -profile_type client \
            -profile_name "${base}_client" -enable_pipeline false \
            -enable_keep_alive [expr {$metric eq "cps" ? "false" : "true"}]]]
        set clientProfile [keylget res client_profile_handle]
        lappend receipts [stage2_checked [sth::emulation_http_config -mode create -http_type server \
            -device_handle $server -server_profiles $serverProfile]]
        lappend receipts [stage2_checked [sth::emulation_http_config -mode create -http_type client \
            -device_handle $client -client_profiles $clientProfile -load_profiles $load \
            -connected_server $server -endpoint_connection_pattern pair]]
    }
    return $receipts
}
