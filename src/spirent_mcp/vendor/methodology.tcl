# Public TestCase JSON configuration path. Never use a Run* command supplied by the caller.
proc stage2_methodology {params ports filename} {
    if {$::stage2_mode ne "offline"} {error "Methodology is offline only"}
    set result [stc::perform RunMethodologyTest -EnableLoadFromFileName TRUE \
        -TestCaseJsonFileName $filename -EnableResourceCheck FALSE -EnableSequencerStart FALSE]
    if {[dict get $result -State] ne "COMPLETED" || [dict get $result -EnableResourceCheck]
        || [dict get $result -EnableSequencerStart]} {
        error "Offline methodology configuration failed: $result"
    }
    set key [dict get $result -TestCaseKey]
    if {![string match "[dict get $params methodology]-*" $key]} {
        error "Unexpected methodology: $result"
    }
    # The manager replaces the HLTAPI ports when it loads the selected sequence.
    set project [stc::get system1 -children-Project]
    set current [stc::get $project -children-Port]
    set state [stc::get sequencer1 -State]
    if {$state ne "IDLE" || [llength $current] != [llength $ports]} {
        error "Unexpected state after offline configuration: $state, $current"
    }
    foreach port $current {
        if {[stc::get $port -Online]} {error "Expected offline port: $port"}
    }
    puts "Methodology $key, ports $current offline, sequencer $state"
    return $result
}
