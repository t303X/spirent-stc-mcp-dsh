proc configure_rfc2889 {kind ports} {
    lassign $ports src dst
    return [::sth::test_rfc2889_config -mode create -test $kind -src_hdl $src -dst_hdl $dst]
}
