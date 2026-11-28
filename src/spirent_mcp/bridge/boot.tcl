# MCP tclsh bridge boot script (native stc:: only)
fconfigure stdin  -encoding binary -translation binary
fconfigure stdout -encoding binary -translation binary
fconfigure stderr -encoding binary -translation binary
encoding system utf-8

if {[info exists env(STC_TCL_LIB_DIR)] && $env(STC_TCL_LIB_DIR) ne ""} {
    lappend auto_path $env(STC_TCL_LIB_DIR)
}
if {![info exists env(STC_DEFER_PACKAGE_LOAD)] && [catch {package require SpirentTestCenter} err]} {
    puts "HELLO 0 [info patchlevel] [string map {\n { }} $err]"
    flush stdout
    exit 1
}
puts "HELLO 1 [pid] [info patchlevel]"
flush stdout

while {[gets stdin hdr] >= 0} {
    if {![regexp {^REQ (\d+) (\d+)$} $hdr -> seq n]} { continue }
    set body [encoding convertfrom utf-8 [read stdin $n]]
    read stdin 1
    if {[catch {uplevel #0 $body} res]} {
        set b [encoding convertto utf-8 "ERROR: $res"]
        set status ERR
    } else {
        set b [encoding convertto utf-8 $res]
        set status OK
    }
    puts "RES $seq $status [binary encode base64 $b]"
    flush stdout
}
