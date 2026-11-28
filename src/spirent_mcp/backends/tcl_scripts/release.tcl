# Release the CSPs listed in ::mcp_csps.
# Variables injected by native_tcl.py: csps (list).
if {[catch {stc::release $::mcp_csps} err]} {
    return "ERR\tRELEASE_FAILED\t$err"
}
return "OK"
