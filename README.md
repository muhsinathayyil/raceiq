# 🏁 RaceIQ Lite

**An F1 race-strategy agent on real 2024 timing data.** Pick a race, replay it lap by lap, see every team's tyre strategy, get a data-driven pit window, and ask an AI strategist questions. It only answers with numbers its tools computed, and cites the FIA rule it relied on.

RaceIQ started as a hackathon prototype (**1st place, Airia AI Agent Hackathon**, team of four): three fixed GPT-4.1 steps on a low-code platform, using hand-typed inputs. RaceIQ Lite rebuilds the idea in plain Python, on real data, with a proper agent loop, tests and evaluation.

| | Hackathon v1 | RaceIQ Lite |
|---|---|---|
| Data | typed in manually | OpenF1 API: laps, stints, pit stops, weather, race control |
| AI design | fixed 3-step workflow | tool-calling **agent**: the model chooses the tools |
| Grounding | none | every number checked against tool output |
| Rules | none | RAG over the FIA 2024 Sporting Regulations, with article citations |
| Quality | none | data-quality checks, 18 unit tests, 10-question eval set |

---

## Architecture

```mermaid
flowchart LR
    A[OpenF1 REST API] -->|extract| B[ETL pipeline<br/>transform + quality checks]
    B -->|load| C[(SQLite<br/>races · laps · stints<br/>pit_stops · results · weather)]
    C --> D[Analytics<br/>tyre degradation · pit loss<br/>pit_window]
    R[FIA 2024 Sporting<br/>Regulations PDF] --> S[RAG<br/>chunk by article<br/>BM25 / embeddings]
    D --> E[Agent loop<br/>Azure OpenAI tool calling<br/>Pydantic output · grounding]
    S --> E
    E --> F[Streamlit app]
    C --> F
    C --> P[Power BI<br/>star-schema export]
```

## What's inside

| Path | What it does |
|---|---|
| `raceiq/openf1.py` | REST client for OpenF1 (retries, rate-limit back-off) |
| `raceiq/pipeline.py` | **ETL**: raw layer → tyre compound and age per lap, pit in/out laps, Safety Car/VSC/red-flag laps, clean-lap flag → SQLite |
| `raceiq/quality.py` | 8 **data-quality checks** after every load (uniqueness, completeness vs official results, validity, referential integrity…) |
| `raceiq/analytics.py` | **Tyre degradation** (fuel-corrected regression per stint), **pit-loss** estimate (in-lap + out-lap method), `plan_pit_window()` |
| `raceiq/rules.py` | **RAG** over the FIA regulations: article-level chunking, BM25, optional Azure embeddings for hybrid vector search |
| `raceiq/tools.py` | The agent's 7 tools + JSON schemas |
| `raceiq/agent.py` | Hand-written **tool-calling loop** (no framework), **Pydantic** structured answers, **grounding check**, offline fallback |
| `raceiq/llm.py` | Azure OpenAI client; settings from environment or Streamlit secrets, never from code |
| `sql/queries.sql` | Analyst SQL: window functions, CTEs, multi-table JOINs, HAVING, CASE |
| `eval/` | 10-question **evaluation set**: tool choice, groundedness, correctness |
| `tests/` | pytest: strategy maths, grounding, data quality, known race facts |
| `powerbi/` | Star-schema CSV export + DAX measures + dashboard build guide |
| `app.py` | Streamlit app: race replay, tyre strategy, pit window, chat, data & SQL |

## How the pit window works

Lap time is modelled as `base_pace[compound] + degradation[compound] × tyre_age`, fitted on clean green-flag laps after removing the fuel effect (~0.055 s/lap). For every possible stop lap, total remaining race time is:

```
time on current tyres until the stop + pit loss + time on new tyres to the flag
```

The best lap minimises that total, and the **window** is every lap within 1 s of the best. The two-compound rule (*Art. 30.5 m)*) is applied unless wet tyres were used.

**Example:** Abu Dhabi 2024, Norris on lap 15 (Mediums, 14 laps old). The model recommends boxing for Hards between **laps 20 and 26**, and he actually stopped on **lap 26**.

## Results

- **Data quality:** 6 races, 48 checks, 0 failures. Warnings are kept visible, e.g. retired cars with one extra partial lap.
- **Tests:** 18 passing (`pytest`)
- **Evaluation (10 questions):**
  - Offline mode: 10/10 tool choice, 10/10 grounded, 10/10 correct.
  - LLM mode (Azure OpenAI gpt-4.1-mini, Dec 2026): 10/10 tool choice, 8/10 grounded, 8/10 correct.
  - What the LLM misses showed: two correct answers failed exact-word matching ("should not have pitted" vs "Stay out"; the rule explained without the article number). The grounding check flagged one number the model calculated itself (a lap-time difference) and two fine amounts that were not in the tool output.
  - Next steps: accept simple calculations in the grounding check, require article numbers in rule answers, and score meaning with an LLM judge instead of exact words.
  - Run `python -m eval.run_eval` (LLM mode, needs Azure settings) or `python -m eval.run_eval --offline`.

## Run it locally

```bash
python -m venv .venv
.venv\Scripts\activate            # Windows  (macOS/Linux: source .venv/bin/activate)
pip install -r requirements.txt
python -m raceiq.pipeline         # optional: rebuild data/raceiq.db from OpenF1
pytest                            # run the tests
python -m eval.run_eval --offline # run the evaluation
streamlit run app.py
```

### Turning on the AI (Azure OpenAI)
Copy `.streamlit/secrets.toml.example` to `.streamlit/secrets.toml` (or paste it into Streamlit Cloud → Settings → Secrets) and fill in your endpoint, key and deployment name. Without them the app runs in **offline mode**: the chat routes questions to the same tools and answers from their numbers.

## In production on Azure

| Concern | Azure service |
|---|---|
| Model | Azure OpenAI in **Azure AI Foundry** |
| Regulation search | **Azure AI Search** (hybrid vector + keyword index) |
| Secrets | **Key Vault**, with the app using **Managed Identity** (no keys in config) |
| Safety | **Azure AI Content Safety** on prompts and answers |
| Hosting | **Container Apps** or App Service |
| Data refresh | Scheduled pipeline (Container Apps job / Azure Functions) |
| Monitoring | **Application Insights**: every tool call, latency, grounding failures |

## Limitations and next steps

- Straight-line tyre wear (no tyre "cliff"); one remaining stop; no Safety Car probability or traffic model.
- Past races replayed lap by lap. The OpenF1 live feed can be swapped in next season.
- Next: LangGraph version of the agent, live race mode, a richer degradation model (ML), and a full Power BI dashboard.

## Data and credits
- Timing data: [OpenF1](https://openf1.org) (free historical API). Not affiliated with Formula 1 or the FIA.
- Regulations: [FIA 2024 Formula 1 Sporting Regulations, Issue 7](https://www.fia.com/sites/default/files/fia_2024_formula_1_sporting_regulations_-_issue_7_-_2024-07-31.pdf), downloaded at runtime and not redistributed here.
