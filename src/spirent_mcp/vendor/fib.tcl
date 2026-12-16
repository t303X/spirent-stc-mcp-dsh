# OSPFv2 summary_pool: HltAPI/SampleScripts/hltapiForPython/hlapiGen_python_ospfv2_lsa3.py.
# ospfTable.tcl:351-356 steps by network; trafficConfigTable.tcl:243-245 by IP.
proc stage2_fib {params ports {verdict {}}} {
    stage2_protocol $params $ports
    lassign $::stage2_proto_sessions ingress egress
    set src [dict get $ingress session]
    set dst [dict get $egress session]
    set network [dict get $params prefix_start]
    set length [dict get $params prefix_length]
    set count [dict get $params route_count]
    # hlapiGen_python_ospfv2_lsa3.py:197,241 and ospfTable.tcl:338.
    # The type 3 originator must advertise its ABR bit in its own type 1 LSA.
    set rid [dict get $dst router_id]
    set abr [stage2_checked [sth::emulation_ospf_lsa_config -mode create -type router \
        -handle [dict get $egress handle] -adv_router_id $rid -link_state_id $rid -router_abr 1]]
    set lsa [stage2_checked [sth::emulation_ospf_lsa_config -mode create -type summary_pool \
        -handle [dict get $egress handle] -adv_router_id $rid \
        -summary_number_of_prefix $count -summary_prefix_start $network \
        -summary_prefix_length $length -summary_prefix_step 1 \
        -summary_prefix_metric [dict get $params metric]]]

    # One destination per prefix. /31 and /32 use the first address itself.
    set first [split $network .]
    if {$length < 31} {lset first 3 [expr {[lindex $first 3] + 1}]}
    binary scan [binary format I [expr {1 << (32 - $length)}]] cu4 step
    set mac [stc::get [stc::get [dict get $ingress handle] -children-EthIIIf] -SourceMac]
    set traffic [stage2_checked [sth::traffic_config -mode create -port_handle [lindex $ports 0] \
        -dest_port_list [lindex $ports 1] -l2_encap ethernet_ii -length_mode fixed \
        -transmit_mode continuous -disable_signature 0 -frame_size [dict get $params frame_size] \
        -rate_pps [dict get $params rate_pps] -mac_src $mac \
        -mac_discovery_gw [dict get $src gateway_ip_addr] -l3_protocol ipv4 \
        -ip_src_addr [dict get $src intf_ip_addr] -ip_src_mode fixed \
        -ip_dst_addr [join $first .] -ip_dst_mode increment -ip_dst_step [join $step .] \
        -ip_dst_count $count]]
    set routers [list [dict get $ingress handle] [dict get $egress handle]]
    if {$::stage2_mode eq "live"} {
        set trs [stc::get project1 -children-TestResultSetting]
        stc::config $trs -SaveResultsRelativeTo CURRENT_WORKING_DIR -ResultsDirectory fib
    }
    if {$verdict ne ""} {
        stage2_fib_search $params $ports $routers $verdict
    } elseif {$::stage2_mode eq "live"} {
        set commands [stage2_fib_trial sequencer1 $ports $routers 5 10]
        lappend commands [stc::create DeviceStopCommand -under sequencer1 -DeviceList $routers]
        stc::config sequencer1 -CommandList $commands
    }
    return [dict create abr $abr summary $lsa traffic $traffic]
}

# Bind the original ObjectIterator to one more configurator, as in RFC2889ADDRCACHECAPACITY.
proc stage2_fib_bind {iterator config} {
    foreach prop {currval iteration} {
        stc::create PropertyChainingConfig -under $iterator \
            -SourcePropertyId spirent.methodology.iteratorcommand.$prop \
            -TargetPropertyId spirent.methodology.iteratorconfigcommand.$prop \
            -PropertyChain-targets $config
    }
}

# Build the sequence only. No command in it is performed during export.
proc stage2_fib_search {p ports routers verdict} {
    lassign $ports tx rx
    set stream [stc::get $tx -children-StreamBlock]
    set modifier [stc::get $stream -children-RangeModifier]
    set ospf [stc::get [lindex $routers 1] -children-Ospfv2RouterConfig]
    set net [stc::get [stc::get $ospf -children-SummaryLsaBlock] -children-Ipv4NetworkBlock]
    set group [stc::create spirent.methodology.manager.MethodologyGroupCommand -under sequencer1]
    set init [stc::create spirent.methodology.InitGroupCommand -under $group]
    set start [stc::create spirent.methodology.StartOfTestCommand -under $init -ErrorOnFailure TRUE]
    set saveArgs {-ResultFileName OspfFib.db -SaveDetailedResults TRUE -CollectResult TRUE -LoopMode APPEND}
    set save [stc::create SaveResultsCommand -under $init {*}$saveArgs]
    stc::config $init -CommandList [list $start $save]
    set test [stc::create spirent.methodology.TestGroupCommand -under $group -DisplayName OspfFib]
    set loop [stc::create spirent.methodology.IterationWhileCommand -under $test \
        -IterationName PrefixCount -Condition PASSED -EnableApplyVerdict TRUE -EnableIterationTestReport TRUE]
    set iter [stc::create spirent.methodology.ObjectIteratorCommand -under $loop \
        -IterMode BINARY -StepMode ABSOLUTE -StepVal 1 -ValueType RANGE -BreakOnFail FALSE \
        -MinVal [dict get $p min_routes] -MaxVal [dict get $p route_count]]
    set check [stc::create spirent.methodology.RunSqlCommand -under $loop \
        -ErrorOnFailure TRUE -DbJsonString $verdict]
    set body {}
    foreach {type target property} [list Ipv4NetworkBlock $net NetworkCount RangeModifier $modifier RecycleCount] {
        set cfg [stc::create spirent.methodology.IteratorConfigPropertyValueCommand -under $loop \
            -ObjectList $target -ClassName $type -PropertyName $property -ErrorOnFailure TRUE]
        stage2_fib_bind $iter $cfg
        lappend body $cfg
    }
    set cfg [stc::create spirent.methodology.IteratorConfigJsonPropertyValueCommand -under $loop \
        -ObjectList $check -ClassName spirent.methodology.RunSqlCommand -PropertyName DbJsonString \
        -KeyList {sql_operations[0].sql_statement[1].dynamic} -ErrorOnFailure TRUE]
    stage2_fib_bind $iter $cfg
    lappend body $cfg
    # RTRSCALEBGP 45842: ApplyToIL cannot reset as a direct sequencer child.
    set apply {{"description":"Force Apply","command_list":[{"command_name":"ApplyToILCommand"}]}}
    lappend body [stc::create spirent.methodology.ExecuteWithTagsCommand -under $loop \
        -EnableLoadFromFileName FALSE -CmdJsonString $apply -ErrorOnFailure TRUE \
        -ApplyPassFailState FALSE]
    lappend body {*}[stage2_fib_trial $loop $ports $routers [dict get $p settle_s] [dict get $p duration_s]]
    lappend body $check [stc::create DeviceStopCommand -under $loop -DeviceList $routers]
    stc::config $loop -ExpressionCommand $iter -CommandList $body
    stc::config $test -CommandList $loop
    stc::config $group -CommandList [list $init $test]
    stc::config sequencer1 -CommandList $group
    if {[stc::get sequencer1 -State] ne "IDLE"} {error "Expected idle FIB sequencer"}
    if {$::stage2_mode eq "offline"} {
        foreach port $ports {
            if {[stc::get $port -Online]} {error "FIB expected offline port: $port"}
        }
        puts "OSPF FIB search configured, ports offline, sequencer IDLE"
    }
}

proc stage2_fib_trial {loop ports routers settle duration} {
    lassign $ports tx rx
    set gen [stc::get $tx -children-Generator]
    set analyzer [stc::get $rx -children-Analyzer]
    set stream [stc::get $tx -children-StreamBlock]
    lappend body [stc::create DeviceStartCommand -under $loop -DeviceList $routers]
    lappend body [stc::create WaitForRouterStateCommand -under $loop -ObjectList $routers \
        -WaitRouterState PROTOCOL_UP -WaitTime 60 -ErrorOnFailure TRUE]
    lappend body [stc::create WaitCommand -under $loop -WaitTime $settle]
    lappend body [stc::create ArpNdStartOnAllStreamBlocksCommand -under $loop -PortList $tx]
    lappend body [stc::create StreamBlockWaitForResolveCommand -under $loop \
        -ObjectList $stream -WaitTime 30 -ErrorOnFailure TRUE]
    lappend body [stc::create ResultsClearAllCommand -under $loop -PortList $ports]
    lappend body [stc::create AnalyzerStartCommand -under $loop -AnalyzerList $analyzer]
    lappend body [stc::create GeneratorStartCommand -under $loop -GeneratorList $gen]
    lappend body [stc::create WaitCommand -under $loop -WaitTime $duration]
    lappend body [stc::create GeneratorStopCommand -under $loop -GeneratorList $gen]
    lappend body [stc::create WaitCommand -under $loop -WaitTime 2]
    lappend body [stc::create AnalyzerStopCommand -under $loop -AnalyzerList $analyzer]
    lappend body [stc::create SaveResultsCommand -under $loop -ResultFileName OspfFib.db \
        -SaveDetailedResults TRUE -CollectResult TRUE -LoopMode APPEND]
    return $body
}
