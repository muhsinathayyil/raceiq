"""RaceIQ Lite: Streamlit app.

Run locally:  streamlit run app.py
"""

import json
import re
from pathlib import Path

import pandas as pd
import plotly.graph_objects as go
import streamlit as st

from raceiq import agent, analytics, db, llm
from raceiq.config import DB_PATH, FUEL_EFFECT_S_PER_LAP

st.set_page_config(page_title="RaceIQ Lite", page_icon="🏁", layout="wide")

COMPOUND_COLOURS = {"SOFT": "#E8002D", "MEDIUM": "#FFC017", "HARD": "#E6E6E6",
                    "INTERMEDIATE": "#43B02A", "WET": "#0067AD", "UNKNOWN": "#888888"}
NEUTRAL_COLOURS = {"SC": "rgba(255,192,23,0.18)", "VSC": "rgba(255,192,23,0.10)", "RED": "rgba(232,0,45,0.18)"}

st.markdown("""
<style>
.block-container {padding-top: 1.6rem;}
.kpi {border: 1px solid rgba(255,255,255,0.12); border-radius: 10px; padding: 0.7rem 1rem;}
.kpi .label {font-size: 0.75rem; text-transform: uppercase; letter-spacing: .06em; opacity: .7;}
.kpi .value {font-size: 1.35rem; font-weight: 700; font-family: ui-monospace, SFMono-Regular, Menlo, monospace;}
.badge {display:inline-block; padding: 2px 8px; border-radius: 999px; font-size: .75rem; margin-right: 6px;
        border: 1px solid rgba(255,255,255,.2);}
.ok {background: rgba(67,176,42,.18);} .warn {background: rgba(255,192,23,.18);}
</style>
""", unsafe_allow_html=True)

if not DB_PATH.exists():
    st.error("Database not found. Run `python -m raceiq.pipeline` first.")
    st.stop()


# --------------------------------------------------------------------------
# Cached data access
# --------------------------------------------------------------------------

@st.cache_data
def races():
    return db.races()


@st.cache_data
def race_drivers(k):
    return db.drivers(k)


@st.cache_data
def race_laps(k):
    return db.laps(k)


@st.cache_data
def race_stints(k):
    return db.stints(k)


@st.cache_data
def race_results(k):
    return db.results(k)


@st.cache_data
def race_neutral(k):
    return db.neutralisations(k)


@st.cache_data
def race_deg(k):
    return analytics.degradation_for_race(k)


@st.cache_data
def race_pit_loss(k):
    return analytics.pit_loss_for_race(k)


@st.cache_data
def order_at(k, lap):
    return analytics.running_order(k, lap)


@st.cache_data
def window_for(k, driver, lap):
    return analytics.pit_window_for_race(k, driver, lap)


def kpi(col, label, value):
    col.markdown(f'<div class="kpi"><div class="label">{label}</div><div class="value">{value}</div></div>',
                 unsafe_allow_html=True)


def shade_neutralisations(fig, k, laps):
    """Shade Safety Car / VSC / red flag laps on a lap-axis chart."""
    for _, n in race_neutral(k).iterrows():
        affected = laps[laps["neutralised"] == n["kind"]]["lap_number"]
        if affected.empty:
            continue
        fig.add_vrect(x0=affected.min() - 0.5, x1=affected.max() + 0.5, line_width=0,
                      fillcolor=NEUTRAL_COLOURS.get(n["kind"], "rgba(255,255,255,0.08)"),
                      annotation_text=n["kind"], annotation_position="top left")


# --------------------------------------------------------------------------
# Sidebar: race, driver, lap
# --------------------------------------------------------------------------

R = races()
with st.sidebar:
    st.markdown("## 🏁 RaceIQ Lite")
    st.caption("F1 race-strategy agent on real 2024 timing data")
    race_name = st.selectbox("Race", R["name"].tolist(), index=len(R) - 1)
    race = R[R["name"] == race_name].iloc[0]
    K, TOTAL = int(race["session_key"]), int(race["total_laps"])

    D = race_drivers(K)
    labels = [f"{r.acronym} · {r.full_name.title()} ({'P' + str(int(r.position)) if pd.notna(r.position) else r.status})"
              for r in D.itertuples()]
    choice = st.selectbox("Driver", labels, index=0)
    driver_row = D.iloc[labels.index(choice)]
    DRIVER = int(driver_row["driver_number"])
    LAP = st.slider("Lap (replay)", 1, TOTAL, min(15, TOTAL))

    st.divider()
    if llm.llm_available():
        st.markdown('<span class="badge ok">AI: Azure OpenAI connected</span>', unsafe_allow_html=True)
    else:
        st.markdown('<span class="badge warn">AI: offline mode</span>', unsafe_allow_html=True)
        st.caption("Chat answers come straight from the tools. Add Azure OpenAI settings to enable the LLM.")
    st.caption("Data: OpenF1 API · Rules: FIA 2024 Sporting Regulations")


# --------------------------------------------------------------------------
# Header
# --------------------------------------------------------------------------

res = race_results(K)
winner = res.iloc[0]
neutral = race_neutral(K)
loss = race_pit_loss(K)

st.markdown(f"# {race['name']} Grand Prix {race['year']}")
st.caption(f"{race['circuit']} · {race['date']} · {TOTAL} laps")
c1, c2, c3, c4 = st.columns(4)
kpi(c1, "Winner", f"{winner['acronym']} · {winner['team']}")
kpi(c2, "Race laps", TOTAL)
kpi(c3, "Est. pit loss", f"{loss['pit_loss_s']} s")
kpi(c4, "SC / VSC / Red", " · ".join(f"{k} L{int(l)}" for k, l in zip(neutral["kind"], neutral["lap"])) or "none")
st.write("")

tab_replay, tab_tyres, tab_pit, tab_chat, tab_data, tab_how = st.tabs(
    ["Race replay", "Tyre strategy", "Pit window", "Strategy chat", "Data & SQL", "How it works"])

laps_all = race_laps(K)

# --------------------------------------------------------------------------
# Race replay
# --------------------------------------------------------------------------

with tab_replay:
    left, right = st.columns([5, 7])
    with left:
        st.subheader(f"Running order after lap {LAP}")
        order = order_at(K, LAP)
        show = order.copy()
        show["gap"] = [f"+{g:.1f}s" if pd.notna(g) and g > 0 else ("Leader" if pd.notna(g) else f"+{int(d)} lap")
                       for g, d in zip(show["gap_s"], show["laps_down"])]
        show["tyre"] = [f"{c[0] if isinstance(c, str) else '?'} ({int(a) if pd.notna(a) else '-'})"
                        for c, a in zip(show["compound"], show["tyre_age"])]
        st.dataframe(show[["position", "acronym", "team", "gap", "tyre"]].rename(
            columns={"position": "Pos", "acronym": "Driver", "team": "Team", "gap": "Gap", "tyre": "Tyre (age)"}),
            hide_index=True, width="stretch", height=560)
    with right:
        st.subheader("Lap times")
        compare = st.multiselect("Drivers", D["acronym"].tolist(),
                                 default=list(dict.fromkeys([driver_row["acronym"]] + D["acronym"].head(3).tolist()))[:3])
        fig = go.Figure()
        for acr in compare:
            num = int(D[D["acronym"] == acr]["driver_number"].iloc[0])
            dl = laps_all[laps_all["driver_number"] == num]
            colour = "#" + str(D[D["acronym"] == acr]["team_colour"].iloc[0] or "888888")
            fig.add_trace(go.Scatter(x=dl["lap_number"], y=dl["lap_time_s"], mode="lines+markers", name=acr,
                                     line=dict(color=colour, width=2), marker=dict(size=4),
                                     hovertemplate="Lap %{x}: %{y:.3f}s<extra>" + acr + "</extra>"))
        shade_neutralisations(fig, K, laps_all)
        fig.add_vline(x=LAP, line_dash="dot", line_color="#FFC017")
        clean = laps_all[laps_all["is_clean"] == 1]["lap_time_s"]
        if not clean.empty:
            fig.update_yaxes(range=[clean.min() - 1, clean.quantile(0.98) + 4])
        fig.update_layout(height=520, margin=dict(l=10, r=10, t=10, b=10), xaxis_title="Lap", yaxis_title="Lap time (s)",
                          legend=dict(orientation="h", y=1.08))
        st.plotly_chart(fig, width="stretch")
        st.caption("Shaded areas: Safety Car, VSC or red flag. Pit in/out laps show as spikes.")

# --------------------------------------------------------------------------
# Tyre strategy
# --------------------------------------------------------------------------

with tab_tyres:
    st.subheader("Every driver's strategy")
    S = race_stints(K).merge(D[["driver_number", "acronym", "position"]], on="driver_number")
    order_drivers = D["acronym"].tolist()
    fig = go.Figure()
    seen = set()
    for _, s in S.iterrows():
        comp = s["compound"]
        fig.add_trace(go.Bar(y=[s["acronym"]], x=[s["lap_end"] - s["lap_start"] + 1], base=[s["lap_start"] - 1],
                             orientation="h", marker=dict(color=COMPOUND_COLOURS.get(comp, "#888"),
                                                          line=dict(color="#111", width=1)),
                             name=comp, showlegend=comp not in seen,
                             hovertemplate=f"{s['acronym']} · {comp}<br>Laps {s['lap_start']}–{s['lap_end']}<extra></extra>"))
        seen.add(comp)
    fig.update_layout(barmode="stack", height=620, margin=dict(l=10, r=10, t=10, b=10), xaxis_title="Lap",
                      yaxis=dict(categoryorder="array", categoryarray=order_drivers[::-1]),
                      legend=dict(orientation="h", y=1.05))
    fig.add_vline(x=LAP, line_dash="dot", line_color="#FFC017")
    st.plotly_chart(fig, width="stretch")

    st.subheader("Tyre degradation model")
    deg = race_deg(K)
    a, b = st.columns([4, 8])
    with a:
        st.dataframe(deg.rename(columns={"deg_s_per_lap": "s lost / lap", "base_pace_s": "base pace (s)"}),
                     hide_index=True, width="stretch")
        st.caption(f"Straight line fitted per stint on clean, green-flag laps; fuel effect of "
                   f"{FUEL_EFFECT_S_PER_LAP} s/lap removed first. Median slope across stints.")
    with b:
        clean = laps_all[laps_all["is_clean"] == 1].copy()
        clean["corrected"] = analytics.fuel_corrected(clean["lap_time_s"], clean["lap_number"])
        fig = go.Figure()
        for comp, g in clean.groupby("compound"):
            colour = COMPOUND_COLOURS.get(comp, "#888")
            fig.add_trace(go.Scatter(x=g["tyre_age"], y=g["corrected"], mode="markers", name=comp,
                                     marker=dict(color=colour, size=4, opacity=0.35)))
            row = deg[deg["compound"] == comp]
            if not row.empty:
                ages = sorted(g["tyre_age"].dropna().unique())
                xs = [min(ages), max(ages)]
                fig.add_trace(go.Scatter(x=xs, y=[row["base_pace_s"].iloc[0] + row["deg_s_per_lap"].iloc[0] * x for x in xs],
                                         mode="lines", line=dict(color=colour, width=3), name=f"{comp} fit"))
        fig.update_layout(height=380, margin=dict(l=10, r=10, t=10, b=10), xaxis_title="Tyre age (laps)",
                          yaxis_title="Fuel-corrected lap time (s)")
        if not clean.empty:
            fig.update_yaxes(range=[clean["corrected"].quantile(0.01) - 0.5, clean["corrected"].quantile(0.97) + 0.5])
        st.plotly_chart(fig, width="stretch")

# --------------------------------------------------------------------------
# Pit window
# --------------------------------------------------------------------------

with tab_pit:
    st.subheader(f"Pit wall: {driver_row['full_name'].title()} on lap {LAP}")
    try:
        w = window_for(K, DRIVER, LAP)
    except ValueError as exc:
        st.warning(str(exc))
        w = None
    if w:
        a, b, c, d = st.columns(4)
        kpi(a, "Tyre", f"{w['current_compound']} · {w['tyre_age']} laps")
        kpi(b, "Laps left", w["total_laps"] - w["lap"])
        kpi(c, "Pit loss", f"{w['pit_loss_s']} s")
        kpi(d, "Actually stopped", f"lap {w['actual_next_stop_lap']}" if w["actual_next_stop_lap"] else "no more stops")
        st.write("")
        st.success(f"**Recommendation:** {w['recommendation']}")
        st.caption(w["rule_note"])
        curves = w["_curves"]
        if curves:
            fig = go.Figure()
            for comp, curve in curves.items():
                xs, ys = zip(*curve)
                best = min(ys)
                fig.add_trace(go.Scatter(x=xs, y=[y - best for y in ys], mode="lines", name=f"→ {comp}",
                                         line=dict(color=COMPOUND_COLOURS.get(comp, "#888"), width=3)))
            top = w["options"][0]
            fig.add_vrect(x0=top["window_start"] - 0.5, x1=top["window_end"] + 0.5, fillcolor="rgba(67,176,42,0.15)",
                          line_width=0, annotation_text="window", annotation_position="top left")
            if w["actual_next_stop_lap"]:
                fig.add_vline(x=w["actual_next_stop_lap"], line_dash="dash", line_color="#FFC017",
                              annotation_text="real stop", annotation_position="top right")
            fig.update_layout(height=380, margin=dict(l=10, r=10, t=30, b=10), xaxis_title="Stop at end of lap",
                              yaxis_title="Seconds slower than the best plan")
            fig.update_yaxes(range=[-1, 30])
            st.plotly_chart(fig, width="stretch")
        with st.expander("Options and assumptions"):
            st.dataframe(pd.DataFrame(w["options"]), hide_index=True, width="stretch")
            for a_ in w["assumptions"]:
                st.markdown(f"- {a_}")
            st.markdown(f"- Pit loss method: {w['pit_loss_method']}")

# --------------------------------------------------------------------------
# Strategy chat
# --------------------------------------------------------------------------

with tab_chat:
    st.subheader("Ask the strategy agent")
    st.caption(f"Context: {race['name']} · {driver_row['acronym']} · lap {LAP}. "
               "Every number comes from a tool, and every rule from the FIA regulations.")
    if "chat" not in st.session_state:
        st.session_state.chat = []
    examples = [f"When should {driver_row['full_name'].split()[-1].title()} pit?",
                f"Who won at {race['name']} and were there any Safety Cars?",
                f"How bad was tyre degradation at {race['name']}?",
                "Is it mandatory to use two different dry compounds?"]
    cols = st.columns(len(examples))
    clicked = None
    for col, ex in zip(cols, examples):
        if col.button(ex, width="stretch"):
            clicked = ex

    for m in st.session_state.chat:
        with st.chat_message(m["role"]):
            st.markdown(m["content"])
            if m.get("meta"):
                st.markdown(m["meta"], unsafe_allow_html=True)
            if m.get("calls"):
                with st.expander("How I got this (tool calls)"):
                    st.json(m["calls"], expanded=False)

    question = st.chat_input("e.g. Compare Norris vs Sainz at Abu Dhabi") or clicked
    if question:
        st.session_state.chat.append({"role": "user", "content": question})
        with st.chat_message("user"):
            st.markdown(question)
        with st.chat_message("assistant"):
            with st.spinner("Checking the data..."):
                ctx = {"race": race["name"], "driver": driver_row["acronym"], "lap": LAP}
                history = [{"role": m["role"], "content": m["content"]} for m in st.session_state.chat[:-1]]
                result = agent.ask(question, ctx, history)
            st.markdown(result.answer)
            grounded = ('<span class="badge ok">grounded ✓</span>' if result.grounded else
                        f'<span class="badge warn">check: {", ".join(result.ungrounded_numbers)}</span>')
            rules = "".join(f'<span class="badge">Art. {a}</span>' for a in result.rules_cited)
            meta = f'<span class="badge">{result.mode}</span>{grounded}{rules}'
            st.markdown(meta, unsafe_allow_html=True)
            calls = [{"tool": c["tool"], "args": c["args"]} for c in result.tool_calls]
            if calls:
                with st.expander("How I got this (tool calls)"):
                    st.json(calls, expanded=False)
        st.session_state.chat.append({"role": "assistant", "content": result.answer, "meta": meta, "calls": calls})

# --------------------------------------------------------------------------
# Data & SQL
# --------------------------------------------------------------------------

with tab_data:
    st.subheader("Data-quality checks")
    q = db.quality(K)
    st.dataframe(q[["check", "status", "detail", "run_at"]], hide_index=True, width="stretch")
    st.caption("Run after every load. FAIL stops trust in the data; WARN is explained and kept visible.")

    st.subheader("Analyst SQL")
    sql_text = (Path(__file__).parent / "sql" / "queries.sql").read_text(encoding="utf-8")
    blocks = re.split(r"^-- name: ", sql_text, flags=re.M)[1:]
    named = {b.splitlines()[0].strip(): "\n".join(b.splitlines()[1:]).strip() for b in blocks}
    pick = st.selectbox("Query", list(named))
    st.code(named[pick], language="sql")
    st.dataframe(db.query(named[pick]), hide_index=True, width="stretch", height=320)

# --------------------------------------------------------------------------
# How it works
# --------------------------------------------------------------------------

with tab_how:
    st.subheader("Architecture")
    st.graphviz_chart("""
    digraph G {
      rankdir=LR; bgcolor="transparent";
      node [shape=box, style="rounded,filled", fillcolor="#1f2430", fontcolor="white", color="#FFC017", fontname="Helvetica"];
      edge [color="#bbbbbb"];
      api [label="OpenF1 API\\n(laps, stints, pits,\\nweather, race control)"];
      etl [label="ETL pipeline\\nextract → transform → load\\n+ data-quality checks"];
      dbx [label="SQLite\\nraces · laps · stints\\npit_stops · results · weather"];
      ana [label="Analytics\\ntyre degradation · pit loss\\npit_window()"];
      regs [label="FIA 2024 Sporting\\nRegulations (PDF)"];
      rag [label="RAG\\nchunk by article\\nBM25 / embeddings"];
      agent [label="Agent loop\\nAzure OpenAI tool calling\\nPydantic output\\ngrounding check"];
      ui [label="Streamlit app\\nreplay · charts · chat"];
      pbi [label="Power BI\\nstar-schema export"];
      api -> etl -> dbx -> ana -> agent -> ui;
      regs -> rag -> agent;
      dbx -> ui; dbx -> pbi;
    }
    """)
    st.markdown("""
**What each part does**
- **Pipeline:** pulls raw timing data from the OpenF1 REST API, keeps a raw copy, cleans it (tyre compound and age per lap,
  pit in/out laps, Safety Car laps, clean-lap flag) and loads it into SQLite. Eight data-quality checks run after every load.
- **Analytics:** fits tyre degradation per compound, estimates pit-stop loss from in/out laps, and `pit_window()` finds the
  lap that minimises total race time for each tyre choice. Covered by unit tests.
- **RAG:** the FIA Sporting Regulations are split into one chunk per article, so answers can cite e.g. *Art. 30.5 m)*.
- **Agent:** a hand-written tool-calling loop. The model picks tools, gets their JSON back, then returns a structured answer.
  Every number in the answer is checked against the tool results (grounding). A 10-question evaluation set scores tool choice,
  grounding and correctness.
- **Offline mode:** without an API key the chat still works, routing questions to the same tools.

**In production on Azure:** Azure OpenAI (AI Foundry) for the model, Azure AI Search for the regulation index, Key Vault and
Managed Identity instead of keys, Azure AI Content Safety on inputs and outputs, Container Apps or App Service to host,
and Application Insights to log every tool call and answer.
""")
