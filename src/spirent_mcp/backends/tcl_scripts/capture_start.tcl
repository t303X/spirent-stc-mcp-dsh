# Start packet capture on ports that were created by apply.tcl.
# Variables injected by native_capture.py: locations (list of slot/port/index).
set ::mcp_capture_proxies {}
foreach loc $::mcp_locations {
    if {![info exists ::mcp_ports_by_loc($loc)]} {
        error "capture port was not applied: $loc"
    }
    set proxy [stc::get $::mcp_ports_by_loc($loc) -children-capture]
    stc::config $proxy -mode REGULAR_MODE -srcMode TX_RX_MODE
    stc::perform CaptureStart -captureProxyId $proxy
    lappend ::mcp_capture_proxies $proxy
}
return "OK\t[llength $::mcp_capture_proxies]"
