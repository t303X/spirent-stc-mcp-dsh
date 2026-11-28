# Offline-safe inventory: walk the connected chassis hierarchy and return one
# record per physical port as "<slot>/<portgroup>/<port>\t<owner>".
# Variables injected by native_tcl.py: none.
set ::mcp_out {}
set ::mcp_mgr [stc::get system1 -children-PhysicalChassisManager]
foreach ch [stc::get $::mcp_mgr -children-PhysicalChassis] {
    set host [stc::get $ch -Hostname]
    foreach tm [stc::get $ch -children-PhysicalTestmodule] {
        set slot [stc::get $tm -Index]
        foreach pg [stc::get $tm -children-PhysicalPortgroup] {
            set pgidx [stc::get $pg -Index]
            set owner [stc::get $pg -OwnerUserId]
            foreach p [stc::get $pg -children-PhysicalPort] {
                lappend ::mcp_out "$slot/$pgidx/[stc::get $p -Index]\t$owner"
            }
        }
    }
}
join $::mcp_out "\n"
