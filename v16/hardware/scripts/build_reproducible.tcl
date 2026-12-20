# V16E: registered coefficient writes and pipelined DOT operands / products. Target 100 MHz.
set h [file normalize [file join [file dirname [info script]] ..]]
set_param general.maxThreads 4
if {[info exists ::env(PYNQ_BOARD_REPO)]} {set_param board.repoPaths [list $::env(PYNQ_BOARD_REPO)]}
if {[file exists $h/vivado/pacc]} {error "Select a fresh build directory"}
foreach dir {vivado reports bitstream} {file mkdir [file join $h $dir]}
create_project pacc $h/vivado/pacc -part xc7z020clg400-1 -force
set_property board_part www.digilentinc.com:pynq-z1:part0:1.0 [current_project]
add_files [glob $h/rtl/*.v]
add_files -fileset sim_1 [glob $h/testbench/*.sv]
update_compile_order -fileset sources_1
create_bd_design cnn_system
create_bd_cell -type ip -vlnv xilinx.com:ip:processing_system7:5.5 ps7
apply_bd_automation -rule xilinx.com:bd_rule:processing_system7 -config {make_external "FIXED_IO, DDR" apply_board_preset "1" Master "Disable" Slave "Disable"} [get_bd_cells ps7]
set_property -dict [list CONFIG.PCW_USE_M_AXI_GP0 {1} CONFIG.PCW_USE_S_AXI_HP0 {1} CONFIG.PCW_S_AXI_HP0_DATA_WIDTH {64} CONFIG.PCW_FPGA0_PERIPHERAL_FREQMHZ {100.000000} CONFIG.PCW_EN_CLK0_PORT {1} CONFIG.PCW_EN_RST0_PORT {1}] [get_bd_cells ps7]
create_bd_cell -type ip -vlnv xilinx.com:ip:axi_dma:7.1 axi_dma_0
set_property -dict [list CONFIG.c_include_sg {0} CONFIG.c_sg_length_width {26} CONFIG.c_m_axi_mm2s_data_width {64} CONFIG.c_m_axi_s2mm_data_width {64} CONFIG.c_m_axis_mm2s_tdata_width {32} CONFIG.c_s_axis_s2mm_tdata_width {32} CONFIG.c_include_mm2s_dre {1} CONFIG.c_include_s2mm_dre {1} CONFIG.c_mm2s_burst_size {16} CONFIG.c_s2mm_burst_size {16}] [get_bd_cells axi_dma_0]
create_bd_cell -type module -reference cnn_top cnn_top_0
create_bd_cell -type ip -vlnv xilinx.com:ip:axi_interconnect:2.1 ctrl_interconnect
set_property -dict [list CONFIG.NUM_SI {1} CONFIG.NUM_MI {2}] [get_bd_cells ctrl_interconnect]
create_bd_cell -type ip -vlnv xilinx.com:ip:axi_interconnect:2.1 mem_interconnect
set_property -dict [list CONFIG.NUM_SI {2} CONFIG.NUM_MI {1}] [get_bd_cells mem_interconnect]
create_bd_cell -type ip -vlnv xilinx.com:ip:proc_sys_reset:5.0 rst_100m
set_property CONFIG.C_AUX_RESET_HIGH {1} [get_bd_cells rst_100m]
create_bd_cell -type ip -vlnv xilinx.com:ip:xlconstant:1.1 const_one
set_property CONFIG.CONST_VAL {1} [get_bd_cells const_one]
create_bd_cell -type ip -vlnv xilinx.com:ip:xlconstant:1.1 const_zero
set_property CONFIG.CONST_VAL {0} [get_bd_cells const_zero]
connect_bd_intf_net [get_bd_intf_pins ps7/M_AXI_GP0] [get_bd_intf_pins ctrl_interconnect/S00_AXI]
connect_bd_intf_net [get_bd_intf_pins ctrl_interconnect/M00_AXI] [get_bd_intf_pins axi_dma_0/S_AXI_LITE]
connect_bd_intf_net [get_bd_intf_pins ctrl_interconnect/M01_AXI] [get_bd_intf_pins cnn_top_0/S_AXI]
connect_bd_intf_net [get_bd_intf_pins axi_dma_0/M_AXI_MM2S] [get_bd_intf_pins mem_interconnect/S00_AXI]
connect_bd_intf_net [get_bd_intf_pins axi_dma_0/M_AXI_S2MM] [get_bd_intf_pins mem_interconnect/S01_AXI]
connect_bd_intf_net [get_bd_intf_pins mem_interconnect/M00_AXI] [get_bd_intf_pins ps7/S_AXI_HP0]
connect_bd_intf_net [get_bd_intf_pins axi_dma_0/M_AXIS_MM2S] [get_bd_intf_pins cnn_top_0/S_AXIS]
connect_bd_intf_net [get_bd_intf_pins cnn_top_0/M_AXIS] [get_bd_intf_pins axi_dma_0/S_AXIS_S2MM]
foreach pin {ps7/M_AXI_GP0_ACLK ps7/S_AXI_HP0_ACLK axi_dma_0/s_axi_lite_aclk axi_dma_0/m_axi_mm2s_aclk axi_dma_0/m_axi_s2mm_aclk cnn_top_0/aclk ctrl_interconnect/ACLK ctrl_interconnect/S00_ACLK ctrl_interconnect/M00_ACLK ctrl_interconnect/M01_ACLK mem_interconnect/ACLK mem_interconnect/S00_ACLK mem_interconnect/S01_ACLK mem_interconnect/M00_ACLK rst_100m/slowest_sync_clk} {
 connect_bd_net [get_bd_pins ps7/FCLK_CLK0] [get_bd_pins $pin]
}
connect_bd_net [get_bd_pins ps7/FCLK_RESET0_N] [get_bd_pins rst_100m/ext_reset_in]
connect_bd_net [get_bd_pins const_one/dout] [get_bd_pins rst_100m/dcm_locked]
connect_bd_net [get_bd_pins const_zero/dout] [get_bd_pins rst_100m/aux_reset_in] [get_bd_pins rst_100m/mb_debug_sys_rst]
foreach pin {axi_dma_0/axi_resetn cnn_top_0/aresetn} {connect_bd_net [get_bd_pins rst_100m/peripheral_aresetn] [get_bd_pins $pin]}
foreach pin {ctrl_interconnect/ARESETN ctrl_interconnect/S00_ARESETN ctrl_interconnect/M00_ARESETN ctrl_interconnect/M01_ARESETN mem_interconnect/ARESETN mem_interconnect/S00_ARESETN mem_interconnect/S01_ARESETN mem_interconnect/M00_ARESETN} {connect_bd_net [get_bd_pins rst_100m/interconnect_aresetn] [get_bd_pins $pin]}
assign_bd_address
validate_bd_design
if {[get_property CONFIG.C_AUX_RESET_HIGH [get_bd_cells rst_100m]] != 1} {error "Aux reset polarity invalid"}
save_bd_design
generate_target all [get_files cnn_system.bd]
make_wrapper -files [get_files cnn_system.bd] -top
add_files $h/vivado/pacc/pacc.gen/sources_1/bd/cnn_system/hdl/cnn_system_wrapper.v
set_property top cnn_system_wrapper [current_fileset]
update_compile_order -fileset sources_1
set_property strategy Performance_Explore [get_runs impl_1]
launch_runs synth_1 -jobs 4
wait_on_run synth_1
if {[get_property PROGRESS [get_runs synth_1]] ne "100%"} {error "Synthesis failed"}
open_run synth_1
report_utilization -file $h/reports/synth_utilization.rpt
report_timing_summary -file $h/reports/synth_timing.rpt
# 关闭自动route后报告阶段，显式生成报告，避免当前工具的report_power异常。
launch_runs impl_1 -to_step phys_opt_design -jobs 4
wait_on_run impl_1
close_design
set cp $h/vivado/pacc/pacc.runs/impl_1/cnn_system_wrapper_physopt.dcp
if {![file exists $cp]} {error "Physical optimization checkpoint missing"}
open_checkpoint $cp
route_design -directive Explore
write_checkpoint -force $h/bitstream/verified_routed.dcp
report_utilization -file $h/reports/implemented_utilization.rpt
report_timing_summary -delay_type min_max -report_unconstrained -file $h/reports/implemented_timing.rpt
report_timing -max_paths 20 -sort_by group -file $h/reports/top_paths.rpt
report_drc -file $h/reports/implemented_drc.rpt
set wns [get_property SLACK [get_timing_paths -delay_type max -max_paths 1]]
set whs [get_property SLACK [get_timing_paths -delay_type min -max_paths 1]]
if {$whs < 0} {error "Negative WHS $whs; refusing deployment"}
if {$wns < 0} {error "Negative WNS $wns; refusing deployment"}
write_bitstream -force $h/bitstream/roll_surface_cnn.bit
file copy -force $h/vivado/pacc/pacc.gen/sources_1/bd/cnn_system/hw_handoff/cnn_system.hwh $h/bitstream/roll_surface_cnn.hwh
puts "BUILD_COMPLETE WNS=$wns"
exit 0

