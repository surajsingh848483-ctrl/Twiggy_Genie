import json
from pathlib import Path

def read(name):
    return json.loads(Path(name).read_text(encoding="utf-8-sig"))


a = read("eval_live_paced.json")
b = read("eval_tail.json")

first, tail = a["cases"], b["cases"]


assert a["summary"]["mode"] == b["summary"]["mode"] == "openai/gpt-oss-120b"
assert [r["id"] for r in first] == list(range(1, 37))
assert first[-1]["provider_statuses"] == [429] and not first[-1]["pass"]
assert [r["id"] for r in tail] == list(range(36, 41))
assert b["summary"]["complete"]


rows = first[:-1] + tail

assert all(429 not in r["provider_statuses"] for r in rows)

passed = sum(r["pass"] for r in rows)


summary = dict(
    mode=a["summary"]["mode"],
    resumed=True,
    complete=True,
    cases=len(rows),
    passed=passed,
    success_percent=100 * passed / len(rows),
    violations=sum(len(r["violations"]) for r in rows),
    failed_ids=[r["id"] for r in rows if not r["pass"]]
)


report = dict(
    summary=summary,
    cases=rows,
    interrupted_attempt=first[-1],
    source_summaries={
        "eval_live_paced.json": a["summary"],
        "eval_tail.json": b["summary"]
    }
)

with open("eval_live_combined.json", "w", encoding="utf-8") as f:
    json.dump(report, f, indent=2, ensure_ascii=False)

print(json.dumps(summary, indent=2))