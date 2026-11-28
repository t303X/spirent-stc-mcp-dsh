# Configure one RFC 2544 benchmark with the vendor HLT API.
proc configure_rfc2544 {kind ports} {
    if {[llength $ports] < 2} {
        error "RFC 2544 requires two offline port handles"
    }
    lassign $ports sourcePort destinationPort
    set options [list -mode create -test_type $kind \
        -src_port $sourcePort -dst_port $destinationPort \
        -traffic_pattern pair -endpoint_creation 1 -bidirectional 0 \
        -enable_learning 0 -latency_type FIFO \
        -frame_size_mode custom -frame_size {64 512} \
        -iteration_count 1 -test_duration_mode seconds -test_duration 60]
    switch -- $kind {
        throughput {
            lappend options -search_mode binary -rate_lower_limit 10 \
                -rate_upper_limit 90 -initial_rate 50 -ignore_limit 0
        }
        latency {
            lappend options -load_type custom -load_list 50
        }
        fl {
            lappend options -load_type step -load_start 100 -load_end 40 -load_step 20
        }
        b2b {}
        default {error "Unsupported RFC 2544 test type: $kind"}
    }
    set result [sth::test_rfc2544_config {*}$options]
    if {![keylget result status]} {
        error "RFC 2544 $kind configuration failed: $result"
    }
    return $result
}
