proc stage2_native {params ports {readback_dir {}}} {
    set project [stc::get system1 -children-Project]
    if {[dict get $params kind] eq "broadcast_forwarding"} {
        set devices {}
        foreach location [dict get $params ports] port $ports {
            set endpoint [dict get $params endpoints $location]
            set gen [stc::create EmulatedDeviceGenParams -under $project -Count 1 -SelectedPort-targets $port]
            stc::create DeviceGenEthIIIfParams -under $gen -UseDefaultPhyMac FALSE \
                -SrcMac [dict get $endpoint mac]
            stc::create DeviceGenIpv4IfParams -under $gen -Addr [dict get $endpoint ipv4] \
                -PrefixLength [dict get $endpoint prefix_length]
            set result [stc::perform DeviceGenConfigExpand -DeleteExisting NO -GenParams $gen]
            set device [dict get $result -ReturnList]
            if {[llength $device] != 1 || [stc::get $device -AffiliationPort-targets] ne $port} {
                error "Vendor device is not bound to the requested port: $result"
            }
            lappend devices $device
        }
        set setup [stc::perform Rfc2889SetupBroadcastFrameForwardingTest \
            -SrcDeviceList [lindex $devices 0] -DstDeviceList [lrange $devices 1 end] \
            -FrameSizeList [dict get $params frame_sizes] -Duration [dict get $params duration_sec] \
            -DurationMode SECONDS -SearchMode BINARY -RateLowerLimit [dict get $params min_pct] \
            -RateInitial [dict get $params initial_pct] -RateUpperLimit [dict get $params max_pct]]
        set sequencer [stc::get system1 -children-Sequencer]
        if {[dict get $setup -State] ne "COMPLETED" ||
            [llength [stc::get $project -children-Rfc2889BroadcastFrameForwardingConfig]] != 1 ||
            [llength $sequencer] != 1 || ![llength [stc::get $sequencer -CommandList]]} {
            error "Broadcast benchmark setup incomplete: $setup"
        }
        return $setup
    }
    set aliases [dict create project $project]
    set index 0
    foreach port $ports {dict set aliases port[incr index] $port}
    foreach step [dict get $params steps] {
        set args {}
        dict for {key value} [dict get $step attributes] {lappend args -$key $value}
        dict for {relation refs} [dict get $step targets] {
            set targets {}
            foreach ref $refs {lappend targets [dict get $aliases $ref]}
            lappend args -${relation}-targets $targets
        }
        dict set aliases [dict get $step name] [stc::create [dict get $step object_type] \
            -under [dict get $aliases [dict get $step parent]] {*}$args]
    }
    # A scoped export yields each created handle's persisted XML ID, even for duplicate names.
    set index 0
    foreach step [dict get $params steps] {
        set alias [dict get $step name]
        set xml [file join $readback_dir [incr index].xml]
        set receipt [stc::perform SaveAsXml -Config [dict get $aliases $alias] -FileName $xml -SaveDefault true]
        if {[dict get $receipt -State] ne "COMPLETED" || ![file isfile $xml] || [file size $xml] == 0} {
            error "SaveAsXml did not complete for $alias: $receipt"
        }
    }
    return $aliases
}
