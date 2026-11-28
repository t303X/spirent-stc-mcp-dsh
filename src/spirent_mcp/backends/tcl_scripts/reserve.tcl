# Reserve the CSPs listed in ::mcp_csps ("chassis/slot/portgroup/port").
# Variables injected by native_tcl.py: csps (list), force (TRUE/FALSE).
if {[catch {set ::mcp_cmd [stc::perform ReservePort \
        -Location $::mcp_csps -RevokeOwner $::mcp_force]} err]} {
    return "ERR\tRESERVE_FAILED\t$err"
}
set ::mcp_state [stc::get $::mcp_cmd -State]
if {$::mcp_state ne "COMPLETED"} {
    return "ERR\t$::mcp_state\t[stc::get $::mcp_cmd -Status]"
}
return "OK"
