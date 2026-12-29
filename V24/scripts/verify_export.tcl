# 仅在 Vivado 已 open_run impl_1 后执行。任何硬门槛未通过时，停止交付位流。
report_route_status -file $report/route_status.rpt
report_utilization -file $report/implemented_utilization.rpt
report_utilization -hierarchical -file $report/implemented_hierarchy.rpt
report_timing_summary -delay_type min_max -report_unconstrained -file $report/implemented_timing.rpt
report_timing -max_paths 20 -sort_by group -file $report/top_paths.rpt
report_clock_utilization -file $report/clocks.rpt
check_timing -verbose -file $report/check_timing.rpt
report_drc -file $report/implemented_drc.rpt
set bad [get_drc_violations -quiet -filter {SEVERITY == "Error" || SEVERITY == "Critical Warning"}]
# 功耗来自 Vivado 的默认活动率估算，不能在报告里替代板端传感器实测。
report_power -file $report/power_vectorless.rpt
set wns [get_property SLACK [get_timing_paths -delay_type max -max_paths 1]]
set whs [get_property SLACK [get_timing_paths -delay_type min -max_paths 1]]
puts "V24 IMPLEMENTED clock=$hz WNS=$wns WHS=$whs DRC_ERROR_OR_CRITICAL=[llength $bad]"
if {[llength $bad]} {error "Fix DRC first: $bad"}
foreach slack [list $wns $whs] {
    if {![string is double -strict $slack] || $slack < 0} {error "Timing not closed: WNS=$wns WHS=$whs"}
}
set f [open $report/implemented_timing.rpt r]
set timing [read $f]
close $f
if {![regexp {All user specified timing constraints are met} $timing]} {error "Missing passing timing verdict"}
if {![regexp {There are 0 register/latch pins with no clock} $timing] && [regexp {There are [1-9][0-9]* register/latch pins with no clock} $timing]} {error "Unclocked registers"}
if {[regexp {There are [1-9][0-9]* pins that are not constrained for maximum delay} $timing]} {error "Unconstrained paths"}
# 放行前逐项检查可布线网络总数和实际已布网络数。不能只看是否报过 DRC 错。
set fd [open $report/route_status.rpt r]
set route_text [read $fd]
close $fd
if {![regexp -nocase {of routable nets\.*\s*:\s*([0-9]+)} $route_text -> count] ||
    ![regexp -nocase {of fully routed nets\.*\s*:\s*([0-9]+)} $route_text -> complete] ||
    ![regexp -nocase {of nets with routing errors\.*\s*:\s*([0-9]+)} $route_text -> failed] ||
    $count<=0 || $complete!=$count || $failed!=0} {error "Incomplete routed design"}
puts "V24_ROUTE_OK fully_routed=$complete total=$count"
set impl [get_property DIRECTORY [get_runs impl_1]]
set handoff [file join $home prj $project.gen sources_1 bd $design hw_handoff $design.hwh]
if {![file isfile $handoff]} {error "No HWH at $handoff"}
# 保存与最终位流严格对应的布线后检查点，避免误打开第一次布线结果。
file mkdir $home/routed
write_checkpoint -force $home/routed/v24_routed.dcp
write_bitstream -force $impl/$top.bit
file copy $impl/$top.bit $deliver/v24.bit
file copy $handoff $deliver/v24.hwh
puts "V24_BIT_OK $deliver/v24.bit"
write_hw_platform -fixed -include_bit -file $deliver/v24.xsa
puts "V24_BUILD_COMPLETE HZ=$hz WNS=$wns WHS=$whs"
