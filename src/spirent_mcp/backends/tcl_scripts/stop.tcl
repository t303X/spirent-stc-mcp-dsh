# Stop traffic and poll Generator.State until STOPPED or the wait budget ends.
# Variables injected by native_tcl.py: wait_ms (int).
if {[catch {stc::perform GeneratorStop -GeneratorList $::mcp_gens} err]} {
    return "ERR\tSTOP_FAILED\t$err"
}
set ::mcp_deadline [expr {[clock milliseconds] + $::mcp_wait_ms}]
while {1} {
    set ::mcp_states {}
    set ::mcp_all 1
    foreach gen $::mcp_gens {
        set st [stc::get $gen -State]
        lappend ::mcp_states $st
        if {$st ne "STOPPED"} { set ::mcp_all 0 }
    }
    if {$::mcp_all} { break }
    if {[clock milliseconds] >= $::mcp_deadline} { break }
    after 200
}
join $::mcp_states ","
