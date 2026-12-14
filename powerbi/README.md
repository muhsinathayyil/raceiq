# RaceIQ Lite: Power BI dashboard

The same cleaned data that feeds the Streamlit app, exported as a **star schema** for Power BI.

```
                 dim_race (race_id)
                        │
dim_driver ──── fact_laps / fact_stints / fact_pit_stops / fact_results / fact_strategy_check ──── dim_compound
(driver_key)                                                                  (compound)
```

| Table | Grain (one row = …) | Keys |
|---|---|---|
| `fact_laps` | one driver's one lap | race_id, driver_key, compound |
| `fact_stints` | one stint (a run on one set of tyres) | race_id, driver_key, compound |
| `fact_pit_stops` | one pit stop | race_id, driver_key |
| `fact_results` | one driver's result in one race | race_id, driver_key |
| `fact_strategy_check` | one real pit stop, with the model's recommendation made 10 laps earlier | race_id, driver_key |
| `dim_race` | one race | race_id |
| `dim_driver` | one driver | driver_key |
| `dim_compound` | one tyre compound | compound |

Refresh the CSVs any time with `python -m powerbi.export`.

---

## Build steps (about 1–2 hours)

### 1. Load the data
1. Power BI Desktop → **Get data → Text/CSV** → load all 8 files in `powerbi/data/`.
2. In **Power Query**, check the types: `lap_time_s`, sector times and `tyre_age` = Decimal number; `is_clean`, `is_pit_in_lap`, `is_pit_out_lap` = Whole number (0/1); `date` = Date. Close & Apply.

### 2. Model view: relationships (all single direction, many-to-one)
- `fact_laps[race_id]` → `dim_race[race_id]`
- `fact_laps[driver_key]` → `dim_driver[driver_key]`
- `fact_laps[compound]` → `dim_compound[compound]`
- Repeat race_id and driver_key for `fact_stints`, `fact_pit_stops`, `fact_results` and `fact_strategy_check`; compound for `fact_stints`.
- `dim_compound[compound]` → **Sort by column** `sort_order`.

### 3. Measures (create a `_Measures` table: Enter data → empty table)

```DAX
Laps = COUNTROWS ( fact_laps )

Clean Laps = CALCULATE ( [Laps], fact_laps[is_clean] = 1 )

Avg Clean Lap (s) =
CALCULATE ( AVERAGE ( fact_laps[lap_time_s] ), fact_laps[is_clean] = 1 )

Best Lap (s) = MIN ( fact_laps[lap_time_s] )

Pit Stops = COUNTROWS ( fact_pit_stops )

Median Pit Lane (s) =
CALCULATE ( MEDIAN ( fact_pit_stops[lane_s] ),
            fact_pit_stops[lane_s] > 15, fact_pit_stops[lane_s] < 45 )

Points = SUM ( fact_results[points] )

Wins = CALCULATE ( COUNTROWS ( fact_results ), fact_results[position] = 1 )

-- Gap to the fastest driver's average clean lap in the current filter context
Pace Gap to Best (s) =
VAR MyPace = [Avg Clean Lap (s)]
VAR BestPace =
    MINX ( ALLSELECTED ( dim_driver[driver_key] ), [Avg Clean Lap (s)] )
RETURN IF ( NOT ISBLANK ( MyPace ), MyPace - BestPace )

-- Simple tyre degradation: slope of lap time vs tyre age (least squares)
Deg (s per lap) =
VAR T = FILTER ( fact_laps, fact_laps[is_clean] = 1 && NOT ISBLANK ( fact_laps[tyre_age] ) )
VAR n = COUNTROWS ( T )
-- variable names must not clash with DAX functions (DAX is case-insensitive, so SumX = SUMX)
VAR Sx = SUMX ( T, fact_laps[tyre_age] )
VAR Sy = SUMX ( T, fact_laps[lap_time_s] )
VAR Sxy = SUMX ( T, fact_laps[tyre_age] * fact_laps[lap_time_s] )
VAR Sxx = SUMX ( T, fact_laps[tyre_age] ^ 2 )
RETURN DIVIDE ( n * Sxy - Sx * Sy, n * Sxx - Sx ^ 2 )

-- empty CSV cells load as "" not BLANK, so test the values; + 0 shows 0% instead of blank
Laps Under SC/VSC % =
DIVIDE ( CALCULATE ( [Laps], fact_laps[neutralised] IN { "SC", "VSC", "RED" } ) + 0, [Laps] )

-- Page 4: model vs reality
Stops Checked = COUNTROWS ( fact_strategy_check )

In Model Window % = DIVIDE ( SUM ( fact_strategy_check[in_window] ), [Stops Checked] )

Avg Laps vs Model = AVERAGE ( fact_strategy_check[laps_vs_model] )
```

> **Note:** `Deg (s per lap)` here is the raw slope, not fuel-corrected like the Python model, so it reads slightly lower. Being able to explain that difference is a good interview point.

### 4. Report pages

**Page 1: Race overview**
- Slicer: `dim_race[name]`
- Cards: Winner (Top N filter on `fact_results[position]` = 1, showing `full_name`), `[Laps]`, `[Pit Stops]`, `[Median Pit Lane (s)]`, `[Laps Under SC/VSC %]`
- Table: driver, team, position, points, status (from `fact_results`)

**Page 2: Tyre strategy**
- Stacked bar: Y = `driver_key`, X = `fact_stints[laps]`, Legend = `compound` (colour each compound with `dim_compound[colour]`: Format → Bars → fx → Field value)
- Clustered column: `[Deg (s per lap)]` by compound
- Scatter: X = `tyre_age`, Y = `lap_time_s` (clean laps only), Legend = compound

**Page 3: Driver comparison**
- Slicer: two drivers
- Line chart: X = `lap_number`, Y = `lap_time_s`, Legend = `driver_key` (filter `is_clean` = 1)
- Cards: `[Avg Clean Lap (s)]`, `[Best Lap (s)]`, `[Pace Gap to Best (s)]`

**Page 4: Strategy check (model vs reality)**
- For every real pit stop, the export stands on the pit wall 10 laps earlier and asks the pit-window model for the best lap to stop.
- Slicers: race (synced across all pages), `conditions` = Green flag (Safety Car stops are a different decision)
- Cards: `[Stops Checked]`, `[In Model Window %]`, `[Avg Laps vs Model]` (negative = the team stopped earlier than the model)
- Table (all columns **Don't summarize**): driver, stop number, actual stop lap, window start/end, model best lap, `laps_vs_model`
- Finding: on green-flag stops across all six races, teams stopped inside the model's window 22.7% of the time and about 4 laps earlier on average. That gap is the undercut: teams pit early for track position, which a tyre-wear-only model does not include.

### 5. Share it
- The finished report is `powerbi/RaceIQ_Lite.pbix`, with a PDF of all four pages in `powerbi/RaceIQ_Lite.pdf` (no Power BI needed to view it).
- "Publish to web" usually needs a work or school account; screenshots and a PDF work everywhere.
