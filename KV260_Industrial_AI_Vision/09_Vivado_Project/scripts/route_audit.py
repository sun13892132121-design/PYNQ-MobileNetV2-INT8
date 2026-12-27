"""基于布局布线后的三个报告做逐版本核查。原始报告不做替换或屏蔽。"""
from pathlib import Path
import json
import re

ROOT = Path(__file__).resolve().parents[1]


def report(folder, name):
    return (folder / (name + ".rpt")).read_text("utf-8", errors="replace")


def categories(text):
    """从 Vivado 汇总表提取每个规则命中次数，核对总数，防止漏掉新的规则。"""
    count = int(re.search(r"Checks found:\s*(\d+)", text).group(1))
    counts = {}
    for line in text.rsplit("2. REPORT DETAILS\n", 1)[0].splitlines():
        fields = [c.strip() for c in line.strip("|").split("|")]
        if len(fields) == 4 and fields[-1].isdigit():
            rule, severity, desc, number = fields
            if severity not in ("Warning", "Advisory"):
                raise ValueError(f"{rule} {severity} 必须单独处置，禁止作为已通过的构建")
            counts[rule] = dict(severity=severity, description=desc, count=int(number))
    if sum(c["count"] for c in counts.values()) != count:
        raise ValueError("DRC 汇总项与报告总数不等")
    return counts


def cells(text):
    """子模块行已经包含后代实例，因此这里禁止把父行和子行相加。"""
    selected = {}
    wanted = {"u_seq", "program_rom", "u_engine", "u_sram"}
    for line in text.splitlines():
        fields = [c.strip() for c in line.strip("|").split("|")]
        if fields[0] == "Instance":
            header = fields
        elif fields[0] in wanted:
            if fields[0] in selected or len(header) != len(fields):
                raise ValueError(f"有歧义的模块行 {line}")
            selected[fields[0]] = {"module": fields[1], **dict(zip(header[2:], map(int, fields[2:])))}
    if wanted != selected.keys():
        raise ValueError("层级报告中找不到所需的实例")
    return selected


def worst(text):
    """报告为 max 路径，从首条取数。时钟偏斜、不确定度及建立时间使裸延迟不等于所需周期。"""
    path = text.split("Slack (")[1]
    if not path.startswith("MET)"):
        raise ValueError("首条路径的时序未满足")
    def field(name):
        return re.search(name + r":\s*([^\n]+)", path).group(1).strip()
    def pin(name):
        return field(name).replace("u_platform/v21_cnn/inst/u_seq/", "")
    delays = re.findall(r"(\d+\.\d+)ns", field("Data Path Delay"))
    if len(delays) != 3 or "Setup" not in field("Path Type"):
        raise ValueError("无法识别建立时间路径报告")
    return dict(src=pin("Source"), dst=pin("Destination"), group=field("Path Group"),
                path_ns=float(delays[0]), logic_ns=float(delays[1]), route_ns=float(delays[2]),
                levels=field("Logic Levels"), skew=field("Clock Path Skew"),
                requirement=field("Requirement").split()[0])


def main():
    audit = {}
    for folder in sorted((ROOT / "builds").glob("*/reports")):
        audit[folder.parent.name] = dict(
            drc=categories(report(folder, "implemented_drc")),
            methodology=categories(report(folder, "methodology_drc_routed")),
            cells=cells(report(folder, "implemented_hierarchy")),
            path=worst(report(folder, "top_paths")))
    if not audit:
        raise ValueError("没有可核查的已布线报告")
    md = [
        "# 布线后的资源归属与时序检查",
        "",
        "在 09_Vivado_Project 内运行 `python -B scripts/route_audit.py` 可重建本页和 [逐项数据](ROUTE_AUDIT.json)。输入均来自各版本的 `builds/<版本>/reports`。只列已通过发布检查的构建，板测另计。时序总裕量、功耗估算和整板资源见 [发布索引](RELEASES.csv)。",
        "",
        "## 调度表实际由什么实现",
        "",
        "查看 `implemented_hierarchy.rpt` 的 `program_rom`、`u_sram` 和 `u_engine`。前者负责输出调度描述，后两者分别是片上中间缓存、CNN 计算核。RAMB36 与 RAMB18 两列分别计数，算 BRAM tile 时用 36K 块数加 18K 块数的一半。父层已包含子层，禁止重复求和。",
        "",
        "| 构建 | ROM 逻辑 LUT / LUTRAM / FF | ROM BRAM / URAM | 中间缓存 BRAM / URAM | 计算核 BRAM / URAM / DSP |",
        "|---|---:|---:|---:|---:|"
    ]
    def ram(s):
        return f"{s['RAMB36']+s['RAMB18']/2:g} / {s['URAM']}"
    for tag, row in audit.items():
        c = row["cells"]
        r, s, e = c["program_rom"], c["u_sram"], c["u_engine"]
        md.append(f"| [{tag}](builds/{tag}/reports/implemented_hierarchy.rpt) | "
                  f"{r['Logic LUTs']} / {r['LUTRAMs']} / {r['FFs']} | {ram(r)} | {ram(s)} | "
                  f"{ram(e)} / {e['DSP Blocks']} |")
    md.extend(["", "ROM 的 BRAM、URAM、LUTRAM 均为 0 而逻辑 LUT 非零时，说明当前结果由逻辑查表和寄存器实现。不能只凭 case 写法或 387×224 的逻辑容量推断 RAM 块数。综合器会简化常量、共享字段并裁剪无用位。",
               "", "## 最差建立时间路径", "",
               "下表取 `top_paths.rpt` 首条路径，显示起止点及数据路径各段。建立时间还要考虑偏斜、时钟不确定度和寄存器要求。不可按数据延迟的倒数直接承诺频率。路径名称已去除共同层级前缀。",
               "", "| 构建 | 起点 → 终点 | 周期 | 单元 / 布线 / 合计（ns） | 布线占比 |", "|---|---|---:|---:|---:|"])
    for tag, row in audit.items():
        p = row["path"]
        md.append(f"| [{tag}](builds/{tag}/reports/top_paths.rpt) | `{p['src']}` → `{p['dst']}` | "
                  f"{p['requirement']} | {p['logic_ns']:.3f} / {p['route_ns']:.3f} / {p['path_ns']:.3f} | "
                  f"{100*p['route_ns']/p['path_ns']:.1f}% |")
    md.extend(["", "## 仍需关注的告警", "",
               "数字是工具规则命中次数。点击报告可查看原始实例、原因及建议。下表保留普通警告与建议，发现未知严重级别或计数不一致时，脚本会停止。",
               "", "| 构建 | DRC | 方法学检查 |", "|---|---|---|"])
    for tag, row in audit.items():
        def link(key, filename):
            rules = ", ".join(f"{k} ×{v['count']}" for k, v in row[key].items()) or "无"
            return f"[{rules}](builds/{tag}/reports/{filename}.rpt)"
        md.append(f"| {tag} | {link('drc','implemented_drc')} | {link('methodology','methodology_drc_routed')} |")
    md.extend(["",
        "- DPIP / DPOP 提示 DSP 输入、乘积或输出寄存器的流水化机会。增加寄存器必须同步延迟有效位、通道编号、首项标志及末项写回。",
        "- LUTAR 提示异步复位路径有 LUT。应核对具体实例、上电复位释放与时钟锁定顺序，仍需实板检查冷启动和多次重载。CLKC 涉及时钟资源和布局建议。",
        "- RTSTAT、PDCN、PDRC 等请在对应报告确认具体网名和逻辑单元。规则命中数不等于故障数，零关键告警也不能代替反压测试、整数对照和上板验证。",
        "- 功耗报告基于工具默认活动率，使用外接电表才能对整板供电实测。"])
    (ROOT / "ROUTE_AUDIT.json").write_text(json.dumps(audit, indent=2, ensure_ascii=False) + "\n", "utf-8")
    (ROOT / "ROUTE_AUDIT.md").write_text("\n".join(md) + "\n", "utf-8")
    print(f"ROUTE_AUDIT_OK {len(audit)} builds")


if __name__ == "__main__":
    main()
