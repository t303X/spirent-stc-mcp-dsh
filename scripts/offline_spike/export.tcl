# Run one 5.18 vendor configuration in a fresh, local Tcl process.
# Arguments: vendor application directory, case name, output XML.
lassign $argv application kind xml
lappend auto_path [file normalize $application]
foreach path [lrange $argv 3 end] {lappend auto_path [file normalize $path]}
set here [file dirname [file normalize [info script]]]
set phase init
if {[catch {
    if {![info exists env(STC_SESSION_LOOPBACK)] || $env(STC_SESSION_LOOPBACK) ne "true"} {
        error "STC_SESSION_LOOPBACK=true is required"
    }
    package require -exact SpirentTestCenter 5.18
    puts "VERSION [stc::get system1 -Version]"
    set session [stc::perform CSGetBllInfo]
    if {![dict get $session -Connected] || ![string match {*127.0.0.1:*} [dict get $session -Description]]} {
        error "Expected local loopback session: $session"
    }
    puts "SESSION $session"
    if {$kind eq "readback"} {
        set phase reload
        set loaded [stc::perform LoadFromXML -FileName [file normalize $xml]]
        if {[dict get $loaded -State] ne "COMPLETED"} {error $loaded}
        set project [stc::get system1 -children-Project]
        set config [stc::get $project -children-Rfc2544ThroughputConfig]
        set group [stc::get $config -TrafficDescriptorGroupBinding-targets]
        set descriptor [stc::get $group -children-TrafficDescriptor]
        foreach attr {SrcBinding DstBinding} {
            set port [stc::get $descriptor -$attr-targets]
            puts "READBACK $attr [stc::get $port -Location]"
        }
        foreach attr {CustomFrameSizeList SearchMode DisplayLoadUnit RateLowerLimit RateUpperLimit
                      RateInitial IgnoreMinMaxLimits DurationSeconds NumOfTrials} {
            puts "READBACK $attr [stc::get $config -$attr]"
        }
        puts "RELOADED [file normalize $xml]"
        exit 0
    }
    package require -exact SpirentHltApi 5.18
    set chassis 192.0.2.10
    set locations {1/1 1/2}
    if {$kind in {forwarding_test max_forward_test addr_caching_capacity addr_learn_rate broadcast}} {
        lappend locations 1/3 1/4
    }
    set phase connect
    set result [sth::connect -offline 1 -device $chassis -port_list $locations]
    puts "CONNECT $result"
    if {![keylget result status] || ![keylget result offline]} {error $result}
    set ports {}
    foreach loc $locations {lappend ports [keylget result port_handle.$chassis.$loc]}
    set phase configure
    switch -- $kind {
        throughput - latency - fl - b2b {
            source [file join $here rfc2544.tcl]
            set result [configure_rfc2544 $kind $ports]
        }
        forwarding_test - max_forward_test - addr_caching_capacity - addr_learn_rate - broadcast {
            source [file join $here rfc2889.tcl]
            if {$kind eq "broadcast"} {
                set class Rfc2889BroadcastFrameForwardingConfig
                if {![catch {stc::help $class} help]} {puts "OBJECT HELP $class: [string range $help 0 220]"}
            }
            set result [configure_rfc2889 $kind $ports]
        }
        vlan_broadcast - bgp - ospf - dhcp {
            source [file join $here protocol.tcl]
            set result [configure_protocol $kind $ports]
        }
        default {error "Unknown case $kind"}
    }
    puts "CONFIG $result"
    if {![keylget result status]} {error $result}
    set phase export
    puts "SAVE [stc::perform SaveAsXml -Config system1 -FileName [file normalize $xml] -SaveDefault true]"
    if {![file isfile $xml] || [file size $xml] == 0} {error "No XML produced"}
} reason options]} {
    puts stderr "FAILED $phase: $reason"
    puts stderr [dict get $options -errorinfo]
    exit 1
}
puts "EXPORTED $kind [file size $xml]"
