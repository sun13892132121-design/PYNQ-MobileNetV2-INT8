# 在 V24 内创建 KV260 工程。默认仅创建，不触发综合和硬件编程。
set here [file normalize [file dirname [info script]]]
set home [file normalize [file join $here ..]]
cd $home
set stage [expr {$argc ? [lindex $argv 0] : "bd"}]
if {$stage ni {bd synth build export}} {error "stage must be bd, synth, build or export"}
set requested 166.667
set use_mmcm 1
set design bd_v24
set project KV260_MobileNetV2_INT8_V24
set top kv260_mobilenet_v24_top
set part xck26-sfvc784-2LV-c
set board xilinx.com:kv260_som:part0:1.4
set report $home/reports
set deliver $home/handoff
set snap $home/src
# 同一时间只跑一个综合或实现。将综合器本身的并行度也设为 1，
# 避免 16 GiB 主机在单个 synth_1 中再创建多个综合子进程。
set_param general.maxThreads 2
set_param synth.maxThreads 1
if {[version -short] ne "2024.2"} {error "Use verified Vivado 2024.2"}
if {[llength [get_parts -quiet $part]] != 1 || [llength [get_board_parts -quiet $board]] != 1} {error "Missing K26 or KV260 SOM 1.4"}
if {[get_property PART_NAME [get_board_parts $board]] ne $part} {error "Unexpected KV260 device"}
puts "V24 CHECK_BEFORE_PROJECT: [version -short] $board -> $part"
file mkdir $report $deliver
set fh [open $snap/v18_control.v rb]
set ctrl_bytes [read $fh]
close $fh
if {[string first "32'h0024_3714" $ctrl_bytes]<0} {error "Unexpected hardware ID"}
set fh [open $snap/v18_sequencer.v rb]
set seq_bytes [read $fh]
close $fh
if {[string first "base>32'h7f700000" $seq_bytes]<0} {error "PMU guard missing"}
set hz [expr {round($requested*1000000)}]
if {[file exists $home/prj/$project.xpr]} {
    open_project $home/prj/$project.xpr
    if {[get_property TOP [get_filesets sources_1]] ne $top} {error "Unexpected project"}
    set block [get_files $design.bd]
    open_bd_design $block
    validate_bd_design
    set hz [get_property CONFIG.FREQ_HZ [get_bd_pins v24_cnn/aclk]]
    if {abs($hz/1.0e6-$requested)>0.1} {error "Clock mismatch"}
} else {
create_project $project $home/prj -part $part
set_property BOARD_PART $board [current_project]
set_property target_language Verilog [current_project]
set_property simulator_language Mixed [current_project]
add_files -norecurse [glob -directory $snap *.v *.sv]
update_compile_order -fileset sources_1
create_bd_design $design
set ps [create_bd_cell -type ip -vlnv xilinx.com:ip:zynq_ultra_ps_e:3.5 ps]
apply_bd_automation -rule xilinx.com:bd_rule:zynq_ultra_ps_e -config {apply_board_preset "1"} $ps
# PS 对外仅启用 HPM0_FPD 控制口、HP0_FPD 非一致性数据口，以及 PL0 时钟和复位；
# A53 一帧一次命令，轮询 DONE，不宣称接了外置 DMA 或中断。
set_property -dict [list \
    CONFIG.PSU__USE__M_AXI_GP0 {1} CONFIG.PSU__USE__M_AXI_GP1 {0} CONFIG.PSU__USE__M_AXI_GP2 {0} \
    CONFIG.PSU__USE__S_AXI_GP2 {1} CONFIG.PSU__MAXIGP0__DATA_WIDTH {128} CONFIG.PSU__SAXIGP2__DATA_WIDTH {128} \
    CONFIG.PSU__USE__IRQ0 {0} CONFIG.PSU__USE__IRQ1 {0} CONFIG.PSU__NUM_FABRIC_RESETS {1} \
    CONFIG.PSU__FPGA_PL0_ENABLE {1} CONFIG.PSU__FPGA_PL1_ENABLE {0} \
    CONFIG.PSU__CRL_APB__PL0_REF_CTRL__FREQMHZ {100.000000}] $ps
if {[get_property CONFIG.PSU__PRESET_APPLIED $ps] != 1 || [get_property CONFIG.PSU__DDRC__MEMORY_TYPE $ps] ne "DDR 4" || [get_property CONFIG.PSU__DDRC__BUS_WIDTH $ps] ne "64 Bit"} {error "wrong DDR4 preset"}
create_bd_cell -type module -reference v18_top v24_cnn
# 两条独立的转换路径。主口以 128 位连入 HP0，8 拍以内的有序突发。
foreach ic {ctrl_xbar hp_xbar} {
    create_bd_cell -type ip -vlnv xilinx.com:ip:axi_interconnect:2.1 $ic
    set_property -dict [list CONFIG.NUM_SI {1} CONFIG.NUM_MI {1}] [get_bd_cells $ic]
}
create_bd_cell -type ip -vlnv xilinx.com:ip:proc_sys_reset:5.0 rst_pl
set_property -dict [list CONFIG.C_AUX_RESET_HIGH {1}] [get_bd_cells rst_pl]
set constants [expr {$use_mmcm ? {0} : {0 1}}]
foreach value $constants {
    set cell [create_bd_cell -type ip -vlnv xilinx.com:ip:xlconstant:1.1 c$value]
    set_property -dict [list CONFIG.CONST_WIDTH {1} CONFIG.CONST_VAL $value] $cell
}
foreach {a b} {ps/M_AXI_HPM0_FPD ctrl_xbar/S00_AXI ctrl_xbar/M00_AXI v24_cnn/S_AXI v24_cnn/M_AXI hp_xbar/S00_AXI hp_xbar/M00_AXI ps/S_AXI_HP0_FPD} {
    connect_bd_intf_net [get_bd_intf_pins $a] [get_bd_intf_pins $b]
}
set clocks {ps/maxihpm0_fpd_aclk ps/saxihp0_fpd_aclk v24_cnn/aclk ctrl_xbar/ACLK ctrl_xbar/S00_ACLK ctrl_xbar/M00_ACLK hp_xbar/ACLK hp_xbar/S00_ACLK hp_xbar/M00_ACLK rst_pl/slowest_sync_clk}
# 上电后由板上 Linux 维持 PL0≈100 MHz。高频档使用 PL 内部 MMCM，
# 不改 PS 时钟树。所有数据通道和控制器切到同一个 clk_out1，不插入异步跨时钟桥。
connect_bd_net [get_bd_pins ps/pl_resetn0] [get_bd_pins rst_pl/ext_reset_in]
if {$use_mmcm} {
    create_bd_cell -type ip -vlnv xilinx.com:ip:clk_wiz:6.0 accel_clk
    set_property -dict [list CONFIG.PRIMITIVE {MMCM} CONFIG.PRIM_SOURCE {No_buffer} \
        CONFIG.CLKOUT1_REQUESTED_OUT_FREQ $requested CONFIG.USE_LOCKED {true} \
        CONFIG.USE_RESET {true} CONFIG.RESET_TYPE {ACTIVE_LOW}] [get_bd_cells accel_clk]
    connect_bd_net [get_bd_pins ps/pl_clk0] [get_bd_pins accel_clk/clk_in1]
    connect_bd_net [get_bd_pins ps/pl_resetn0] [get_bd_pins accel_clk/resetn]
    connect_bd_net [get_bd_pins accel_clk/locked] [get_bd_pins rst_pl/dcm_locked]
    set common_clock accel_clk/clk_out1
} else {
    connect_bd_net [get_bd_pins c1/dout] [get_bd_pins rst_pl/dcm_locked]
    set common_clock ps/pl_clk0
}
foreach p $clocks {connect_bd_net [get_bd_pins $common_clock] [get_bd_pins $p]}
connect_bd_net [get_bd_pins c0/dout] [get_bd_pins rst_pl/aux_reset_in] [get_bd_pins rst_pl/mb_debug_sys_rst]
connect_bd_net [get_bd_pins rst_pl/peripheral_aresetn] [get_bd_pins v24_cnn/aresetn]
foreach x {hp_xbar ctrl_xbar} {
    connect_bd_net [get_bd_pins rst_pl/interconnect_aresetn] [get_bd_pins $x/ARESETN]
    foreach p {S00_ARESETN M00_ARESETN} {connect_bd_net [get_bd_pins rst_pl/peripheral_aresetn] [get_bd_pins $x/$p]}
}
# 只有低 DDR 2 GiB 能映射到本版写读引擎。bit31 是片上 SRAM 的内部标签。
set ctrl [get_bd_addr_segs -of_objects [get_bd_intf_pins v24_cnn/S_AXI]]
set ddr [get_bd_addr_segs ps/SAXIGP2/HP0_DDR_LOW]
set master [get_bd_addr_spaces -of_objects [get_bd_intf_pins v24_cnn/M_AXI]]
set cpu [get_bd_addr_spaces ps/Data]
foreach x [list $ctrl $ddr $master $cpu] {if {[llength $x]!=1} {error "Expected one address object: $x"}}
assign_bd_address -target_address_space $cpu -offset 0xA0000000 -range 4K $ctrl
assign_bd_address -target_address_space $master -offset 0x00000000 -range 2G $ddr
foreach x {HP0_QSPI HP0_LPS_OCM HP0_DDR_HIGH} {
    exclude_bd_addr_seg -target_address_space $master [get_bd_addr_segs ps/SAXIGP2/$x]
}
validate_bd_design
set root_hz [get_property CONFIG.FREQ_HZ [get_bd_pins ps/pl_clk0]]
if {abs($root_hz-100.0e6)>5000} {error "Unexpected PS source clock $root_hz"}
set hz [get_property CONFIG.FREQ_HZ [get_bd_pins $common_clock]]
foreach p {ps/maxihpm0_fpd_aclk ps/saxihp0_fpd_aclk v24_cnn/aclk rst_pl/slowest_sync_clk} {
    if {[get_property CONFIG.FREQ_HZ [get_bd_pins $p]]!=$hz} {error "Clock mismatch at $p"}
}
if {![string is double -strict $hz] || abs($hz/1.0e6-$requested)>0.1} {error "Requested $requested MHz, achieved $hz Hz"}
if {[get_property CONFIG.C_EXT_RESET_HIGH [get_bd_cells rst_pl]] != 0 || [get_property CONFIG.C_AUX_RESET_HIGH [get_bd_cells rst_pl]] != 1} {error "Reset polarity"}
set fd [open $report/block_design.txt w]
puts $fd "Vivado [version -short] board=$board part=$part requested_mhz=$requested pl0_hz=$root_hz clock_source=$common_clock clock_hz=$hz"
if {$use_mmcm} {
    foreach factor {MMCM_CLKFBOUT_MULT_F MMCM_DIVCLK_DIVIDE MMCM_CLKOUT0_DIVIDE_F CLKOUT1_JITTER CLKOUT1_PHASE_ERROR} {
        puts $fd "$factor=[get_property -quiet CONFIG.$factor [get_bd_cells accel_clk]]"
    }
}
puts $fd "DDR [get_property CONFIG.PSU__DDRC__MEMORY_TYPE $ps] [get_property CONFIG.PSU__DDRC__BUS_WIDTH $ps] preset=[get_property CONFIG.PSU__PRESET_APPLIED $ps]"
foreach as [list $cpu $master] {
    foreach sg [get_bd_addr_segs -of_objects $as] {
        puts $fd "$as $sg [get_property OFFSET $sg] [get_property RANGE $sg] excluded=[get_property -quiet IS_EXCLUDED $sg]"
    }
}
foreach p $clocks {puts $fd "$p clock_hz=[get_property CONFIG.FREQ_HZ [get_bd_pins $p]]"}
foreach p {v24_cnn/S_AXI v24_cnn/M_AXI ps/M_AXI_HPM0_FPD ps/S_AXI_HP0_FPD} {
    set pin [get_bd_intf_pins $p]
    if {$p eq "v24_cnn/M_AXI" && [get_property CONFIG.DATA_WIDTH $pin]!=128} {error "Expected 128 bit AXI"}
    puts $fd "$p [get_property CONFIG.PROTOCOL $pin] data=[get_property CONFIG.DATA_WIDTH $pin] address=[get_property CONFIG.ADDR_WIDTH $pin]"
}
close $fd
save_bd_design
write_bd_tcl $report/design.tcl
puts "V24_BD_OK HZ=$hz"
set_property synth_checkpoint_mode None [get_files $design.bd]
set_property top $top [current_fileset]
update_compile_order -fileset sources_1
# 这里加入整网工作向量和记分板。硬件文件仍仅存放在 src。
add_files -norecurse -fileset sim_1 [list $home/sim/tb/ports.svh $home/sim/tb/tb_system.sv]
# 公开仓库不携带测试向量。没有向量也可创建硬件工程。
set vectors [glob -nocomplain -directory $home/sim/vectors *.hex]
if {[llength $vectors]} {
    add_files -norecurse -fileset sim_1 $vectors
    set_property file_type {Memory Initialization Files} [get_files *.hex]
} else {
    puts "V24: private test vectors absent. Full-frame simulation requires sim/vectors/*.hex."
}
set_property top tb_system [get_filesets sim_1]
set_property xsim.simulate.runtime all [get_filesets sim_1]
update_compile_order -fileset sim_1
}
if {$stage eq "bd"} {close_project; exit 0}
if {$stage ne "export"} {
generate_target all [get_files $design.bd]
set_property strategy Performance_Explore [get_runs impl_1]
set_property STEPS.ROUTE_DESIGN.ARGS.DIRECTIVE Explore [get_runs impl_1]
set_param general.maxThreads 1
puts "V24_SYNTH_LIMIT threads=[get_param synth.maxThreads] jobs=1"
launch_runs synth_1 -jobs 1
wait_on_run synth_1 -timeout 100
if {[get_property PROGRESS [get_runs synth_1]] ne "100%"} {error "Synthesis failed"}
set_param general.maxThreads 2
puts "V24_SYNTH_OK HZ=$hz"
# 16 GiB 主机上，提前 open_run 会在父进程保留部分综合网表内存。
# 实现子进程退出后再依次打开两个 DCP，综合与实现报告仍分别读取各自的网表。
if {$stage eq "build"} {
    launch_runs impl_1 -to_step route_design -jobs 1
    wait_on_run impl_1 -timeout 180
}
open_run synth_1
report_utilization -file $report/synth_utilization.rpt
report_utilization -hierarchical -file $report/synth_util_hierarchy.rpt
report_timing_summary -file $report/synth_timing.rpt
close_design
if {$stage eq "synth"} {close_project; exit 0}
}
if {[get_property PROGRESS [get_runs impl_1]] ne "100%"} {error "Implementation failed"}
open_run impl_1
if {$requested>=150} {source [file join $here post_route.tcl]}
source [file join $here verify_export.tcl]
close_project
exit 0
