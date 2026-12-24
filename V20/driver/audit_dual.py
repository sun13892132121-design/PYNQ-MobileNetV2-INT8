"""Recompute a V20 stream trial using only its recorded outputs.

Run after the standard same-image comparison, which checks serial scores
against the frozen reference, release integrity and dataset order.
"""
import argparse
import csv
import json
import math
from pathlib import Path


def require(ok, message):
    if not ok:
        raise ValueError(message)


def close(a, b):
    return math.isclose(a, b, rel_tol=1e-9, abs_tol=1e-7)


def audit(folder):
    folder = Path(folder)
    summary = json.loads((folder/"summary.json").read_bytes())
    with (folder/"predictions.csv").open(encoding="utf-8-sig", newline="") as f:
        rows = list(csv.DictReader(f))
    n = len(rows)
    require(summary["kind"] == "stream" and summary["direct"] is True
            and summary["passed"] is True and summary["restored"] is True
            and int(summary["hardware_id"], 0) == 0x00200113
            and 1 <= n <= 128 and summary["images"] == n
            and summary["exact_scores"] == 19*n, "stream evidence incomplete")
    mhz = float(summary["mhz"])
    require(math.isfinite(mhz) and mhz > 0, "bad PL frequency")
    serial = summary["wall_s"]
    require(math.isfinite(serial) and serial > 0 and close(summary["serial_fps"]*serial, n),
            "invalid serial timing")
    require(sum(float(row["ms"]) for row in rows) <= serial*1000 + 1e-5*n, "serial timer excludes work")
    for k, name in enumerate(("overlap", "dual"), 1):
        trial = json.loads((folder/(name+".json")).read_bytes())
        s, frames = trial["summary"], trial["frames"]
        require(summary[name] == s and s["images"] == len(frames) == n and s["exact_scores"] == n*19,
                "mismatched summary: " + name)
        wall = s["wall_s"]
        require(math.isfinite(wall) and wall > 0 and close(s["fps"]*wall, n)
                and close(s["gain_pct"], 100*(serial/wall-1)), "invalid throughput: "+name)
        active_ms = 0
        for j, (row, obs) in enumerate(zip(rows, frames)):
            require(obs["index"] == j and obs["frame"] == k*n+j+3 and int(row["frame"]) == j+3
                    and obs["slot"] == (j%2 if name == "dual" else 0)
                    and obs["scores"] == [int(row["logit_"+str(t)]) for t in range(19)]
                    and all(obs[key] == int(row[key]) > 0 for key in ("read_words","write_words","packets")),
                    f"{name} mismatch at frame {j}")
            require(all(math.isfinite(v) and v >= 0 for key, v in obs.items() if key.endswith("_ms")),
                    f"{name} bad time at {j}")
            require(0 < obs["cycles"]/(1000*mhz) <= obs["wait_ms"] <= obs["latency_ms"]
                    and obs["next_preprocess_ms"]+obs["next_flush_ms"] <= obs["wait_ms"]+1e-6,
                    f"{name} bad wait at {j}")
            if name == "dual" or j == 0:
                require(obs["copy_ms"] == 0, "unexpected input copy")
            elif j > 0:
                require(close(obs["copy_ms"], obs["preprocess_ms"]), "unaccounted staging")
            if name == "overlap" or j == n-1:
                require(obs["next_flush_ms"] == 0, "unexpected inactive buffer flush")
            if j == n-1:
                require(obs["next_preprocess_ms"] == 0, "unexpected final lookahead")
            own = sum(obs[x+"_ms"] for x in ("guard","preprocess","flush","wait","readback"))
            require(own <= obs["latency_ms"] + 1e-6 <= wall*1000 + 2e-6, "bad latency")
            active_ms += own
        require(active_ms <= wall*1000 + 1e-5*n, "batch timer excludes work")
        lat = sorted(r["latency_ms"] for r in frames)
        for field, value in dict(first_ms=frames[0]["latency_ms"], mean_latency_ms=sum(lat)/n,
                                 p95_latency_ms=lat[math.ceil(.95*n)-1], max_latency_ms=lat[-1],
                                 copy_ms_total=sum(r["copy_ms"] for r in frames)).items():
            require(close(s[field], value), "bad "+field)
    gain = 100*(summary["overlap"]["wall_s"]/summary["dual"]["wall_s"]-1)
    require(close(gain, summary["dual"]["gain_vs_overlap_pct"]), "bad relative gain")
    return dict(images=n, exact_vs_serial_per_probe=19*n, serial_fps=summary["serial_fps"],
                overlap_fps=summary["overlap"]["fps"], dual_fps=summary["dual"]["fps"],
                dual_gain_vs_overlap_pct=gain, passed=True)


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("result_dir", type=Path)
    print(json.dumps(audit(p.parse_args().result_dir), indent=2, allow_nan=False))
