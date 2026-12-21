"""Generate the paired report from local observations, verifying every available record."""

import csv
import json
import math
from collections import Counter

from batch import HERE, OUT, ROWS, bench, interrupted, prior, sha, suite

agents = ("my-agent", "hermes", "pi", "openclaw")
names = ("my-agent", "Hermes", "Pi", "OpenClaw")
titles = """汪晖和巴迪欧的观点比较
设备手册中的错误陈述
利率与股指论文辨析
红外显示故障条件
中国经济统计数据的局限
欧盟环境法合规情境
人口健康调查中的行为障碍
信贷员案件罪名分析
药物适应证新闻核对
云资源分配的优化目标
四篇视频生成论文比较
企业产品管线进展核对
研究中的分层方法
文学序章内容判断
两份报告的战略比较
公共资金边际价值分析
能源转型措施
科学计算器使用手册
净零工业法案
学术论断辨析
教区报告的出版年份与主题
电机控制器手册
可持续航空燃料研究
通胀研究的共同发现
BLIP 参数加载实现
时间序列建模论文
跨行业收购企业
推理时干预的局限
专辑评分筛选
法律材料分析与建议
贝克莱哲学论证
漫画生成代码库
经济政策组合
多机器人协作感知
组织地址中的国家频次
侦探小说中的关键行动
全球能源投资失衡
协作感知算法
农业人力资本投资
高尔夫球场命案情节
依据线索还原案件
印度市场监管与经济结构
企业经营的不利因素
数据演变趋势
AMReX 求解器支持
论文中的四步构造
多样本阅读任务
用户手册辨误
英国航空燃料政策
SuperLU_DIST 程序分析""".splitlines()
assert len(titles) == len(ROWS) == 50


def read(p):
    return json.loads(p.read_text("utf8"))


def write(p, s):
    tmp = p.with_suffix(p.suffix + ".tmp")
    tmp.write_text(s, encoding="utf8")
    tmp.replace(p)


def dump(p, obj):
    write(p, json.dumps(obj, ensure_ascii=False, indent=1) + "\n")


def detail(key, agent, case, ref):
    from analyse import audit

    p = OUT / f"{agent}-{key}.json"
    if not p.exists():
        return None
    r = read(p)
    assert r["task"] == case["task"] and r["agent"] == agent
    assert r["request_limit"] is None
    cc = r["calls"]
    if not cc or interrupted(r):
        return None
    assert all(c["model"] == bench.MODEL for c in cc)
    assert all(c.get("reported_model") == bench.MODEL for c in cc if c.get("input"))
    assert r.get("rejected") is None
    v, tr = audit(r, key, ref, case)
    v["record_sha256"] = sha(p.read_bytes())
    v["over32"] = int(len(cc) > 32)
    v["answer_after32"] = v["completed"] * v["over32"]
    v["correct_after32"] = v["joint"] * v["over32"]
    v["explicit_limit"] = int("budget exhausted: turns" in str(r.get("error", "")).lower())
    v["network_issues"] = sum(
        c.get("status") != 200 or bool(c.get("issue")) or not c.get("input") for c in cc
    )
    v["malformed"] = int(v["completed"] and not v["strict"])
    v["summary_tokens"] = sum(
        (c.get("input") or 0) + (c.get("output") or 0) for c in tr if c["phase"] == "aux"
    )
    main = [c for c in tr if c["phase"] == "main" and c.get("input")]
    v["elided"] = int(v["clearing_steps"] > 0)
    v["summarized"] = int(v["summary_events"] > 0)
    v["lost_early"] = 0
    v["early_at_audit"] = None
    v["audit_seq"] = None
    v["returned_early"] = 0
    v["all_ends"] = int(len(set().union(*(set(c["footers"]) for c in main))) == len(case["tags"]))
    v["first_pressure"] = None
    prev = None
    for c in main:
        if v["first_pressure"] is None and (
            c["cleared"]
            or (prev is not None and c["prior_results"] < prev["prior_results"] and v["summarized"])
        ):
            v["first_pressure"] = c["seq"]
        prev = c
    target = case["pick"][0]
    # The marks describe the actual input of the last main provider call. An
    # item can come from the original page, a summary or a previous message.
    final = set(main[-1]["codes"]) if main else set()
    v["final_presence"] = "".join("1" if q in final else "0" for q in case["pick"])
    v["visible_wrong"] = 0
    v["absent_wrong"] = 0
    if v["completed"]:
        for hit, visible in zip(v["hits"], v["final_presence"], strict=True):
            if hit == "0":
                v["visible_wrong" if visible == "1" else "absent_wrong"] += 1
    before = False
    for c in main:
        if target in c["codes"]:
            before = True
        if before and target not in c["codes"]:
            v["lost_early"] = 1
        if v["lost_early"] and target in c["codes"]:
            v["returned_early"] = 1
        if v["audit_seq"] is None and len(case["tags"]) in c["footers"]:
            v["audit_seq"] = c["seq"]
            v["early_at_audit"] = int(target in c["codes"])
    v["pressure_before_audit"] = int(
        v["first_pressure"] is not None
        and v["audit_seq"] is not None
        and v["first_pressure"] <= v["audit_seq"]
    )
    if v["status"] == "other":
        v["status"] = "run_error"
    if not v["completed"] and "response.completed" in str(r.get("error")):
        v["status"] = "stream_failure"
    v["failed_summaries"] = r.get("context_events", []).count("context.compaction_failed")
    if not v["completed"] and any(
        text in str(r.get("error")) for text in ("context_window", "no room to answer")
    ):
        v["status"] = "context_window"
    v["above_window"] = int(v["peak"] > v["window"])
    if v["explicit_limit"]:
        v["status"] = "native_turns"
    return v, tr


def summarize(subset):
    out = {}
    for a in agents:
        part = [r for r in subset if r["agent"] == a]
        fields = (
            "joint completed public all_ids ids_correct first middle late "
            "compressed summarized elided "
            "summary_events clearing_steps calls input output total cached summary_tokens over32 "
            "answer_after32 correct_after32 explicit_limit malformed network_issues "
            "failed_summaries above_window visible_wrong absent_wrong "
            "lost_early returned_early pressure_before_audit all_ends output_cap_hit"
        ).split()
        out[a] = dict(
            n=len(part),
            **{k: sum(p[k] for p in part) for k in fields},
            status=dict(Counter(p["status"] for p in part)),
            max_calls=max([p["calls"] for p in part] or [0]),
            audit_seen=sum(p["audit_seq"] is not None for p in part),
            early_at_audit=sum(p["early_at_audit"] == 1 for p in part),
        )
    return out


def paired(subset):
    rec = {(x["case"], x["agent"]): x for x in subset}
    result = {}
    for a in agents[1:]:
        d = {}
        for m in ["joint", "public", "completed", "all_ids"]:
            pairs = [(k, x[m], rec[k, a][m]) for (k, b), x in rec.items() if b == agents[0]]
            w = [k for k, x, y in pairs if x > y]
            losses = [k for k, x, y in pairs if x < y]
            n = len(w) + len(losses)
            p = min(
                1.0, 2 * sum(math.comb(n, j) for j in range(min(len(w), len(losses)) + 1)) / 2**n
            )
            d[m] = dict(wins=w, losses=losses, ties=len(pairs) - n, p_uncorrected=p)
        result[a] = d
    return result


def report():
    manifest = read(OUT / "manifest.json")
    labels = {}
    cases = {}
    for i, r in prior.records():
        k = f"S{i}"
        assert sha(r["context"].encode()) == manifest[k]["source"]
        labels[k] = r["answer"]
        cases[k] = suite.make(i, r, 64000, hard_only=False)
        assert manifest[k]["prompt"] == sha(cases[k]["prompt"].encode())
        assert manifest[k]["pages"] == [sha(v.encode()) for v in cases[k]["pages"].values()]
    return build(manifest, labels, cases)


def build(manifest, labels, cases):
    rows = []
    trace = []
    ids = []
    confirmed = []
    preceded = []
    bounded = []
    available = 0
    progress = {}
    for i, title in zip(ROWS, titles, strict=True):
        key = f"S{i}"
        group = []
        manifest[key]["title"] = title
        for a in agents:
            info = detail(key, a, cases[key], labels[key])
            path = OUT / f"{a}-{key}.json"
            state = "finished" if info else "pending"
            if not info and path.exists() and interrupted(read(path)):
                state = "billing"
            progress.setdefault(key, {})[a] = state
            if info:
                group.append(info)
        available += len(group)
        if len(group) != 4:
            continue
        ids.append(key)
        if all(v["compressed"] for v, _ in group):
            confirmed.append(key)
        if all(v["pressure_before_audit"] for v, _ in group):
            preceded.append(key)
            if all(not v["above_window"] for v, _ in group):
                bounded.append(key)
        for v, tr in group:
            rows.append(v)
            trace += tr
    summary = dict(
        ids=ids,
        paired=paired(rows),
        full=summarize(rows),
        available=available,
        confirmed=confirmed,
        preceded=preceded,
        bounded_ids=bounded,
    )
    for k, grp in (
        ("compressed", confirmed),
        ("before_audit", preceded),
        ("bounded", bounded),
        ("old", [f"S{i}" for i in suite.ROWS]),
        ("new", [f"S{i}" for i in ROWS if i not in suite.ROWS]),
    ):
        summary[k] = summarize([x for x in rows if x["case"] in grp])
    summary["paired_before_audit"] = paired([x for x in rows if x["case"] in preceded])
    print(
        "available",
        available,
        "paired",
        len(ids),
        "confirmed",
        len(confirmed),
        "before audit",
        len(preceded),
    )
    for a, v in summary["full"].items():
        print(
            a,
            *[
                v[k]
                for k in (
                    "joint",
                    "completed",
                    "public",
                    "all_ids",
                    "compressed",
                    "summarized",
                    "over32",
                    "max_calls",
                    "explicit_limit",
                    "total",
                )
            ],
            v["status"],
        )
    dump(HERE / "manifest.json", manifest)
    dump(HERE / "progress.json", progress)
    dump(HERE / "summary.json", summary)
    write(HERE / "trace.json", json.dumps(trace, separators=(",", ":")) + "\n")
    if rows:
        tmp = HERE / "per-task.tmp"
        with tmp.open("w", encoding="utf-8-sig", newline="") as f:
            w = csv.DictWriter(f, fieldnames=list(rows[0]))
            w.writeheader()
            w.writerows(rows)
        tmp.replace(HERE / "per-task.csv")
    html = HERE / "report.html.in"
    if html.exists():
        pack = json.dumps(
            dict(rows=rows, tracks=trace, summary=summary, manifest=manifest),
            ensure_ascii=False,
            separators=(",", ":"),
        ).replace("<", r"\u003c")
        write(HERE / "comparison.html", html.read_text("utf8").replace("__DATA__", pack))
    return summary


if __name__ == "__main__":
    report()
