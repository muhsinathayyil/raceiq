"""Evaluate the agent on 10 fixed questions.

Run:  python -m eval.run_eval            (uses Azure OpenAI if configured)
      python -m eval.run_eval --offline  (keyword-router mode)

Three scores per question:
- tool:      did the agent call the tool we expected?
- grounded:  is every number in the answer backed by a tool result?
- correct:   does the answer contain the facts we know are true?
Question 10 is off-topic: the right behaviour is to call no data tool.
"""

import json
import sys
from pathlib import Path

from raceiq import agent

QUESTIONS = json.loads((Path(__file__).parent / "questions.json").read_text(encoding="utf-8"))


def score(q: dict, r: agent.AgentResult) -> dict:
    tools_used = [c["tool"] for c in r.tool_calls]
    if q["expected_tool"] is None:
        tool_ok = not any(t != "list_races" for t in tools_used)
    else:
        tool_ok = q["expected_tool"] in tools_used
    text = r.answer.lower()
    correct = all(s.lower() in text for s in q["must_contain"])
    return {"id": q["id"], "tool": tool_ok, "grounded": r.grounded, "correct": correct,
            "tools_used": tools_used, "ungrounded": r.ungrounded_numbers, "answer": r.answer}


def main(offline: bool = False) -> list[dict]:
    rows = []
    for q in QUESTIONS:
        r = agent.ask(q["question"], q["context"], force_offline=offline)
        rows.append({**score(q, r), "mode": r.mode})
    n = len(rows)
    print(f"Mode: {rows[0]['mode']}")
    for row in rows:
        flags = " ".join(f"{k}={'OK' if row[k] else 'X'}" for k in ("tool", "grounded", "correct"))
        print(f"Q{row['id']:>2} {flags}  tools={row['tools_used']}")
    for k in ("tool", "grounded", "correct"):
        print(f"{k:>9}: {sum(r[k] for r in rows)}/{n}")
    return rows


if __name__ == "__main__":
    main(offline="--offline" in sys.argv)
