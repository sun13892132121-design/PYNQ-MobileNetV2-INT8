# V20 PYNQ-Z1. Run from an independent short directory.
# vivado -mode batch -source .../scripts/build_reproducible.tcl -tclargs build/v20 125 bd|build
if {$argc < 1 || $argc > 3} {error "Expected work_dir ?clock_mhz? ?bd|build?"}
set h [file normalize [lindex $argv 0]]
set mhz [expr {$argc >= 2 ? [lindex $argv 1] : 125.0}]
set action [expr {$argc >= 3 ? [lindex $argv 2] : "build"}]
if {$action ni {bd build}} {error "Expected bd or build"}
if {![string is double -strict $mhz] || $mhz < 25.0 || $mhz > 200.0} {error "Bad clock frequency"}
set src [file normalize [file join [file dirname [info script]] .. rtl]]
set snap $h/source_snapshot
foreach dir [list $snap $h/vivado $h/bitstream $h/reports] {
    if {[file exists $dir]} {error "Select a new build directory. Already present: $dir"}
}
file mkdir $snap $h/reports $h/bitstream
foreach path [lsort [glob -directory $src *.v]] {
    if {[file tail $path] ni {cnn_top.v cnn_axilite_ctrl.v}} {
        file copy $path $snap/
    }
}
foreach name {v18_top v18_control v18_reader v18_writer v18_sequencer v18_plan v18_scatter cnn_axis_wrapper} {
    if {![file isfile $snap/$name.v]} {error "Missing RTL $name"}
}
set_param general.maxThreads 4
if {[info exists ::env(PYNQ_BOARD_REPO)]} {
    set_param board.repoPaths [list [file normalize $::env(PYNQ_BOARD_REPO)]]
} elseif {[info exists ::env(XILINX_VIVADO)] && [file isdirectory $::env(XILINX_VIVADO)/data/boards/board_files]} {
    set_param board.repoPaths [list [file normalize $::env(XILINX_VIVADO)/data/boards/board_files]]
}
create_project pacc $h/vivado/pacc -part xc7z020clg400-1
if {[file isdirectory $h/cache/ip]} {
    set_property ip_output_repo $h/cache/ip [current_project]
    set_property ip_cache_permissions {read write} [current_project]
}
set_property board_part www.digilentinc.com:pynq-z1:part0:1.0 [current_project]
add_files [glob -directory $snap *.v]
update_compile_order -fileset sources_1
create_bd_design cnn_system
create_bd_cell -type ip -vlnv xilinx.com:ip:processing_system7:5.5 ps7
apply_bd_automation -rule xilinx.com:bd_rule:processing_system7 -config {make_external "FIXED_IO, DDR" apply_board_preset "1" Master "Disable" Slave "Disable"} [get_bd_cells ps7]
set_property -dict [list CONFIG.PCW_USE_M_AXI_GP0 {1} CONFIG.PCW_USE_S_AXI_HP0 {1} CONFIG.PCW_S_AXI_HP0_DATA_WIDTH {64} CONFIG.PCW_FPGA0_PERIPHERAL_FREQMHZ [format %.6f $mhz] CONFIG.PCW_EN_CLK0_PORT {1} CONFIG.PCW_EN_RST0_PORT {1}] [get_bd_cells ps7]
create_bd_cell -type module -reference v18_top v18_top_0
foreach ic {ctrl_interconnect mem_interconnect} {
    create_bd_cell -type ip -vlnv xilinx.com:ip:axi_interconnect:2.1 $ic
    set_property -dict [list CONFIG.NUM_SI {1} CONFIG.NUM_MI {1}] [get_bd_cells $ic]
}
create_bd_cell -type ip -vlnv xilinx.com:ip:proc_sys_reset:5.0 rst_pl
set_property -dict [list CONFIG.C_AUX_RESET_HIGH {1}] [get_bd_cells rst_pl]
create_bd_cell -type ip -vlnv xilinx.com:ip:xlconstant:1.1 const_one
set_property CONFIG.CONST_VAL {1} [get_bd_cells const_one]
create_bd_cell -type ip -vlnv xilinx.com:ip:xlconstant:1.1 const_zero
set_property CONFIG.CONST_VAL {0} [get_bd_cells const_zero]
connect_bd_intf_net [get_bd_intf_pins ps7/M_AXI_GP0] [get_bd_intf_pins ctrl_interconnect/S00_AXI]
connect_bd_intf_net [get_bd_intf_pins ctrl_interconnect/M00_AXI] [get_bd_intf_pins v18_top_0/S_AXI]
connect_bd_intf_net [get_bd_intf_pins v18_top_0/M_AXI] [get_bd_intf_pins mem_interconnect/S00_AXI]
connect_bd_intf_net [get_bd_intf_pins mem_interconnect/M00_AXI] [get_bd_intf_pins ps7/S_AXI_HP0]
foreach pin {ps7/M_AXI_GP0_ACLK ps7/S_AXI_HP0_ACLK v18_top_0/aclk ctrl_interconnect/ACLK ctrl_interconnect/S00_ACLK ctrl_interconnect/M00_ACLK mem_interconnect/ACLK mem_interconnect/S00_ACLK mem_interconnect/M00_ACLK rst_pl/slowest_sync_clk} {
    connect_bd_net [get_bd_pins ps7/FCLK_CLK0] [get_bd_pins $pin]
}
connect_bd_net [get_bd_pins ps7/FCLK_RESET0_N] [get_bd_pins rst_pl/ext_reset_in]
connect_bd_net [get_bd_pins const_one/dout] [get_bd_pins rst_pl/dcm_locked]
connect_bd_net [get_bd_pins const_zero/dout] [get_bd_pins rst_pl/aux_reset_in] [get_bd_pins rst_pl/mb_debug_sys_rst]
connect_bd_net [get_bd_pins rst_pl/peripheral_aresetn] [get_bd_pins v18_top_0/aresetn]
foreach pin {ctrl_interconnect/ARESETN ctrl_interconnect/S00_ARESETN ctrl_interconnect/M00_ARESETN mem_interconnect/ARESETN mem_interconnect/S00_ARESETN mem_interconnect/M00_ARESETN} {
    connect_bd_net [get_bd_pins rst_pl/interconnect_aresetn] [get_bd_pins $pin]
}
set ctrl [get_bd_addr_segs -of_objects [get_bd_intf_pins v18_top_0/S_AXI]]
set ddr [get_bd_addr_segs ps7/S_AXI_HP0/HP0_DDR_LOWOCM]
set master [get_bd_addr_spaces -of_objects [get_bd_intf_pins v18_top_0/M_AXI]]
if {[llength $ctrl] != 1 || [llength $ddr] != 1 || [llength $master] != 1} {
    error "Missing address segment. Ctrl=$ctrl DDR=$ddr arena=$master"
}
assign_bd_address -target_address_space [get_bd_addr_spaces ps7/Data] -offset 0x40000000 -range 4K $ctrl
assign_bd_address -target_address_space $master -offset 0x00000000 -range 512M $ddr
validate_bd_design
set hz [get_property CONFIG.FREQ_HZ [get_bd_pins ps7/FCLK_CLK0]]
if {![string is double -strict $hz] || abs($hz/1.0e6-$mhz)>0.1} {
    error "FCLK $hz Hz differs from requested $mhz MHz. Choose an achievable frequency."
}
if {[get_property CONFIG.C_AUX_RESET_HIGH [get_bd_cells rst_pl]] != 1 || [get_property CONFIG.C_EXT_RESET_HIGH [get_bd_cells rst_pl]] != 0} {
    error "Wrong reset polarity"
}
set report [open $h/reports/block_design.txt w]
puts $report "Vivado [version -short] clock_hz=$hz"
foreach aspace [list [get_bd_addr_spaces ps7/Data] $master] {
    foreach seg [get_bd_addr_segs -of_objects $aspace] {
        puts $report "$aspace $seg [get_property OFFSET $seg] [get_property RANGE $seg]"
    }
}
foreach pin {ps7/FCLK_CLK0 ps7/M_AXI_GP0_ACLK ps7/S_AXI_HP0_ACLK v18_top_0/aclk} {
    set pin_hz [get_property CONFIG.FREQ_HZ [get_bd_pins $pin]]
    puts $report "$pin clock_hz=$pin_hz"
}
foreach p {v18_top_0/S_AXI v18_top_0/M_AXI ps7/M_AXI_GP0 ps7/S_AXI_HP0} {
    set intf [get_bd_intf_pins $p]
    puts $report "$p [get_property CONFIG.PROTOCOL $intf] [get_property CONFIG.DATA_WIDTH $intf]"
}
close $report
save_bd_design
write_bd_tcl $h/reports/design.tcl
puts "V20_BD_OK HZ=$hz"
if {$action eq "bd"} {exit 0}
generate_target all [get_files cnn_system.bd]
set wrapper [make_wrapper -files [get_files cnn_system.bd] -top]
add_files $wrapper
set_property top cnn_system_wrapper [current_fileset]
update_compile_order -fileset sources_1
set_property strategy Performance_Explore [get_runs impl_1]
launch_runs synth_1 -jobs 4
wait_on_run synth_1
if {[get_property PROGRESS [get_runs synth_1]] ne "100%"} {error "Synthesis failed"}
open_run synth_1
report_utilization -file $h/reports/synth_utilization.rpt
report_timing_summary -file $h/reports/synth_timing.rpt
close_design
# Explicit routing/report sequence; avoids incidental auto power-report jobs.
launch_runs impl_1 -to_step phys_opt_design -jobs 4
wait_on_run impl_1
set cp $h/vivado/pacc/pacc.runs/impl_1/cnn_system_wrapper_physopt.dcp
if {![file exists $cp]} {error "Physical optimization checkpoint missing"}
open_checkpoint $cp
route_design -directive Explore
set init_wns [get_property SLACK [get_timing_paths -delay_type max -max_paths 1]]
puts "BEFORE_POSTROUTE_PHYSOPT WNS=$init_wns"
if {$init_wns < 0} {
    write_checkpoint $h/bitstream/routed_before_opt.dcp
    report_timing -max_paths 20 -file $h/reports/preopt_paths.rpt
    phys_opt_design -directive AggressiveExplore
}
report_route_status -file $h/reports/route_status.rpt
write_checkpoint $h/bitstream/verified_routed.dcp
report_utilization -file $h/reports/implemented_utilization.rpt
report_timing_summary -delay_type min_max -report_unconstrained -file $h/reports/implemented_timing.rpt
report_timing -max_paths 20 -sort_by group -file $h/reports/top_paths.rpt
report_drc -file $h/reports/implemented_drc.rpt
set wns [get_property SLACK [get_timing_paths -delay_type max -max_paths 1]]
set whs [get_property SLACK [get_timing_paths -delay_type min -max_paths 1]]
foreach slack [list $wns $whs] {
    if {![string is double -strict $slack] || $slack < 0} {error "Timing not closed. WNS=$wns WHS=$whs"}
}
write_bitstream $h/bitstream/roll_surface_cnn.bit
file copy $h/vivado/pacc/pacc.gen/sources_1/bd/cnn_system/hw_handoff/cnn_system.hwh $h/bitstream/roll_surface_cnn.hwh
puts "V20_BUILD_COMPLETE HZ=$hz WNS=$wns WHS=$whs"
exit 0
