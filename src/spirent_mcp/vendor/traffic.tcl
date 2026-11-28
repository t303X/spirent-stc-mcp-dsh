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

proc stage2_protocol {params ports} {
    set handles [stage2_traffic_ports $params $ports]
    set port [dict get $handles [dict get $params port]]
    set protocol [dict get $params protocol]
    switch -- $protocol {
        bgp {
            set options [stage2_traffic_options $params {
                local_as remote_as local_ip_addr remote_ip_addr next_hop_ip netmask local_router_id
            }]
            set result [stage2_checked [sth::emulation_bgp_config -mode enable -port_handle $port \
                -count 1 -ip_version 4 -active_connect_enable 1 -ipv4_unicast_nlri 1 {*}$options]]
        }
        ospf {
            set options [stage2_traffic_options $params {
                intf_ip_addr gateway_ip_addr intf_prefix_length router_id area_id network_type
            }]
            set result [stage2_checked [sth::emulation_ospf_config -mode create -port_handle $port \
                -count 1 -session_type ospfv2 {*}$options]]
        }
        dhcp {
            set options [stage2_traffic_options $params {request_rate release_rate}]
            set portResult [stage2_checked [sth::emulation_dhcp_config -mode create \
                -port_handle $port {*}$options]]
            set mac [string map {: .} [dict get $params mac_addr]]
            set groupResult [stage2_checked [sth::emulation_dhcp_group_config -mode create \
                -handle [keylget portResult handles] -encap ethernet_ii -protocol dhcpoe \
                -num_sessions [dict get $params num_sessions] -mac_addr $mac \
                -mac_addr_step 00.00.00.00.00.01]]
            set result [dict create port $portResult group $groupResult]
        }
        default {error "Unsupported HLT protocol $protocol"}
    }
    set receipts [dict create $protocol $result]
    if {[dict exists $params streams] && [llength [dict get $params streams]]} {
        dict set receipts traffic [stage2_traffic $params $ports]
    }
    return $receipts
}
