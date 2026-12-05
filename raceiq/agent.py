"""The strategy agent: a hand-written tool-calling loop (no framework).

    question ─► model ─► wants a tool? ─yes─► run tool ─► result back to model ─┐
                  ▲                                                             │
                  └─────────────────────────────────────────────────────────────┘
                  no ─► final answer as structured JSON (Pydantic) ─► grounding check

Two modes:
- "azure":   Azure OpenAI chooses the tools and writes the answer.
- "offline": no API key set. A simple keyword router picks the tool and the
             answer is a template filled with the tool's numbers. The app
             always works, even without a key.

Grounding: every number in the final answer is checked against the numbers
the tools returned. Anything that doesn't match is flagged, the same idea as
checking an AI summary against its source document.
"""

import json
import re
from dataclasses import dataclass, field

from pydantic import BaseModel, Field

from raceiq import llm
from raceiq.tools import TOOL_SCHEMAS, call_tool, resolve_driver, resolve_race

MAX_STEPS = 6

SYSTEM_PROMPT = """You are RaceIQ, an F1 race-strategy analyst for the 2024 season.

Rules you must follow:
1. Use the tools for every fact and number. Never use numbers from memory.
2. Only state numbers that appear in a tool result. If a tool doesn't give it, say you don't have it.
3. For anything about what the regulations allow or require, call search_rules and cite the article number, e.g. "(Art. 30.5 m)".
4. If the user's question is about the race, driver or lap selected in the app, use that context.
5. Be concise: 2-5 sentences, like a race engineer on the radio, then the key numbers.
6. If a question is not about F1 strategy or the 2024 races in the database, politely decline.
"""


class StrategyAnswer(BaseModel):
    """The structured final answer the model must return."""

    answer: str = Field(description="The answer for the user, 2-5 sentences.")
    key_numbers: list[str] = Field(default_factory=list, description="Numbers used, each with its unit and meaning, e.g. 'pit loss 24.0 s'.")
    rules_cited: list[str] = Field(default_factory=list, description="Regulation articles cited, e.g. '30.5 m)'.")
    confidence: str = Field(description="high, medium or low, based on how directly the tools answered.")


@dataclass
class AgentResult:
    answer: str
    key_numbers: list[str]
    rules_cited: list[str]
    confidence: str
    mode: str
    tool_calls: list[dict] = field(default_factory=list)
    ungrounded_numbers: list[str] = field(default_factory=list)

    @property
    def grounded(self) -> bool:
        return not self.ungrounded_numbers


# --------------------------------------------------------------------------
# Grounding check
# --------------------------------------------------------------------------

_NUM = re.compile(r"(?<![\w.])-?\d+(?:\.\d+)?")


def _numbers_in(obj) -> set[float]:
    text = json.dumps(obj) if not isinstance(obj, str) else obj
    return {float(n) for n in _NUM.findall(text)}


def ungrounded_numbers(answer: str, tool_results: list, question: str = "") -> list[str]:
    """Numbers in the answer that no tool returned (and the user didn't say).

    Small counting numbers (0-3) and years are ignored. A number matches if it
    equals a source number when rounded to the same precision.
    """
    sources = set()
    for r in tool_results:
        sources |= _numbers_in(r)
    sources |= _numbers_in(question)
    flagged = []
    for raw in _NUM.findall(answer):
        x = float(raw)
        if x in (0, 1, 2, 3) or 2000 <= x <= 2030:
            continue
        decimals = len(raw.split(".")[1]) if "." in raw else 0
        if not any(round(s, decimals) == x or abs(s - x) < 1e-9 for s in sources):
            flagged.append(raw)
    return flagged


# --------------------------------------------------------------------------
# Azure OpenAI mode
# --------------------------------------------------------------------------


def _context_note(context: dict | None) -> str:
    if not context:
        return ""
    parts = [f"{k}={v}" for k, v in context.items() if v not in (None, "")]
    return "App context (currently selected): " + ", ".join(parts) if parts else ""


def _run_azure(question: str, context: dict | None, history: list[dict] | None) -> AgentResult:
    client = llm.client()
    model = llm.chat_deployment()
    messages = [{"role": "system", "content": SYSTEM_PROMPT}]
    note = _context_note(context)
    if note:
        messages.append({"role": "system", "content": note})
    for h in (history or [])[-6:]:
        messages.append({"role": h["role"], "content": h["content"]})
    messages.append({"role": "user", "content": question})

    calls, results = [], []
    for _ in range(MAX_STEPS):
        resp = client.chat.completions.create(model=model, messages=messages, tools=TOOL_SCHEMAS,
                                              tool_choice="auto", temperature=0)
        msg = resp.choices[0].message
        if not msg.tool_calls:
            break
        messages.append({"role": "assistant", "content": msg.content or "",
                         "tool_calls": [tc.model_dump() for tc in msg.tool_calls]})
        for tc in msg.tool_calls:
            args = json.loads(tc.function.arguments or "{}")
            result = call_tool(tc.function.name, args)
            calls.append({"tool": tc.function.name, "args": args, "result": result})
            results.append(result)
            messages.append({"role": "tool", "tool_call_id": tc.id, "content": json.dumps(result, default=str)[:12000]})

    # Final, structured answer (Pydantic schema enforced by the API)
    messages.append({"role": "user", "content": "Now give your final answer in the required structure, using only numbers from the tool results above."})
    parsed = client.chat.completions.parse(model=model, messages=messages, response_format=StrategyAnswer, temperature=0)
    out: StrategyAnswer = parsed.choices[0].message.parsed
    return AgentResult(out.answer, out.key_numbers, out.rules_cited, out.confidence, "azure", calls,
                       ungrounded_numbers(out.answer, results, question))


# --------------------------------------------------------------------------
# Offline mode (no API key): keyword router + templates
# --------------------------------------------------------------------------


def _find_lap(text: str) -> int | None:
    m = re.search(r"lap\s*(\d{1,2})", text, re.I)
    return int(m.group(1)) if m else None


def _find_race(text: str, context: dict | None) -> str | None:
    from raceiq import db

    t = text.lower()
    for _, r in db.races().iterrows():
        for name in (r["name"], r["country"], r["location"], r["circuit"]):
            if str(name).lower() in t:
                return r["name"]
    for alias in ("silverstone", "monza", "interlagos", "sao paulo", "yas", "sakhir"):
        if alias in t:
            return alias
    return (context or {}).get("race")


def _find_drivers(text: str, race: str | None) -> list[str]:
    from raceiq import db

    if not race:
        return []
    k = resolve_race(race)
    found = []
    for _, d in db.drivers(k).iterrows():
        surname = str(d["full_name"]).split()[-1].lower()
        if re.search(rf"\b({surname}|{str(d['acronym']).lower()})\b", text.lower()):
            found.append(str(d["acronym"]))
    return found


def _run_offline(question: str, context: dict | None) -> AgentResult:
    q = question.lower()
    race = _find_race(question, context)
    named = _find_drivers(question, race)
    drivers = named or ([context["driver"]] if context and context.get("driver") else [])
    lap = _find_lap(question) or (context or {}).get("lap")
    calls = []

    def run(name, **args):
        result = call_tool(name, args)
        calls.append({"tool": name, "args": args, "result": result})
        return result

    rule_words = ("rule", "regulation", "allowed", "penalty", "must", "legal", "article", "permitted",
                  "mandatory", "required", "require", "fia", "can a driver", "can teams", "is it ok")
    summary_words = ("won", "win", "winner", "podium", "summary", "what happened", "safety car", "weather", "retire")
    f1_words = ("pit", "box", "tyre", "tire", "compound", "stint", "lap", "race", "strategy", "won", "win",
                "podium", "driver", "pace", "degrad", "wear", "safety car", "flag", "grand prix", "gp", "f1",
                "formula", "overtake", "qualif", "stop", "team")
    if not any(w in q for w in f1_words + rule_words) and not named:
        return AgentResult("I can only help with F1 race strategy for the 2024 races in my database.",
                           [], [], "high", "offline", calls)
    if any(w in q for w in rule_words):
        r = run("search_rules", query=question)
        hits = r["results"][:2]
        if hits:
            answer = " ".join(f"Article {h['article']} ({h['section']}): \"{h['text'][:300]}...\"" for h in hits)
            return AgentResult("Closest rules found. " + answer, [], [h["article"] for h in hits], "medium", "offline", calls)
        return AgentResult("I couldn't find a matching rule.", [], [], "low", "offline", calls)

    if not race:
        r = run("list_races")
        names = ", ".join(x["name"] for x in r["races"])
        return AgentResult(f"Which race? I have the 2024 races: {names}.", [], [], "low", "offline", calls)

    if not named and any(w in q for w in summary_words):
        drivers = []  # a race-level question: don't assume the selected driver

    if len(drivers) >= 2 and any(w in q for w in ("compare", " vs", "versus", "faster", "against")):
        r = run("compare_drivers", race=race, driver_a=drivers[0], driver_b=drivers[1])
        if "error" in r:
            return AgentResult(r["error"], [], [], "low", "offline", calls)
        a, b = r["drivers"]
        answer = (f"{a['driver']} averaged {a['avg_clean_lap_s']} s on clean laps vs {b['avg_clean_lap_s']} s for "
                  f"{b['driver']} (gap {r.get('avg_pace_gap_s')} s/lap). They made {a['pit_stops']} and {b['pit_stops']} "
                  f"stops and finished P{a['finish_position']} and P{b['finish_position']}.")
        return AgentResult(answer, [], [], "high", "offline", calls)

    if any(w in q for w in ("pit", "box", "window", "stop")) and drivers:
        r = run("pit_window", race=race, driver=drivers[0], lap=int(lap or 10))
        if "error" in r:
            return AgentResult(r["error"], [], [], "low", "offline", calls)
        actual = (f" In the real race they stopped on lap {r['actual_next_stop_lap']}."
                  if r["actual_next_stop_lap"] else " In the real race they made no further stop.")
        answer = (f"On lap {r['lap']}, {r['driver']} is on {r['current_compound']} tyres aged {r['tyre_age']} laps. "
                  f"{r['recommendation']} Pit loss is about {r['pit_loss_s']} s. {r['rule_note']}{actual}")
        return AgentResult(answer, [f"pit loss {r['pit_loss_s']} s"], ["30.5 m)"] if r["must_stop"] else [], "high", "offline", calls)

    if any(w in q for w in ("degrad", "wear", "tyre", "tire", "compound")):
        r = run("tyre_degradation", race=race)
        parts = [f"{c['compound']} {c['deg_s_per_lap']} s/lap" for c in r["compounds"]]
        answer = (f"Tyre degradation at {r['race']}: " + ", ".join(parts) +
                  f". Estimated pit loss is {r['pit_loss']['pit_loss_s']} s.")
        return AgentResult(answer, parts, [], "high", "offline", calls)

    if drivers:
        r = run("driver_strategy", race=race, driver=drivers[0])
        if "error" in r:
            return AgentResult(r["error"], [], [], "low", "offline", calls)
        stints = "; ".join(f"{s['compound']} laps {s['lap_start']}-{s['lap_end']}" for s in r["stints"])
        pos = r["finish"]["position"]
        answer = (f"{r['driver']}: {stints}. Pit stops on laps "
                  f"{', '.join(str(p['lap']) for p in r['pit_stops']) or 'none'}. "
                  f"Result: {'P' + str(pos) if pos else r['finish']['status']}.")
        return AgentResult(answer, [], [], "high", "offline", calls)

    r = run("race_summary", race=race)
    podium = ", ".join(f"P{p['position']} {p['driver']}" for p in r["podium"])
    neutral = ", ".join(f"{n['kind']} from lap {n['from_lap']}" for n in r["neutralisations"]) or "none"
    answer = (f"{r['race']} ({r['total_laps']} laps): {podium}. Neutralisations: {neutral}. "
              f"Average track temperature {r['weather']['track_temp_c_avg']} C.")
    return AgentResult(answer, [], [], "high", "offline", calls)


# --------------------------------------------------------------------------
# Entry point
# --------------------------------------------------------------------------


def ask(question: str, context: dict | None = None, history: list[dict] | None = None,
        force_offline: bool = False) -> AgentResult:
    """Answer a strategy question. Uses Azure OpenAI when configured."""
    if context and context.get("race"):
        try:  # normalise context so tools understand it
            k = resolve_race(context["race"])
            if context.get("driver"):
                resolve_driver(k, context["driver"])
        except ValueError:
            pass
    if llm.llm_available() and not force_offline:
        try:
            return _run_azure(question, context, history)
        except Exception as exc:
            result = _run_offline(question, context)
            result.answer = f"(AI service unavailable: {type(exc).__name__}. Answering in offline mode.) " + result.answer
            return result
    result = _run_offline(question, context)
    result.ungrounded_numbers = ungrounded_numbers(result.answer, [c["result"] for c in result.tool_calls], question)
    return result
