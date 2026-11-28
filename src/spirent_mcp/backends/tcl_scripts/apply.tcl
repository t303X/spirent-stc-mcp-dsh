# Build the traffic configuration and apply it to the test module.
# Variables injected by native_tcl.py:
#   chassis (str), locations (list), flows (list of
#   {name txidx frame_size rate_key rate_value src_mac dst_mac vlan_id
#    src_ip dst_ip ip_ttl}).
if {[info exists ::mcp_project] && $::mcp_project ne ""} {
    catch {stc::delete $::mcp_project}
}
set ::mcp_project [stc::create project]
array unset ::mcp_ports_by_loc
set ::mcp_ports {}
foreach loc $::mcp_locations {
    set handle [stc::create port -under $::mcp_project \
        -location "//$::mcp_chassis/$loc" -useDefaultHost False]
    set ::mcp_ports_by_loc($loc) $handle
    lappend ::mcp_ports $handle
}
stc::perform attachPorts -portList $::mcp_ports -autoConnect TRUE
# Remember which analyzer/generator handle belongs to which port location so
# the per-port result handles can be mapped back in stats.tcl.
array unset ::mcp_an_loc
array unset ::mcp_gen_loc
foreach loc $::mcp_locations {
    set h $::mcp_ports_by_loc($loc)
    if {![catch {set an_list [stc::get $h -children-Analyzer]} __err]} {
        foreach an $an_list { set ::mcp_an_loc($an) $loc }
    }
    if {![catch {set gen_list [stc::get $h -children-Generator]} __err]} {
        foreach gen $gen_list { set ::mcp_gen_loc($gen) $loc }
    }
}
set ::mcp_sb {}
set ::mcp_gens {}
set ::mcp_flowinfo {}
foreach flow $::mcp_flows {
    lassign $flow name txidx frame_size rate_key rate_value src_mac dst_mac \
        vlan_id src_ip dst_ip ip_ttl
    set txh [lindex $::mcp_ports $txidx]
    set sb [stc::create streamBlock -under $txh -name $name -insertSig true \
        -frameConfig "" -frameLengthMode FIXED -FixedFrameLength $frame_size]
    if {$rate_key eq "rate_pct"} {
        stc::config $sb -Load $rate_value -LoadUnit PERCENT_LINE_RATE
    } elseif {$rate_key eq "rate_fps"} {
        stc::config $sb -Load $rate_value -LoadUnit FRAMES_PER_SECOND
    } else {
        stc::config $sb -Load $rate_value -LoadUnit L2_RATE
    }
    set eth [stc::create ethernet:EthernetII -under $sb -name "${name}_eth" \
        -srcMac $src_mac -dstMac $dst_mac]
    if {$vlan_id ne ""} {
        set vlans [stc::create vlans -under $eth]
        stc::create Vlan -under $vlans -id $vlan_id
    }
    if {$src_ip ne ""} {
        # Official samples create IPv4 under the StreamBlock (the header is
        # appended after the existing Ethernet/VLAN headers).
        stc::create ipv4:IPv4 -under $sb -name "${name}_ipv4" \
            -sourceAddr $src_ip -destAddr $dst_ip -ttl $ip_ttl
    }
    lappend ::mcp_sb $sb
    foreach gen [stc::get $txh -children-Generator] {
        if {[lsearch -exact $::mcp_gens $gen] < 0} {
            lappend ::mcp_gens $gen
        }
    }
    lappend ::mcp_flowinfo [list $name $sb]
}
stc::apply
set ::mcp_tx_attrs {FrameCount}
set ::mcp_rx_attrs {FrameCount TotalLatency AvgLatency MinLatency MaxLatency
    AvgJitter MaxJitter MinJitter}
set ::mcp_gen_attrs {GeneratorFrameCount}
set ::mcp_an_attrs {TotalFrameCount}
if {$::mcp_directional} {
    lappend ::mcp_tx_attrs StreamIndex StreamId
    lappend ::mcp_rx_attrs StreamIndex Comp32 RxPort SigFrameCount DuplicateFrameCount
    lappend ::mcp_gen_attrs TxDuration
    lappend ::mcp_an_attrs SigFrameCount
}
set ::mcp_txds [stc::subscribe -Parent $::mcp_project -configType StreamBlock \
    -resultType TxStreamResults -viewAttributeList $::mcp_tx_attrs]
set ::mcp_rxds [stc::subscribe -Parent $::mcp_project -configType StreamBlock \
    -resultType RxStreamSummaryResults \
    -viewAttributeList $::mcp_rx_attrs]
# Per-port counters: analyzer side (RX) and generator side (TX).
set ::mcp_anads [stc::subscribe -Parent $::mcp_project -configType Analyzer \
    -resultType AnalyzerPortResults -viewAttributeList $::mcp_an_attrs]
set ::mcp_gends [stc::subscribe -Parent $::mcp_project -configType Generator \
    -resultType GeneratorPortResults -viewAttributeList $::mcp_gen_attrs]
if {$::mcp_directional} {
    foreach dataset [list $::mcp_txds $::mcp_rxds] {
        stc::config $dataset -DisablePaging TRUE
    }
}
return "OK"
