"""V21 的 XSim 2024.2 回归。只读 V20 参考，向全新的短路径复制仿真快照。

整帧检查使用内部冻结输入和逐拍向量，不对外分发。--suite units 无须任何真实参数。
输入命令和结果均记录在新工作目录中。只用 Python 3.9 及以上版本的标准库。
"""
from pathlib import Path
import argparse
import csv
import hashlib
import json
import os
import re
import shutil
import subprocess
import time

SIM = Path(__file__).resolve().parents[1]
RTL = SIM.parent / '08_V21_RTL' / 'rtl'
NUM = dict(TX=1961051, RX=1162004, SCORES=20, BOOT=362784, NODES=48, DDR_READ=1584475, DDR_WRITE=856084)
HASHES = json.loads((SIM/'reference_v20_p125.json').read_text(encoding='utf-8-sig'))


def require(cond, msg):
    if not cond:
        raise RuntimeError(msg)


def sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


# 以独立测试预期核对 0x30，防止不同工程共用位流时误判。
PROFILE={
    'h100':(0x00211113,100), 'h125':(0x00212113,125), 'h150':(0x00213113,150),
    'h166':(0x00214113,166.667), 'h200':(0x00215113,200),
    'u768':(0x00216113,100),'u1344':(0x00217113,100),
    'u1344_125':(0x00218113,125),'u1344_150':(0x00219113,150),
    'b8':(0x00210813,100),'b8_125':(0x00211813,125),'b8_150':(0x00212813,150),
    'b16':(0x00210A13,100),'b16_125':(0x00211A13,125),'b16_150':(0x00212A13,150),
    'r16':(0x00210B13,100),
    'r16_125':(0x00211B13,125),
    'r16_150':(0x00212B13,150),
    'r16_166':(0x00213B13,166.667),
    'p16':(0x00210C13,100),
    'p16_125':(0x00211C13,125),
    'p16_150':(0x00212C13,150),
    'p16_166':(0x00213C13,166.667),
    'm16':(0x00210D13,100),
    'm16_125':(0x00211D13,125),
    'm16_150':(0x00212D13,150),
    'm16_166':(0x00213D13,166.667),
    'k16':(0x00210E13,100),
    'k16_125':(0x00211E13,125),
    'k16_150':(0x00212E13,150),
    'k16_166':(0x00213E13,166.667),
    'a16':(0x00210F13,100),
    'a16_125':(0x00211F13,125),
    'a16_150':(0x00212F13,150),
    'a16_166':(0x00213F13,166.667),
    'd16':(0x00210413,100),
    'd16_125':(0x00211413,125),
    'd16_150':(0x00212413,150),
    'd16_166':(0x00213413,166.667),
    'f16':(0x00210513,100),
    'f16_125':(0x00211513,125),
    'f16_150':(0x00212513,150),
    'f16_166':(0x00213513,166.667),
    's16':(0x00210613,100),
    's16_125':(0x00211613,125),
    's16_150':(0x00212613,150),
    's16_166':(0x00213613,166.667),
    'w16':(0x00210713,100),
    't16':(0x00210913,100),
    'w16_125':(0x00211713,125),
    't16_125':(0x00211913,125),
    'w16_150':(0x00212713,150),
    't16_150':(0x00212913,150),
    'w16_166':(0x00213713,166.667),
    't16_166':(0x00213913,166.667),
}
# 两个 URAM 方案由冻结的 V20 调度表生成。以下值逐个通过字节级读写覆盖检查。
LOCAL={
    'u768':('3644dec4b9a66ff03f65015fd66fd719af5c96ba360e0afba104e334bb23eebf',3429740,524368),
    'u1344':('384f001b1aa29e008b94bb669e607633df8052588ea2d88bd3b61347f1249a36',2888940,80),
}


for variant in PROFILE:
    if variant.startswith(('b8','b16','u1344','r16','p16','m16','k16','a16','d16','f16','s16','w16','t16')):
        LOCAL[variant]=LOCAL['u1344']


def check_dual_test(path,body,profile):
    """D16 只改测试副本。按原 RX 顺序分别核对低、高字，绝不按 64 位忽略尾部。"""
    if path.name=='tb_uram.sv':
        # 在同一个测试里覆盖双字写入、奇数偏移读、指令边界和存储末端。
        body=body.replace('module tb_uram;', 'module tb_uram;\n    reg w_pair=0; reg [31:0] w_hi=0;')
        body=body.replace('    task automatic consume(','''    task automatic fill_pair(input integer a,input integer n);
        integer i;
        begin
            @(negedge clk);w_index=a;w_words=n;w_start=1;w_pair=1;
            @(negedge clk);w_start=0;
            for(i=0;i<n;i=i+2) begin
                w_valid=0;
                while((cycles%31)<5) begin
                    @(negedge clk);
                    if(w_done!==0)$fatal(1,"premature write during gap");
                end
                w_data=word(a+i);
                w_hi=word(a+i+1);
                w_valid=1;
                if(!w_ready)$fatal(1,"missed pair ready");
                @(negedge clk);
                if(w_done!==(i+2==n))$fatal(1,"bad pair done");
            end
            w_valid=0;w_pair=0;
            write_total=write_total+n;
        end
    endtask

    task automatic consume(''')
        body=body.replace('        if(stalls==0', '''        // 跨多段 32 KiB URAM 并让读取与另一处写入同时进行。
        fill_pair(0,65534);
        fork
            consume(1,65533,0);
            fill_pair(depth-32770,32770);
        join
        consume(0,2,0);
        consume(depth-32770,32770,0);
        consume(depth-3,3,0);
        if(write_total!=127255)$fatal(1,"pair coverage");
        $display("V21_URAM_DOUBLE beats=49152");
        if(stalls==0''')
        require('V21_URAM_DOUBLE' in body and 'task automatic fill_pair' in body,'missing D16 URAM checks')
        return body
    if path.name!='tb_system.sv':
        return body
    signal='dut.u_seq.u_engine.m_pair'
    body=body.replace('    integer count=0,ntx=', '''    integer dual_packets=0, dual_beats=0;
    integer count=0,ntx=''')
    body=body.replace('dut.u_seq.u_engine.m_last!==(re[irx]==nrx+1)',
                      f'dut.u_seq.u_engine.m_last!==(re[irx]==nrx+({signal} ? 2 : 1))')
    body=body.replace('            nrx=nrx+1;', '''            if(dut.u_seq.u_engine.m_pair===1)begin
                if(nrx+1>=N_RX || nrx+2>re[irx] || dut.u_seq.u_engine.m_hi!==rx[nrx+1])begin
                    $display("RX high pkt=%0d word=%0d got=%h expect=%h",irx,nrx+1,dut.u_seq.u_engine.m_hi,rx[nrx+1]);
                    fail("RX high word");
                end
                dual_beats=dual_beats+1;
                if(dut.u_seq.u_engine.m_last)dual_packets=dual_packets+1;
                nrx=nrx+2;
            end else if(dut.u_seq.u_engine.m_pair===0)nrx=nrx+1;
            else fail("RX unknown width");''')
    body=body.replace('        if(ntx!=N_TX || nrx!=N_RX', '''        $display("V21_DUAL packets=%0d beats=%0d",dual_packets,dual_beats);
        if(dual_packets!=298 || dual_beats!=335616)fail("D16 pair coverage");
        if(ntx!=N_TX || nrx!=N_RX''')
    if profile.startswith(('s16','w16','t16')):
        body=body.replace('dual_packets!=298 || dual_beats!=335616','dual_packets!=306 || dual_beats!=401152')
        require('dual_packets!=306 || dual_beats!=401152' in body,'S16 first DW coverage')
    for marker in ('dual_beats=0;', 'RX high word', 'D16 pair coverage',f'nrx+({signal} ? 2 : 1)'):
        require(body.count(marker)==1,'Missing RX check '+marker)
    return body


def check_four_test(path,body):
    """W16 只改变激活传入宽度，逐字核对四路顺序和跨包边界。"""
    def sub(old,new):
        nonlocal body
        require(body.count(old)==1,'W16 test adapter anchor: '+old[:72])
        body=body.replace(old,new)
    if path.name=='tb_uram.sv':
        sub('module tb_uram;', 'module tb_uram;\n    wire r_wide=0; wire r_four; wire [63:0] r_upper;')
        sub('if(r_pair!==two)', 'if(r_four!==0) $fatal(1,"unexpected W16 marker");\n                    if(r_pair!==two)')
    if path.name in ('tb_stream.sv','tb_residual.sv'):
        sub('cnn_axis_wrapper dut(', "cnn_axis_wrapper dut(\n        .s_four(1'b0),.s_upper(64'b0),")
    if path.name=='tb_system.sv':
        sub('    integer dual_packets=0,', '''    integer four_packets=0,four_beats=0,previous_four=-1;
    integer dual_packets=0,''')
        sub('te[itx]==ntx+(dut.u_seq.use_pair?2:1)','te[itx]==ntx+(dut.u_seq.slot_four?4:dut.u_seq.use_pair?2:1)')
        sub('            if(dut.u_seq.use_pair)begin', '''            if(dut.u_seq.slot_four===1)begin
                if(!dut.u_seq.use_pair || ntx+3>=te[itx] || dut.u_seq.u_engine.s_hi!==tx[ntx+1] ||
                    dut.u_seq.u_engine.s_upper!=={tx[ntx+3],tx[ntx+2]}) fail("W16 extra TX lanes");
                if(!dut.u_seq.u_engine.wide || dut.u_seq.u_engine.state!=3)
                    fail("W16 transfer outside ACT");
                if(previous_four!=itx) four_packets=four_packets+1;
                previous_four=itx;
                four_beats=four_beats+1;
                ntx=ntx+3;
            end else if(dut.u_seq.slot_four!==0)fail("W16 unknown transfer width");
            else if(dut.u_seq.use_pair)begin''')
        sub('        $display("V21_DUAL packets=', '''        $display("V21_FOUR packets=%0d beats=%0d",four_packets,four_beats);
        if(four_packets!=53 || four_beats!=235136)fail("W16 ACT coverage");
        $display("V21_DUAL packets=''')
    return body


def prepare(work, rtl, benches, v20,diag,profile):
    """从 RTL 声明构造 testbench 的信号清单，避免接口变化造成悬空输入。"""
    sources = [rtl/name for name in sorted(HASHES) if name.endswith('.v')]
    if diag:
        override=RTL.parent/'diagnostic/rtl'
        sources=[override/f.name if (override/f.name).is_file() else f for f in sources]
    tests = [SIM/'tb'/(name+'.sv') for name in benches]
    selected = sources + tests
    if v20:
        selected += [v20/'experiments/b/out_b/sim'/name for name in sorted(HASHES) if name.endswith('.hex')]
    hashes = {}
    for f in selected:
        shutil.copyfile(f, work/f.name)
        hashes[f.name] = sha(work/f.name)
        if f.suffix == '.hex' or f.name == 'v18_plan.v':
            expected=LOCAL[profile][0] if profile in LOCAL and f.name=='v18_plan.v' else HASHES[f.name]
            require(expected==hashes[f.name], 'Frozen vector or ROM digest mismatch: '+f.name)
    if diag:
        # 诊断与正式版只共享总线记分板，诊断版的整帧测试将 ID 期望改成独立值。
        baseline=(SIM/'tb/tb_system.sv').read_text(encoding='utf-8-sig')
        if 'tb_diag' in benches:
            shared=baseline.split("module tb_system;",1)[1].split("    // The sequencer changes",1)[0]
            shared+=baseline[baseline.index('    task automatic wr'):].split("    initial begin",1)[0]
            (work/'diag_bus.svh').write_text(shared,encoding='utf-8')
            hashes['diag_bus.svh']=sha(work/'diag_bus.svh')
            import sys
            sys.path.insert(0,str(RTL.parent/'diagnostic'))
            from make_vectors import generate, replay_layout, LAYERS
            summary=generate(v20,None)
            frozen=v20/'experiments/b/out_b'
            rx=(frozen/'sim/rx.bin').read_bytes()
            packets=json.loads((frozen/'results/schedule.json').read_bytes())['packets']
            with (work/'layers.hex').open('w',encoding='ascii',newline='\n') as f:
                for layer in LAYERS:
                    region=replay_layout(rx,packets,*layer[2:])
                    for i in range(0,len(region),4):
                        f.write(region[i:i+4][::-1].hex()+'\n')
            hashes['layers.hex']=sha(work/'layers.hex')
        else:
            (work/'tb_system.sv').write_text(baseline.replace("32'h00211113","32'h0021e113"),encoding='utf-8')
            hashes['tb_system.sv']=sha(work/'tb_system.sv')
    top = (work/'v18_top.v').read_text(encoding='utf-8-sig')
    source = (work/'v18_sequencer.v').read_text(encoding='utf-8-sig')
    tag = re.search(r"error_code\s*<=\s*\{\s*8'h([0-9a-fA-F]{2})\s*,", source)
    require(tag, 'Missing error code tag')
    vals = dict(NUM, FAULT_TAG=int(tag[1],16))
    if profile in LOCAL:
        _,read_bytes,write_bytes=LOCAL[profile]
        vals.update(DDR_READ=read_bytes//4,DDR_WRITE=write_bytes//4)
    if profile!='h100':
        # 仅替换测试副本中的 ID、时钟周期和派生自流量布局的检查值，原始参考数据只读。
        regid,mhz=PROFILE[profile]
        for f in tests:
            path=work/f.name
            body=path.read_text(encoding='utf8')
            if profile.startswith(('d16','f16','s16','w16','t16')):
                body=check_dual_test(path,body,profile)
            if profile.startswith(('w16','t16')):
                body=check_four_test(path,body)
            if f.name=='tb_inputs.sv' and profile.startswith(('a16','d16','f16','s16','w16','t16')):
                body=body.replace('module tb_inputs;', 'module tb_inputs;\n    wire re_b=0; wire [14:0] ra_b=0; wire [31:0] dout_b;')
            if f.name=='tb_inputs.sv' and profile.startswith('t16'):
                body=body.replace('module tb_inputs;', 'module tb_inputs;\n    wire swap_write_bit=0;')
            if f.name=='tb_ports.sv' and profile.startswith('t16'):
                require(body.count('.wa(wa),')==1,'T16 port bench hook')
                body=body.replace('.wa(wa),',".wa(wa),.swap_write_bit(1'b0),")
            if f.name in ('tb_stream.sv','tb_pair.sv','tb_residual.sv','tb_scatter.sv','tb_ports.sv','tb_wide.sv','tb_width_guard.sv','tb_split_address.sv'):
                body=body.replace("always #5 clk","always #%.3f clk"%(500.0/mhz))
            if f.name in ('tb_system.sv','tb_control.sv','tb_guard.sv'):
                body=body.replace("32'h00211113","32'h%08x"%regid)
                body=body.replace("always #5 aclk","always #%.3f aclk"%(500.0/mhz))
            if profile in LOCAL and profile!='u768':
                if f.name=='tb_system.sv':
                    # 稳态帧从清零完成后计时，空闲态最初的 67,600 拍由单元测试单独核对。
                    body=body.replace('        allowed=1;', '        wait(dut.u_seq.ram_initialized===1);\n        allowed=1;')
                    body=body.replace('            if(wa[w&15]<','            if(wa[w&15]>=\'h300000/8) fail("unexpected activation write");\n            if(wa[w&15]<')
                    body=body.replace('            ra[ar&15]=','            if(m_axi_araddr>=BASE+32\'h300000) fail("unexpected activation read");\n            ra[ar&15]=')
                if f.name=='tb_fault.sv':
                    # U1344 首个 DDR 写发生在第 387 包。写故障必须保留前 386 次提交。
                    body=body.replace("tb.rd('h14,0)","tb.rd('h14,inject_b ? 386 : 0)")
                    body=body.replace("repeat(350000)","repeat(7000000)")
                    body=body.replace("packets=0 cleared","packets=%0d cleared").replace("inject_b,fault,tb.ar","inject_b,fault,inject_b ? 386 : 0,tb.ar")
                if f.name=='tb_guard.sv':
                    body=body.replace('#150000;','#1500000;')
            path.write_bytes(body.encode())
            hashes[f.name]=sha(path)
    ports = []
    for line in top.splitlines():
        m = re.match(r'\s*(input|output)\s+wire\s+(\[[0-9:]+\]\s*)?(\w+)[, ]*$', line)
        if m:
            ports.append(('reg ' if m[1]=='input' else 'wire ') + (m[2] or '') + m[3] +
                         ('=0' if m[1]=='input' else '') + ';')
    require(len(ports) >= 48, 'Expected both AXI interfaces')
    defs = [chr(96)+'define V21_DUT v18_top']
    (work/'ports.svh').write_text('\n'.join(defs+ports+[
        'localparam integer N_'+k+'='+str(v)+';' for k,v in vals.items()])+'\n', encoding='ascii')
    hashes['ports.svh'] = sha(work/'ports.svh')
    return [f.name for f in sources], [f.name for f in tests], hashes


def fields(text):
    return {k:int(v) for k,v in re.findall(r'(\w+)=(\d+)(?: |$)', text)}


def select_duplex(work, hashes, profile):
    """保留原 stride=2 对照。单独扩大到全部双字 PW、融合 DW 和末包的压力测试。"""
    path=work/'tb_stream.sv'
    body=path.read_text(encoding='utf8')
    def substitute(old,new):
        nonlocal body
        require(body.count(old)==1,'tb_stream hook changed: '+old[:36])
        body=body.replace(old,new)
    substitute("    wire [3:0] keep;", """    wire [3:0] keep;
    wire [31:0] hi_word;
    wire send_pair;
    reg expect_pair;
    integer double_outputs=0, pair_stalls=0, pair_pkts=0;""")
    substitute(".m_data(out_data),", ".m_hi(hi_word), .m_pair(send_pair), .m_data(out_data),")
    substitute("reg [36:0] saved;", "reg [69:0] saved;")
    substitute("{out_valid, keep, out_last, out_data}", "{out_valid, send_pair, hi_word, keep, out_last, out_data}")
    substitute("saved = {keep, out_last, out_data};", """saved = {send_pair, hi_word, keep, out_last, out_data};
                    if(send_pair) pair_stalls=pair_stalls+1;""")
    substitute("""            if (tx[it+1] !== (n==386 ? 32'd5 : 32'd12)) fail("opcode");
            if (n!=386 && tx[it+13][0]!==1'b1) fail("stride");""", """            expect_pair = (tx[it+1]==10 || (tx[it+1]==12 && !tx[it+13][0]));
            if(expect_pair) pair_pkts=pair_pkts+1;""")
    substitute('1900000','7800000')
    substitute("out_last!==(ir+1 == re[n])","out_last!==(ir+(expect_pair ? 2:1) == re[n])")
    substitute('                    ir = ir + 1;', """                    if(send_pair!==expect_pair)fail("beat width");
                    if(send_pair)begin
                        if(ir+1>=re[n] || hi_word!==rx[ir+1])fail("high half");
                        double_outputs=double_outputs+1;
                    end
                    ir=ir+(expect_pair ? 2:1);""")
    start=body.index("        // 每组从首次加载")
    end=body.index("        if (trace_rows",start)
    body=body[:start]+"""        // n=32..385 中全部 opcode 10、12，保持复用组顺序。最后执行分类器。
        for(integer i=32; i<386; i=i+1) begin
            if (tx[te[i-1]+1]==10 || tx[te[i-1]+1]==12) one(i);
        end
        one(386);
        if (pair_pkts!=298 || double_outputs!=335616 || !pair_stalls) fail("dual totals");
        $display("V21_DUPLEX double_pkts=%0d double_beats=%0d double_stalls=%0d",
            pair_pkts,double_outputs,pair_stalls);
"""+body[end:]
    substitute("done_count!=45 || total_out!=156692", "done_count!=343 || total_out!=827924 || total_in!=1595556")
    if profile.startswith(('s16','w16','t16')):
        # 额外 8 包使用已填好零边框的 130×130 输入，输出总计 131,072 字。
        substitute('expect_pair = (tx[it+1]==10','expect_pair = (tx[it+1]==9 || tx[it+1]==10')
        substitute('for(integer i=32; i<386;', 'for(integer i=24; i<386;')
        substitute('if (tx[te[i-1]+1]==10','if (tx[te[i-1]+1]==9 || tx[te[i-1]+1]==10')
        substitute('pair_pkts!=298 || double_outputs!=335616','pair_pkts!=306 || double_outputs!=401152')
        substitute('done_count!=343 || total_out!=827924 || total_in!=1595556',
                   'done_count!=351 || total_out!=958996 || total_in!=1731052')
    path.write_bytes(body.encode())
    hashes[path.name]=sha(path)


def observe_filters(work,hashes,profile):
    """只向测试台插入被动探针。严禁修改被测 RTL 或在当前配置无法匹配时静默跳过。"""
    require(profile.startswith(('a16','d16','f16','s16','w16','t16')), 'filter monitor requires sixteen banks')
    path=work/'tb_system.sv'
    data=path.read_text('utf-8')
    probe=(SIM/'tb'/'observe_filters.sv').read_text('utf-8')
    marker='        $display("OVERLAP rd9_and_load='
    require(data.count(marker)==1 and data.count('endmodule')==1, 'unexpected system bench layout')
    footer='''        $display("V21_FILTER writes=%0d read_cycles=%0d overlap_cycles=%0d overlap_ports=%0d covered=%04h collisions=0",filter_writes,filter_rd9,filter_active,filter_same_cycle,filter_coverage);
        if(filter_writes!=570144 || !filter_rd9 || !filter_active || filter_coverage!==16'hffff)fail("filter RAM coverage");
'''
    slot='    task automatic wr('
    require(data.count(slot)==1,'missing observer insertion point')
    data=data.replace(marker,footer+marker).replace(slot,'`define V21_MONITOR_FILTERS\n'+probe+'\n`undef V21_MONITOR_FILTERS\n'+slot)
    path.write_bytes(data.encode('utf-8'))
    hashes[path.name]=sha(path)


def filter_result(log):
    pattern=r'^V21_FILTER writes=(\d+) read_cycles=(\d+) overlap_cycles=(\d+) overlap_ports=(\d+) covered=ffff collisions=0'
    matches=re.findall(pattern,log,re.M|re.I)
    require(len(matches)==1,'filter probe verdict')
    words,reads,overlap,ports=map(int,matches[0])
    require(words==570144 and 0<overlap<=reads and overlap<=ports<=min(words,2*overlap),'filter counters')
    return dict(writes=words,read_cycles=reads,overlap_cycles=overlap,overlap_ports=ports,covered_banks=16,collisions=0)


def select_service(work, hashes, service):
    """只改变 AXI 从设备允许下一次服务的概率，保持所有已经 VALID 的请求与响应。"""
    if service == 'standard':
        return
    # 仿真副本采用与 V20 P125 压力扫描相同的伪随机推进方式。
    # 每 128 拍的前 16 拍暂停，原 3 位非零判断改成 1 位非零判断。
    # hold_r 与 hold_b 仍有更高优先级，已发送但未握手的数据不会随条件波动。
    path = work / 'tb_system.sv'
    tb = path.read_text(encoding='utf-8')
    for k in range(0, 15, 3):
        marker = f'|rnd[{k+2}:{k}]'
        require(tb.count(marker) == 1, 'Missing service selector ' + marker)
        condition = "1'b1" if service == 'open' else f"(rnd[{k}] && count[6:0] >= 16)"
        tb = tb.replace(marker, condition)
    path.write_bytes(tb.encode('utf-8'))
    hashes[path.name] = sha(path)


def frame_results(work, events, v20, profile, service):
    # 逐节点的计数是累计值。差分后可定位时间和总线往返开销最大的节点。
    nodes = [fields(s) for s in events if s.startswith('NODE ')]
    scores = [s for s in events if s.startswith('SCORE ')]
    require([n['index'] for n in nodes] == list(range(NUM['NODES'])), 'Missing node events')
    require(len(scores)==20 and all(re.fullmatch(r'SCORE word='+str(i)+r' val=([0-9a-fA-F]{8}) expected=\1',s)
                                    for i,s in enumerate(scores)), 'Incomplete score/argmax checks')
    with (work/'node_deltas.csv').open('w', newline='', encoding='ascii') as f:
        writer = csv.DictWriter(f, fieldnames=list(nodes[0]))
        writer.writeheader()
        prev = {}
        for n in nodes:
            row = {k:val-prev.get(k,0) if k!='index' else val for k,val in n.items()}
            writer.writerow(row)
            prev = n
    private_ref = v20/'sim/system/p/summary.json'
    ref = json.loads(private_ref.read_text(encoding='utf-8-sig'))
    require(ref['passed'] and all(ref['source_sha256'][k]==v for k,v in HASHES.items()), 'Unmatched V20 P125 baseline')
    if service != 'standard':
        baseline = private_ref
        private_ref = v20/'results/axi_sweep'/service/'summary.json'
        ref = json.loads(private_ref.read_text(encoding='utf-8-sig'))
        require(ref['passed'] and ref['original_sha256'] == sha(baseline), 'Mismatched sweep data')
        require(all(ref['source_sha256'][k] == v for k, v in HASHES.items() if k != 'tb_system.sv'),
                'Only TB service opportunities may change')
    normalized = [s.replace('PASS V21_SYSTEM', 'PASS V20_SYSTEM') for s in events]
    reference = ref['events']
    # 不只验分数；计数、背压、包边界和最后一次响应都对照 V20 实验记录。
    if profile in LOCAL:
        # 改变 SRAM 分配后，周期与 AXI 访问自然变化。核对所有节点的包数、输入输出字数、
        # 每包数据（testbench 逐项匹配）和最后 20 字。独立验证 DDR 计数，不豁免混写。
        def semantic_view(lines):
            result=[s for s in lines if s.startswith(('SCORE ','PASS '))]
            for item in lines:
                if item.startswith('NODE '):
                    item=fields(item)
                    result.append(tuple(item[k] for k in ('index','packets','tx','rx')))
            return result
        normalized=semantic_view(normalized)
        reference=semantic_view(reference)
        counters=fields(next(s for s in events if s.startswith('COUNTERS ')))
        _,ddr_r,ddr_w=LOCAL[profile]
        require(4*counters['read_words']==ddr_r and 4*counters['write_words']==ddr_w,'unexpected DDR counts')
    if normalized != reference:
        diff = next((i for i,(s,t) in enumerate(zip(normalized,reference)) if s!=t), min(len(normalized),len(reference)))
        raise RuntimeError('Behavior changed versus V20 P125, first differing event: '+str(diff))
    return dict(reference_summary_sha256=sha(private_ref), matched_events=len(normalized), event_scope=('semantic' if profile in LOCAL else 'exact'), matched_score_and_index_words=len(scores),
                counters=fields(next(s for s in events if s.startswith('COUNTERS '))),
                traffic=fields(next(s for s in events if s.startswith('TRAFFIC '))),
                overlap=fields(next(s for s in events if s.startswith('OVERLAP '))),
                node_count=len(nodes), node_deltas_sha256=sha(work/'node_deltas.csv'))


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('--work', type=Path, required=True)
    p.add_argument('--v20', type=Path)
    p.add_argument('--bin', type=Path, help='Vivado 2024.2 bin directory. Default: PATH')
    p.add_argument('--rtl', type=Path)
    p.add_argument('--observe-filters',action='store_true',help='Check same-address collisions on all sixteen filter memories')
    p.add_argument('--service', choices=('standard','open','busy'), default='standard')
    p.add_argument('--profile', choices=tuple(PROFILE),default='h100')
    p.add_argument('--suite', choices=('frame','faults','system','units','diag','diag-full','uram','transport','stream','pair','residual','scatter','duplex'), default='system')
    a = p.parse_args()
    require(a.service == 'standard' or a.suite == 'frame', '--service open/busy applies to --suite frame')
    scope = 'V21 module RTL in XSim, not routed netlist or a physical KV260'
    diagnostic=a.suite in ('diag','diag-full')
    full = a.suite in ('frame','system','diag-full')
    faults = a.suite in ('faults','system')
    require(a.profile=='h100' or not diagnostic,'Use default profile for diagnostics')
    require(a.suite!='uram' or a.profile in LOCAL,'--suite uram requires a URAM profile')
    if a.rtl is None:
        require(a.profile in ('h100','u768','u1344','b8','b16','r16','p16','m16','k16','a16','d16','f16','s16','w16','t16'),'Provide --rtl from the selected build')
        folder='banks' if a.profile.startswith('b') else ('tuned' if a.profile.startswith(('p','r','m','k','a','d','f','s','w','t')) else 'uram')
        a.rtl=RTL.parent/folder/a.profile/'rtl' if a.profile in LOCAL else RTL
    require(a.suite in ('units','uram','transport','pair','residual','scatter') or a.v20, 'Provide --v20 pointing at the read-only V20 root')
    work = a.work.resolve()
    require(len(str(work))<65 and str(work).isascii() and ' ' not in str(work), 'Use a short path without spaces')
    work.mkdir(parents=True, exist_ok=False)
    tools = {}
    for name in ('xvlog','xelab','xsim'):
        exe=name+('.bat' if os.name=='nt' else '')
        tools[name]=str(a.bin.resolve()/exe) if a.bin else shutil.which(exe)
        require(tools[name] and Path(tools[name]).is_file(),'Missing '+name)
    benches = ['tb_system'] + (['tb_fault'] if faults else []) if full or faults else ['tb_control','tb_mac2','tb_inputs','tb_guard']
    if a.suite=='units' and a.profile.startswith(('s16','w16','t16')):
        benches.append('tb_ports')
    if a.suite=='diag':
        benches=['tb_diag']
    if a.suite=='duplex':
        require(a.profile.startswith(('d16','f16','s16','w16','t16')),'duplex test requires D16')
        benches=['tb_stream']
    if a.suite=='scatter':
        require(a.profile.startswith(('d16','f16','s16','w16','t16')), 'scatter test requires the dual-write RTL')
    if a.suite=='residual':
        require(a.profile.startswith(('a16','d16','f16','s16','w16','t16')), 'residual test requires the dual-branch RTL')
    if a.suite=='pair':
        require(a.profile.startswith(('k16','a16','d16','f16','s16','w16','t16')), 'pair test requires packed K16 RTL')
    if a.suite=='stream':
        require(a.profile.startswith(('p16','m16','k16','a16','d16','f16','s16','w16','t16')), 'stream test requires the dual-pixel RTL')
    if a.suite in ('uram','transport','stream','pair','residual','scatter'):
        benches=['tb_'+a.suite]
    if a.profile.startswith(('w16','t16')) and a.suite=='uram':
        benches.append('tb_wide')
    if a.profile.startswith(('w16','t16')) and a.suite=='units':
        benches.append('tb_width_guard')
    if a.profile.startswith('t16') and a.suite=='units':
        benches.append('tb_split_address')
    files,tb,hashes = prepare(work, a.rtl, benches, a.v20 if a.suite not in ('units','uram','transport','pair','residual','scatter') else None,diagnostic,a.profile)
    if a.suite=='duplex':
        select_duplex(work, hashes, a.profile)
    select_service(work, hashes, a.service)
    if a.observe_filters:
        require(a.suite=='frame','--observe-filters requires --suite frame')
        observe_filters(work,hashes,a.profile)
    result = dict(scope=scope, service=a.service, suite=a.suite, profile='hdiag100' if diagnostic else a.profile, passed=False, source_sha256=hashes, commands=[], tests={})
    def save():
        (work/'result.json').write_text(json.dumps(result, indent=2)+'\n', encoding='utf-8')
    def execute(label, cmd, *args):
        path=work/(label+'.log')
        result['commands'].append([cmd]+list(args))
        save()
        print('Running',label,flush=True)
        t=time.monotonic()
        with path.open('wb') as fp:
            rc=subprocess.run([tools[cmd],*args], cwd=work, stdout=fp,stderr=subprocess.STDOUT,
                              timeout=10800 if cmd=='xsim' else 900,check=False).returncode
        log=path.read_text(encoding='utf-8', errors='replace')
        require(rc==0 and not re.search(r'(?im)^(?:ERROR:|FATAL:|FAIL )',log),
                'Failure in '+str(path)+'\n'+log[-1800:])
        print('Finished',label,round(time.monotonic()-t,1),'s',flush=True)
        return log
    def run(name, bench, marker, *plus):
        snapshot=bench+'_sim'
        if bench not in built:
            execute(bench+'_elab','xelab',bench,'-s',snapshot,'-mt','2','-L','xpm')
            built.add(bench)
        args = [item for arg in plus for item in ('-testplusarg',arg)]
        log=execute(name,'xsim',snapshot,*args,'-runall')
        events=[s.strip() for s in log.splitlines() if re.match(r'^(PROGRESS|NODE|SCORE|COUNTERS|TRAFFIC|OVERLAP|PASS) ',s)]
        require(events and events[-1].startswith(marker), 'No PASS marker for '+name+'\n'+log[-1000:])
        print(events[-1],flush=True)
        record=dict(verdict=events[-1],log_sha256=sha(work/(name+'.log')))
        if name=='frame':
            if a.profile.startswith(('s16','w16','t16')):
                require('V21_DUAL packets=306 beats=401152' in log, 'S16 dual coverage')
                record.update(dual_packets=306,dual_beats=401152)
                if a.profile.startswith(('w16','t16')):
                    require('V21_FOUR packets=53 beats=235136' in log, 'W16 word coverage')
                    record.update(quad_packets=53,quad_beats=235136,quad_words=940544)
            elif a.profile.startswith(('d16','f16')):
                require('V21_DUAL packets=298 beats=335616' in log, 'D16 dual coverage')
                record.update(dual_packets=298,dual_beats=335616)
            record.update(frame_results(work, events, a.v20, a.profile, a.service))
            if a.observe_filters:
                record['filter_ports']=filter_result(log)
        result['tests'][name]=record
        save()
    built=set()
    execute('compile_rtl','xvlog',*files)
    execute('compile_tb','xvlog','-sv',*tb)
    if full:
        run('frame','tb_system','PASS V21_SYSTEM 387 packets TX=1961051 RX=1162004 output_bytes=80')
    if faults:
        run('read_error','tb_fault','PASS V21_FAULT bresp=0 ','FAULT')
        run('write_error','tb_fault','PASS V21_FAULT bresp=1 ','FAULT','BRESP')
    if a.suite=='diag':
        run('diagnostic','tb_diag','PASS V21_DIAG bytes=1327232 copy_words=4097 layer_packets=36 ')
    if a.suite in ('units','uram','transport','stream','pair','residual','scatter','duplex'):
        for bench in benches:
            run(bench,bench,'PASS V21_'+bench[3:].upper()+' ')
    result['passed']=True
    save()
    print('PASS suite '+a.suite, flush=True)


if __name__=='__main__':
    main()
