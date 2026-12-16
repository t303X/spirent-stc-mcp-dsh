# HltAPI/SourceCode/rtgconvergence{,Functions,Table}.tcl. Configure the vendor
# wizard only. No control, protocol start, sequencer start or traffic start.
proc stage2_convergence {params ports} {
    set sessions [dict get $params sessions]
    set i 0
    foreach s $sessions port $ports {
        set opts [list -mode create -port_handle $port -ipv4_addr [dict get $s intf_ip_addr] \
            -dut_ipv4_addr [dict get $s gateway_ip_addr] -router_id [dict get $s router_id] \
            -ipv4_prefix_length [dict get $s intf_prefix_length]]
        if {$i == 0} {
            stage2_checked [sth::emulation_rtgconvergence_ingress_port_config {*}$opts]
        } else {
            set role [expr {$i == 1 ? "primary_egress" : "secondary_egress"}]
            stage2_checked [sth::emulation_rtgconvergence_egress_port_config \
                {*}$opts -port_type $role]
        }
        incr i
    }
    set first [lindex $sessions 0]
    set network [dict get $first network_type]
    if {$network eq "ptop"} {set network p2p}
    set prefix [dict get $params prefix_length]
    set step [expr {1 << (32 - $prefix)}]
    set increment [format %d.%d.%d.%d [expr {$step >> 24}] [expr {($step >> 16) & 255}] \
        [expr {($step >> 8) & 255}] [expr {$step & 255}]]
    return [stage2_checked [sth::emulation_rtgconvergence_config -mode create \
        -protocol ospfv2 -ip_version ipv4 -test_type route_withdrawal \
        -ospfv2_network_type $network -ospfv2_area_id [dict get $first area_id] \
        -ospfv2_simulated_topology_type tree -num_simulated_routers 1 \
        -ospfv2_summary_lsa_percent 100 -ospfv2_external_lsa_percent 0 -ospfv2_stub_lsa_percent 0 \
        -route_count_per_router [dict get $params route_count] \
        -route_start_ipv4_addr [dict get $params prefix_start] -route_ipv4_addr_step $increment \
        -prefix_distribution_type fixed -route_start_ipv4_prefix_length $prefix \
        -route_end_ipv4_prefix_length $prefix -load_percentage [dict get $params load_pct] \
        -frame_size [dict get $params frame_size] \
        -max_convergence_time [dict get $params max_convergence_sec]]]
}
