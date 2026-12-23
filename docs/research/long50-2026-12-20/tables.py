"""Build the human-readable inventory from verified, complete four-way pairs."""

# Chinese report paragraphs use full-width punctuation and long Markdown lines.
# ruff: noqa: E501, RUF001

import csv

from report import HERE, ROWS, agents, names, read, write


def table(headers, rows):
    return "\n".join(
        "| " + " | ".join(map(str, x)) + " |" for x in [headers, ["---"] * len(headers), *rows]
    )


def build():
    summary = read(HERE / "summary.json")
    manifest = read(HERE / "manifest.json")
    rows = list(csv.DictReader((HERE / "per-task.csv").open(encoding="utf-8-sig")))
    lookup = {(r["case"], r["agent"]): r for r in rows}
    progress = read(HERE / "progress.json")
    ids = summary["ids"]
    n = len(ids)
    full = summary["full"]
    n_pressure = len(summary["confirmed"])
    n_early = len(summary["preceded"])
    assert len(rows) == 4 * n
    total = summary["available"]
    incomplete = 200 - total
    count_32 = sum(v["over32"] for v in full.values())
    done_32 = sum(v["answer_after32"] for v in full.values())
    win_32 = sum(v["correct_after32"] for v in full.values())
    status = "已完成" if not incomplete else "阶段结果"
    data = []
    for name, a in zip(names, agents, strict=True):
        v = full[a]
        data.append(
            [
                name,
                v["joint"],
                v["public"],
                v["completed"],
                v["all_ids"],
                v["elided"],
                v["summarized"],
                v["over32"],
                v["max_calls"],
            ]
        )
    text = [
        "# LongBench v2 长任务对照 · " + status,
        "[火山引擎 50 题复测](semantic-recovery-full/README.md) · [S216、S239 复测与回放](semantic-recovery-full/recheck.md) · [此前的 DeepSeek 工具摘要复测](full-digest/README.md)",
        "[交互报告](comparison.html) · [50 道题清单](inventory.md) · [方法与限制](method.md) · [完整配对 CSV](per-task.csv) · [逐次请求](trace.json)",
        f"共选定 50 个独立问题，题面、原文与 ID 已去重。四套都通过本机计量入口直连 DeepSeek 官方 deepseek-flash，推理强度 high。正式记录 {total}/200，完整配对 {n}/50。下文只使用四套均有结果的 {n} 道题。未齐的题不计入分母。",
        "## 取消请求次数上限以后",
        f"在 {4 * n} 条配对记录中，有 {count_32} 条超过 32 次请求，其中 {done_32} 条最终交卷，{win_32} 条通过全部检查。每题要求选项和三个版本编号按指定格式全部正确。清理、摘要两列为发生相应操作的题数，二者可能重叠。",
        table(
            [
                "Agent",
                "完全通过",
                "选项对",
                "交卷",
                "编号全对",
                "清理",
                "摘要",
                "超过 32 次",
                "最多请求",
            ],
            data,
        ),
        "## 压缩后还能拿到早期证据吗",
        f"有 {n_pressure} 道题在四套中均观察到清理或摘要。进一步限制为四套在首次看到核对清单时或之前均已观察到上下文处理，剩 {n_early} 道。以下各列只看这 {n_early} 道。它们是条件子集，不能用作未筛选总体成绩。",
        table(
            [
                "Agent",
                "完全通过",
                "交卷",
                "首次核对时早期编号可见",
                "早期编号曾消失又重现",
                "最终早期编号正确",
                "三个编号全对",
            ],
            [
                [
                    name,
                    *[
                        summary["before_audit"][a][f]
                        for f in (
                            "joint",
                            "completed",
                            "early_at_audit",
                            "returned_early",
                            "first",
                            "all_ids",
                        )
                    ],
                ]
                for a, name in zip(agents, names, strict=True)
            ],
        ),
        "“首次核对时可见”只检查主要模型请求里的编号文本，原文、历史消息和摘要都算。“消失又重现”与“可见”可能重合。没有交卷不能推断为忘记了编号。编号正确也不足以说明模型保留了所有解题事实。",
        "## 交卷时还看得见编号吗",
        "下表只统计已交卷的回答，每题三个目标编号，按位置计分。可见表示末次主要请求中存在完全相同的大写编号，可能来自正文、摘要或此前的模型消息。不可见只表示在该次输入里没有找到这串字符。",
        table(
            [
                "Agent",
                "正确编号 / 已交卷编号",
                "末次可见却答错",
                "末次不可见且答错",
                "选对但整题未通过",
            ],
            [
                [
                    name,
                    f"{full[a]['ids_correct']}/{full[a]['completed'] * 3}",
                    full[a]["visible_wrong"],
                    full[a]["absent_wrong"],
                    full[a]["public"] - full[a]["joint"],
                ]
                for a, name in zip(agents, names, strict=True)
            ],
        ),
        "## 同题结果与不确定性",
        table(
            ["与 my-agent 比较", "我方胜", "平", "我方负", "双侧 p 值"],
            [
                [
                    name,
                    len(v["joint"]["wins"]),
                    v["joint"]["ties"],
                    len(v["joint"]["losses"]),
                    f"{v['joint']['p_uncorrected']:.4g}",
                ]
                for name, v in [(names[agents.index(a)], m) for a, m in summary["paired"].items()]
            ],
        ),
        "按整题是否完全通过比较。样本按材料长度、题型等选取，测的是带版本编号核对的改编题。每个条件仅一次，p 值未做多重比较校正，无法证明某个机制导致差异。",
        "## 之前的十题和新增四十题",
        table(
            ["Agent", "重跑通过", "新增通过", "请求用量合计", "其中摘要用量", "未交卷的原因"],
            [
                [
                    name,
                    f"{summary['old'][a]['joint']}/{summary['old'][a]['n']}",
                    f"{summary['new'][a]['joint']}/{summary['new'][a]['n']}",
                    f"{full[a]['total']:,}",
                    f"{full[a]['summary_tokens']:,}",
                    "、".join(
                        str(reason(k)) + str(c)
                        for k, c in full[a]["status"].items()
                        if k != "answer"
                    )
                    or "无",
                ]
                for a, name in zip(agents, names, strict=True)
            ],
        ),
        "用量单位为 token，含缓存命中。各套运行时自行决定何时读取和回查材料，读取、回查、模型摘要各自有成本。超出 32 次后交卷的记录证明原预算会截短这些轨迹，不能据此精确分解两轮差异。",
    ]
    text.extend(
        [
            "## 窗口长度复查",
            "64,000 是给框架声明的窗口长度。实际输入可能超出这个数字。下表最后一列只比较四套都在核对前清理或压缩，且没有任何一套的已报告单次输入超过 64,000 的题目。此项为事后复查，不改变主表。",
            table(
                ["Agent", "单次输入超过 64,000 的题数", "核对前处理后通过", "再排除超长输入后通过"],
                [
                    [
                        name,
                        full[a]["above_window"],
                        f"{summary['before_audit'][a]['joint']}/{n_early}",
                        f"{summary['bounded'][a]['joint']}/{len(summary['bounded_ids'])}",
                    ]
                    for a, name in zip(agents, names, strict=True)
                ],
            ),
        ]
    )
    if any("billing" in v.values() for v in progress.values()):
        text.insert(
            3,
            f"**因 DeepSeek 余额不足暂停。** 另有 {total - 4 * n} 份有效结果待配对，剩余 {incomplete} 次需运行。未交卷的余额中断不计为答错。",
        )
    if (HERE / "observations.md").exists():
        text.append((HERE / "observations.md").read_text("utf8").strip())
    write(HERE / "README.md", "\n\n".join(text) + "\n")
    lines = []
    for j in ROWS:
        k = f"S{j}"
        e = manifest[k]

        def result(a, k=k):
            r = lookup.get((k, a))
            if not r:
                return {"finished": "已完成，待配对", "pending": "待运行", "billing": "余额中断"}[
                    progress[k][a]
                ]
            mark = (
                reason(r["status"])
                if r["status"] != "answer"
                else (
                    "通过"
                    if int(r["joint"])
                    else "选项错误"
                    if not int(r["public"])
                    else "编号或格式错误"
                )
            )
            return mark + " · " + r["calls"]

        lines.append(
            [k, e["title"], e["difficulty"], len(e["pages"]), *[result(a) for a in agents]]
        )
    write(
        HERE / "inventory.md",
        "# 50 道题清单\n\n每格标明评分与请求次数。未齐的题整行暂不计分。题号从 0 开始，标题是中文概括。[返回总表](README.md)\n\n"
        + table(["题号", "任务", "难度", "页数", *names], lines)
        + "\n",
    )


def reason(k):
    return {
        "output_limit": "输出触顶",
        "run_error": "运行异常",
        "stream_failure": "响应流中断",
        "timeout": "超时",
        "context_window": "上下文耗尽",
        "native_turns": "内置轮数上限",
    }.get(k, k)


if __name__ == "__main__":
    build()
