# 从新路径实际打开解压后的工程，验证源文件由解压路径提供，避免无意依赖原构建目录。
# 只校验工程、接口与路径。STA 使用独立的真实 routed.dcp 或重新跑 build_v21.tcl。
if {[llength $argv] != 1} {error "Expected one extracted project root"}
set dst [file normalize [lindex $argv 0]]
set_param general.maxThreads 2
set project [file join $dst prj KV260_MobileNetV2_INT8_V21.xpr]
set design bd_kv260_mobilenet_v21
open_project $project
if {[get_property PART [current_project]] ne "xck26-sfvc784-2LV-c"} {error "Wrong part"}
if {[get_property BOARD_PART [current_project]] ne "xilinx.com:kv260_som:part0:1.4"} {error "Wrong board"}
if {[get_property TOP [current_fileset]] ne "kv260_mobilenet_v21_top"} {error "Wrong top"}
set sources [glob -directory [file join $dst src] *.v]
if {[llength $sources]!=15} {error "Missing one or more RTL sources"}
foreach f $sources {
    set ref [get_files -quiet -of_objects [current_fileset] *[file tail $f]]
    if {[llength $ref]!=1} {error "Ambiguous source $f"}
    if {![string equal -nocase [file normalize $ref] [file normalize $f]]} {error "External source $ref"}
}
open_bd_design [get_files $design.bd]
validate_bd_design
set hz [get_property CONFIG.FREQ_HZ [get_bd_pins ps/pl_clk0]]
# 加速档只有 PL 内部 MMCM 改变频率。实际算法工作频率取计算核 ACLK。
set accel_hz [get_property CONFIG.FREQ_HZ [get_bd_pins v21_cnn/aclk]]
foreach target {ps/maxihpm0_fpd_aclk ps/saxihp0_fpd_aclk rst_pl/slowest_sync_clk} {
    if {[get_property CONFIG.FREQ_HZ [get_bd_pins $target]] != $accel_hz} {
        error "Unexpected AXI clock $target"
    }
}
if {abs($hz-100000000)>10000} {error "Unexpected PL0 clock"}
puts "V21_PORTABLE_OK accel_hz=$accel_hz board=[get_property BOARD_PART [current_project]] clock=$hz sources=[llength $sources] root=$dst"
close_project
exit 0
