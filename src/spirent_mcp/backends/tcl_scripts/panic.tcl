# Emergency stop: stop all generators, optionally release the reserved CSPs.
# Returns "<stopped>\t<released>\t<evidence>" where released is TRUE/FALSE.
# Variables injected by native_tcl.py: release_ports (TRUE/FALSE), csps (list).
set ::mcp_gens {}
set ::mcp_complete 1
if {[info exists ::mcp_ports] && [llength $::mcp_ports] > 0} {
    foreach port $::mcp_ports {
        if {[catch {
            set gen [stc::get $port -children-Generator]
            lappend ::mcp_gens {*}$gen
        }]} { set ::mcp_complete 0 }
    }
}
set ::mcp_stopped "unconfirmed"
set ::mcp_evidence "no generator state observed"
if {[llength $::mcp_gens] > 0} {
    catch {stc::perform GeneratorStop -GeneratorList $::mcp_gens}
    set ::mcp_states {}
    foreach gen $::mcp_gens {
        catch {lappend ::mcp_states [stc::get $gen -State]}
    }
    if {$::mcp_complete && [llength $::mcp_states] == [llength $::mcp_gens]} {
        set ::mcp_all 1
        foreach st $::mcp_states { if {$st ne "STOPPED"} { set ::mcp_all 0 } }
        if {$::mcp_all} { set ::mcp_stopped "confirmed" }
        set ::mcp_evidence "Generator.State=[join $::mcp_states ,]"
    }
}
set ::mcp_released FALSE
if {$::mcp_release_ports && $::mcp_stopped ne "confirmed"} {
    append ::mcp_evidence "; release skipped: stop was not confirmed"
} elseif {$::mcp_release_ports} {
    if {![info exists ::mcp_csps] || [llength $::mcp_csps] == 0} {
        set ::mcp_evidence "$::mcp_evidence; release skipped: no reserved CSPs known"
    } elseif {[catch {stc::release $::mcp_csps} ::mcp_rel_err]} {
        set ::mcp_evidence "$::mcp_evidence; release failed: $::mcp_rel_err"
    } else {
        set ::mcp_released TRUE
        set ::mcp_evidence "$::mcp_evidence; released [llength $::mcp_csps] CSPs"
    }
}
return "$::mcp_stopped\t$::mcp_released\t$::mcp_evidence"
