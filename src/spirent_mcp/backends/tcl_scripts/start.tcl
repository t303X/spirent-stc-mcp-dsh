# Configure the generator duration (or one burst), apply, and start traffic.
# Variables injected by native_tcl.py: duration (float seconds) and burst
# (frame count; empty string means duration mode).
set ::mcp_states {}
foreach gen $::mcp_gens {
    set cfg [stc::get $gen -children-GeneratorConfig]
    if {$::mcp_burst ne ""} {
        if {[catch {
            stc::config $cfg -DurationMode BURSTS -BurstSize $::mcp_burst \
                -Duration 1 -SchedulingMode RATE_BASED
        } err]} {
            return "ERR\tCONFIG_FAILED\t$err"
        }
        set mode [stc::get $cfg -DurationMode]
        set size [stc::get $cfg -BurstSize]
        if {$mode ne "BURSTS" || $size != $::mcp_burst} {
            return "ERR\tCONFIG_MISMATCH\tDurationMode=$mode BurstSize=$size"
        }
    } else {
        if {[catch {
            stc::config $cfg -DurationMode SECONDS -Duration $::mcp_duration \
                -SchedulingMode RATE_BASED
        } err]} {
            return "ERR\tCONFIG_FAILED\t$err"
        }
    }
}
stc::apply
if {[catch {stc::perform GeneratorStart -GeneratorList $::mcp_gens} err]} {
    return "ERR\tSTART_FAILED\t$err"
}
after 200
foreach gen $::mcp_gens { lappend ::mcp_states [stc::get $gen -State] }
join $::mcp_states ","
