proc configure_protocol {kind ports} {
    set port [lindex $ports 0]
    switch -- $kind {
        vlan_broadcast {
            return [sth::traffic_config -mode create -port_handle $port \
                -l2_encap ethernet_ii_vlan -vlan_id 120 -ether_type 88B5 \
                -mac_src 02:00:00:00:00:01 -mac_dst FF:FF:FF:FF:FF:FF \
                -length_mode fixed -frame_size 128 -rate_pps 10]
        }
        bgp {
            return [sth::emulation_bgp_config -mode enable -port_handle $port \
                -count 1 -ip_version 4 -local_as 64512 -remote_as 64513 \
                -local_ip_addr 192.0.2.2 -remote_ip_addr 192.0.2.1 \
                -next_hop_ip 192.0.2.1 -netmask 24 -local_router_id 192.0.2.2]
        }
        ospf {
            return [sth::emulation_ospf_config -mode create -port_handle $port \
                -count 1 -session_type ospfv2 -intf_ip_addr 192.0.2.2 \
                -gateway_ip_addr 192.0.2.1 -intf_prefix_length 24 \
                -router_id 192.0.2.2 -area_id 0.0.0.0 -network_type broadcast]
        }
        dhcp {
            set result [sth::emulation_dhcp_config -mode create -port_handle $port]
            if {![keylget result status]} {
                return $result
            }
            return [sth::emulation_dhcp_group_config -mode create \
                -handle [keylget result handles] -encap ethernet_ii \
                -protocol dhcpoe -num_sessions 1 -mac_addr 02.00.00.00.00.01]
        }
        default {
            error "Unknown protocol configuration: $kind"
        }
    }
}
