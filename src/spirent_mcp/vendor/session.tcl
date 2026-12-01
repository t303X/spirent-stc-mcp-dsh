proc stage2_checked {result} {
    if {![keylget result status]} {error $result}
    return $result
}
proc stage2_open {chassis locations} {
    package require -exact SpirentTestCenter 5.18
    set session [stc::perform CSGetBllInfo]
    if {![dict get $session -Connected] || ![string match {*127.0.0.1:*} [dict get $session -Description]]} {
        error "Expected local TestCenter session: $session"
    }
    package require -exact SpirentHltApi 5.18
    set result [stage2_checked [sth::connect -offline 1 -device $chassis -port_list $locations]]
    if {![keylget result offline]} {error "TestCenter did not confirm offline mode"}
    puts "CONNECT $result"
    set handles {}
    foreach port $locations {lappend handles [keylget result port_handle.$chassis.$port]}
    return $handles
}
proc stage2_save {xml} {
    set receipt [stc::perform SaveAsXml -Config system1 -FileName $xml -SaveDefault true]
    if {![dict exists $receipt -State] || [dict get $receipt -State] ne "COMPLETED"
        || ![file isfile $xml] || [file size $xml] == 0} {
        error "SaveAsXml did not complete: $receipt"
    }
    return $receipt
}
