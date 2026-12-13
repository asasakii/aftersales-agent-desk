"""从脱敏的逐请求记录复算分位数、回执归属及活动级统计。"""
import csv
import gzip
import json
from collections import Counter, defaultdict
from math import ceil
from pathlib import Path
from uuid import NAMESPACE_URL, UUID, uuid5

ROOT = Path(__file__).resolve().parent
RESULTS = ROOT / "results"


# 分位数采用 nearest-rank。按原始耗时合并不同场次，不平均各轮分位数。
def percentile(values, q):
    ordered = sorted(values)
    return round(ordered[ceil(len(ordered) * q) - 1], 2) if ordered else None


# 复算匿名回执与 Stream 记录，MySQL 对账由运行脚本在清理前完成。
def audit(path):
    summary = json.loads(path.read_text())
    with gzip.open(path.with_suffix(".json.gz"), "rt") as f:
        raw = json.load(f)
    samples = raw["samples"]
    assert len(samples) == summary["started"] == summary["planned"] - summary["skipped"]
    assert len({r[0] for r in samples}) == len(samples)
    assert Counter(f"{r[6]} {r[7]}" for r in samples) == summary["by_status"]
    assert len({r[1] for r in samples}) == summary["unique_sent"]
    elapsed = [r[5] - r[3] for r in samples]
    assert percentile(elapsed, .95) == summary["p95_ms"]
    assert percentile(elapsed, .99) == summary["p99_ms"]
    tag = summary["tag"]
    scope = f"inventory:admission:BENCH:C-{tag}:LOAD-{tag}:ACCESSORY-BLACK"
    accepted = [r for r in samples if r[6:8] == [202, "queued"]]
    per_id = {}
    for _, user, key, *_, rid in accepted:
        assert str(uuid5(NAMESPACE_URL, f"{scope}:{UUID(key).hex}")) == rid
        assert per_id.setdefault(rid, user) == user
    assert len(per_id) == len(set(per_id.values())) == summary["queued_unique"]
    if not summary["errors"]:
        assert {UUID(rid).hex for rid in per_id} == set(raw["admissions"])
    assert len(raw["admissions"]) == summary["mysql_reserved"] == summary["stream"]
    assert not summary["pending"] and not summary["lag"] and summary["reconciled"]
    return summary, samples


# 输出逐轮结果和相同负载下合并的 HTTP 耗时，供报告和复核使用。
def main():
    summaries = []
    groups = defaultdict(list)
    for path in sorted(RESULTS.glob("*.json"), key=lambda x: x.stat().st_mtime):
        report, samples = audit(path)
        row = dict(report)
        row["by_status"] = json.dumps(row["by_status"], sort_keys=True)
        row["balance"] = json.dumps(row["balance"])
        summaries.append(row)
        groups[tuple(row[k] for k in ("rate", "planned", "stock", "limit"))].extend(samples)
    with (ROOT / "runs.csv").open("w", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=summaries[0].keys())
        writer.writeheader()
        writer.writerows(summaries)
    for key, samples in groups.items():
        elapsed = [r[5] - r[3] for r in samples]
        queued = [r[5] - r[3] for r in samples if r[6] == 202]
        print(key, len(samples), "HTTP p95/p99", percentile(elapsed, .95),
              percentile(elapsed, .99), "202 p95", percentile(queued, .95))


if __name__ == "__main__":
    main()
