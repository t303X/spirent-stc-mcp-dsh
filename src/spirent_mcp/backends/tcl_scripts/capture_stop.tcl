# Stop packet capture and save every port buffer as a PCAP file.
# Variables injected by native_capture.py: directory (str), stem (str).
set total 0
set files {}
foreach proxy $::mcp_capture_proxies {
    stc::perform CaptureStop -captureProxyId $proxy
    incr total [stc::get $proxy -PktCount]
    set file [file join $::mcp_directory "${::mcp_stem}_[llength $files].pcap"]
    stc::perform CaptureDataSave -captureProxyId $proxy \
        -FileName $file -FileNameFormat PCAP -IsScap FALSE
    lappend files $file
}
set ::mcp_capture_proxies {}
return "OK\t$total\t[join $files ,]"
