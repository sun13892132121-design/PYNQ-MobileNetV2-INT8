# 仅用于 150 MHz 及以上试验，打开布线完成的 impl_1 后调用，不改变任何时序约束。
# 物理优化会更新当前打开的网表。成功后独立保存最终 DCP，不能把原始快照当成最终电路。
# 无论本文件是否触发优化，外层都要执行 verify_export.tcl 的完整时序、DRC 和打包检查。
proc v21_slack_pair {} {
    set s [get_property SLACK [get_timing_paths -delay_type max -max_paths 1]]
    set h [get_property SLACK [get_timing_paths -delay_type min -max_paths 1]]
    foreach x [list $s $h] {
        if {![string is double -strict $x]} {error "V21 missing timing value"}
    }
    return [list $s $h]
}

proc v21_refine_route {home report} {
    lassign [v21_slack_pair] setup hold
    puts "V21_ORIGINAL_ROUTE WNS=$setup WHS=$hold"
    if {$setup >= 0 && $hold >= 0} {return}
    report_timing_summary -delay_type min_max -report_unconstrained -file $report/initial_timing.rpt
    report_timing -max_paths 20 -sort_by group -file $report/initial_paths.rpt
    report_route_status -file $report/initial_route.rpt
    set fd [open $report/physical_opt.txt w]
    puts $fd "initial WNS=$setup WHS=$hold"
    for {set round 1} {$round <= 2} {incr round} {
        set before [expr {min($setup,$hold)}]
        phys_opt_design
        lassign [v21_slack_pair] setup hold
        puts $fd "phys_opt_design pass=$round WNS=$setup WHS=$hold"
        puts "V21_POST_ROUTE pass=$round WNS=$setup WHS=$hold"
        set worst [expr {min($setup,$hold)}]
        if {$worst >= 0 || $worst <= $before || $worst < -0.200} {break}
    }
    close $fd
    # 这些报告都要指向本次优化后的网表，而非自动生成的首轮布线报告。
    report_methodology -file $report/methodology_drc_routed.rpt
    report_bus_skew -warn_on_violation -file $report/bus_skew_routed.rpt
    if {$setup>=0 && $hold>=0} {
        write_checkpoint $home/refined_routed.dcp
    }
}
v21_refine_route $home $report
