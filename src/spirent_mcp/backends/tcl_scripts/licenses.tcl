# Query the license features of the first connected chassis.
# Returns one feature per line, or "ERR\t<state>\t<status>" on failure.
# Variables injected by native_tcl.py: none.
set ::mcp_mgr [stc::get system1 -children-PhysicalChassisManager]
set ::mcp_chassis_handle [lindex [stc::get $::mcp_mgr -children-PhysicalChassis] 0]
if {$::mcp_chassis_handle eq ""} {
    return "ERR\tNO_CHASSIS\tno chassis is connected"
}
set ::mcp_cmd [stc::perform GetChassisLicenseInfo -Chassis $::mcp_chassis_handle]
set ::mcp_state [stc::get $::mcp_cmd -State]
if {$::mcp_state ne "COMPLETED"} {
    return "ERR\t$::mcp_state\t[stc::get $::mcp_cmd -Status]"
}
join [stc::get $::mcp_cmd -FeatureList] "\n"
