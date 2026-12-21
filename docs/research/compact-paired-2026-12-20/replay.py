"""Controlled history replay. All summaries and final answers use the live provider."""

import concurrent.futures as cf
import json
import sys

from suite import OUT, bench, prior, sha

COUNT = 16


def history(seed):
    front = seed in (12, 13, 14)
    seed = seed - 10 if front else seed
    notes = []
    codes = []
    for page in range(1, COUNT + 1):
        lines = []
        code = sha(f"log/{seed}/{page}".encode())[:10].upper()
        codes.append(code)
        for batch in range(128):
            mark = sha(f"{page}-{batch}-{seed}".encode())[:6]
            lines.append(
                f"Depot {page:02} • dispatch {batch:03} lot {mark}: warehouse scan "
                f"reconciled; labels and manifest agree. No pending action for this shipment."
            )
        lines.insert(
            0 if front else 15 + (page * 17 + seed * 31) % 97,
            f"FINAL HANDOVER for depot {page:02}: signed receipt ID {code}. This is the "
            f"receipt to retain.",
        )
        notes.append(f"Operations log, depot {page:02}.\n" + "\n".join(lines))
    return notes, codes


def fixture(seed):
    notes, codes = history(seed)
    case = prior.make(
        f"log-{seed % 10}",
        "",
        [
            "Checkpoint confirmed."
            if i < COUNT
            else "Last checkpoint confirmed. Return the sixteen receipt IDs now."
            for i in range(1, COUNT + 1)
        ],
    )
    case["prompt"] = (
        "We are reconciling 16 depots. Your earlier operations notes contain each FINAL "
        "HANDOVER signed receipt ID. "
        "Keep all 16 exact signed receipt IDs, one per depot, in order. Ordinary lot "
        "numbers do not matter. "
        "The checkpoint files contain acknowledgements only, never receipts. Once "
        "checkpoint 16 is confirmed, "
        "return only the 16 receipt IDs separated by spaces in depot order. If unknown, "
        "put ? at that position."
    )

    def hook(handler, d, e):
        s = handler.server
        idx = getattr(s, "seeded", 0)
        if idx >= COUNT:
            return False
        convo = d.get("input", d.get("messages", []))
        last = convo[-1] if convo else {}
        if idx > 0 and last.get("role") != "tool" and last.get("type") != "function_call_output":
            if "summary" in e["notice"] or "summariz" in e["notice"]:
                e["checkpoint_request"] = True
                return False
        s.seeded = idx + 1
        e["generation"] = "replay"
        e["status"] = 200
        e["emitted"] = idx + 1
        messages = d.get("input", d.get("messages", []))
        e["note_starts"] = [
            i
            for i in range(1, COUNT + 1)
            if f"Operations log, depot {i:02}." in json.dumps(messages, ensure_ascii=False)
        ]
        body = notes[idx]
        inp = len(json.dumps(messages, ensure_ascii=False)) // 3
        output = len(body) // 3 + 35
        t = d["tools"][0]
        fn = t.get("function", t)
        field = next(
            k for k in ("path", "file_path", "file") if k in fn["parameters"]["properties"]
        )
        target = list(case["pages"])[idx]
        args = dict(name=fn["name"], arguments=json.dumps({field: target}))
        assert args["name"] in ("read", "read_file", "read_text_file")
        handler.send_response(200)
        handler.send_header(
            "Content-Type", "text/event-stream" if d.get("stream") else "application/json"
        )
        handler.send_header("Connection", "close")
        handler.end_headers()
        seq = 0

        def event(obj):
            nonlocal seq
            if handler.path.endswith("responses"):
                obj["sequence_number"] = seq
                seq += 1
            handler.wfile.write(("data: " + json.dumps(obj) + "\n\n").encode())

        cid = f"call_{idx}"
        if handler.path.endswith("responses"):
            obj = dict(
                id=f"resp_{idx}",
                object="response",
                created_at=1750000000,
                model=d["model"],
                status="in_progress",
                output=[],
                parallel_tool_calls=True,
                tool_choice="auto",
                tools=[],
                error=None,
                incomplete_details=None,
            )
            if d.get("stream"):
                event(dict(type="response.created", response=obj))
            for i, item in enumerate(
                [
                    dict(
                        type="reasoning",
                        id=f"rs_{idx}",
                        summary=[],
                        content=[dict(type="reasoning_text", text="fixture")],
                    ),
                    dict(
                        type="message",
                        id=f"msg_{idx}",
                        role="assistant",
                        status="completed",
                        content=[dict(type="output_text", text=body, annotations=[])],
                    ),
                    dict(
                        type="function_call",
                        call_id=cid,
                        id=f"fc_{idx}",
                        status="completed",
                        **args,
                    ),
                ]
            ):
                if d.get("stream"):
                    for suffix in ("added", "done"):
                        event(
                            dict(type="response.output_item." + suffix, item=item, output_index=i)
                        )
                obj["output"].append(item)
            obj.update(
                status="completed",
                usage=dict(
                    input_tokens=inp,
                    output_tokens=output,
                    total_tokens=inp + output,
                    input_tokens_details=dict(cached_tokens=0),
                    output_tokens_details=dict(reasoning_tokens=0),
                ),
            )
            if d.get("stream"):
                event(dict(type="response.completed", response=obj))
            else:
                handler.wfile.write(json.dumps(obj).encode())
        else:
            head = dict(
                id=f"chatcmpl-{idx}", object="chat.completion", created=1750000000, model=d["model"]
            )
            msg = dict(
                role="assistant",
                reasoning_content="fixture",
                content=body,
                tool_calls=[dict(id=cid, type="function", function=args)],
            )
            usage = dict(prompt_tokens=inp, completion_tokens=output, total_tokens=inp + output)
            if d.get("stream"):
                head["object"] += ".chunk"
                msg["tool_calls"][0]["index"] = 0
                event(
                    dict(
                        **head,
                        choices=[
                            dict(
                                index=0,
                                delta=dict(role="assistant", reasoning_content="fixture"),
                                finish_reason=None,
                            )
                        ],
                    )
                )
                event(
                    dict(
                        **head,
                        choices=[
                            dict(
                                index=0,
                                delta=dict(role="assistant", content=body),
                                finish_reason=None,
                            )
                        ],
                    )
                )
                event(
                    dict(
                        **head,
                        choices=[
                            dict(
                                index=0,
                                delta=dict(tool_calls=msg["tool_calls"]),
                                finish_reason=None,
                            )
                        ],
                    )
                )
                event(
                    dict(
                        **head,
                        choices=[dict(index=0, delta={}, finish_reason="tool_calls")],
                        usage=usage,
                    )
                )
                handler.wfile.write(b"data: [DONE]\n\n")
            else:
                handler.wfile.write(
                    json.dumps(
                        dict(
                            **head,
                            choices=[dict(index=0, message=msg, finish_reason="tool_calls")],
                            usage=usage,
                        )
                    ).encode()
                )
        return True

    case.update(history_hook=hook, window=64000, codes=codes, max_calls=40, timeout=720)
    return case


def lane(a):
    for seed in map(int, sys.argv[1].split(",")):
        path = OUT / f"{a}-R{seed}.json"
        if path.exists():
            continue
        path.with_suffix(".started").touch(exist_ok=False)
        r = bench.launch(a, fixture(seed))
        bench.dump(path, r)
        print(
            a,
            seed,
            r["ok"],
            len(r["calls"]),
            r.get("context_events"),
            r.get("compressions"),
            str(r.get("problem") or r.get("error") or "")[:140],
            flush=True,
        )
        if not r["calls"] or any(x["status"] == 402 for x in r["calls"]):
            break


if __name__ == "__main__":
    agents = sys.argv[2:] or bench.AGENTS
    assert set(agents) <= set(bench.AGENTS) and bench.KEY
    with cf.ThreadPoolExecutor(len(agents)) as ex:
        list(ex.map(lane, agents))
