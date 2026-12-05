-- RaceIQ Lite: analyst SQL on the race database (SQLite).
-- Each query starts with "-- name:" so the app can list and run them.

-- name: Fastest clean lap per driver, ranked within each race (window function)
-- Skill: RANK() OVER (PARTITION BY ...), JOIN, GROUP BY
SELECT r.name AS race,
       d.acronym AS driver,
       ROUND(MIN(l.lap_time_s), 3) AS best_clean_lap_s,
       RANK() OVER (PARTITION BY l.session_key ORDER BY MIN(l.lap_time_s)) AS pace_rank
FROM laps l
JOIN drivers d ON d.session_key = l.session_key AND d.driver_number = l.driver_number
JOIN races r   ON r.session_key = l.session_key
WHERE l.is_clean = 1
GROUP BY l.session_key, l.driver_number
ORDER BY r.date, pace_rank
LIMIT 60;

-- name: Average pace per stint and compound (GROUP BY + HAVING)
-- Skill: aggregation, filtering groups with HAVING
SELECT r.name AS race,
       d.acronym AS driver,
       l.stint_number AS stint,
       l.compound,
       COUNT(*) AS clean_laps,
       ROUND(AVG(l.lap_time_s), 3) AS avg_lap_s
FROM laps l
JOIN drivers d ON d.session_key = l.session_key AND d.driver_number = l.driver_number
JOIN races r   ON r.session_key = l.session_key
WHERE l.is_clean = 1
GROUP BY l.session_key, l.driver_number, l.stint_number, l.compound
HAVING COUNT(*) >= 5
ORDER BY r.date, d.acronym, stint;

-- name: Gap to the race leader after every lap (CTE + window functions)
-- Skill: CTEs, running totals with SUM() OVER, MIN() OVER per lap
WITH lap_times AS (
    SELECT session_key, driver_number, lap_number,
           -- lap 1 often has no time: count it from the lap-2 start instead
           julianday(lap_start) * 86400.0 AS start_s
    FROM laps
    WHERE session_key = 9662
),
lap_end AS (
    SELECT session_key, driver_number, lap_number,
           LEAD(start_s) OVER (PARTITION BY driver_number ORDER BY lap_number) AS end_s
    FROM lap_times
)
SELECT e.lap_number AS lap,
       d.acronym AS driver,
       ROUND(e.end_s - MIN(e.end_s) OVER (PARTITION BY e.lap_number), 3) AS gap_to_leader_s
FROM lap_end e
JOIN drivers d ON d.session_key = e.session_key AND d.driver_number = e.driver_number
WHERE e.end_s IS NOT NULL AND e.lap_number IN (10, 20, 30, 40, 50)
ORDER BY lap, gap_to_leader_s;

-- name: Pit stops with tyre change and finishing result (multi-table JOIN)
-- Skill: joining facts to dimensions, LEFT JOIN for missing matches
SELECT r.name AS race,
       d.acronym AS driver,
       p.lap_number AS pit_lap,
       ROUND(p.lane_s, 1) AS pit_lane_s,
       s_out.compound AS tyre_before,
       s_in.compound  AS tyre_after,
       res.position   AS finish
FROM pit_stops p
JOIN races r     ON r.session_key = p.session_key
JOIN drivers d   ON d.session_key = p.session_key AND d.driver_number = p.driver_number
LEFT JOIN stints s_out ON s_out.session_key = p.session_key AND s_out.driver_number = p.driver_number
                      AND p.lap_number BETWEEN s_out.lap_start AND s_out.lap_end
LEFT JOIN stints s_in  ON s_in.session_key = p.session_key AND s_in.driver_number = p.driver_number
                      AND s_in.lap_start = p.lap_number + 1
LEFT JOIN results res  ON res.session_key = p.session_key AND res.driver_number = p.driver_number
WHERE p.lane_s BETWEEN 15 AND 45
ORDER BY r.date, p.lap_number;

-- name: Positions gained or lost from lap 1 to the finish (CTE + CASE)
-- Skill: CTE, conditional logic, comparing two snapshots
WITH lap1 AS (
    SELECT session_key, driver_number,
           RANK() OVER (PARTITION BY session_key ORDER BY julianday(lap_start)) AS pos_lap2_start
    FROM laps WHERE lap_number = 2
)
SELECT r.name AS race,
       d.acronym AS driver,
       l.pos_lap2_start AS position_after_lap_1,
       res.position AS finish,
       l.pos_lap2_start - res.position AS places_gained,
       CASE WHEN l.pos_lap2_start - res.position > 0 THEN 'gained'
            WHEN l.pos_lap2_start - res.position < 0 THEN 'lost'
            ELSE 'held' END AS outcome
FROM lap1 l
JOIN results res ON res.session_key = l.session_key AND res.driver_number = l.driver_number
JOIN drivers d   ON d.session_key = l.session_key AND d.driver_number = l.driver_number
JOIN races r     ON r.session_key = l.session_key
WHERE res.position IS NOT NULL
ORDER BY r.date, places_gained DESC;

-- name: Data-quality summary (the pipeline's controls)
-- Skill: reporting on data quality, CASE aggregation
SELECT r.name AS race,
       SUM(CASE WHEN q.status = 'PASS' THEN 1 ELSE 0 END) AS passed,
       SUM(CASE WHEN q.status = 'WARN' THEN 1 ELSE 0 END) AS warnings,
       SUM(CASE WHEN q.status = 'FAIL' THEN 1 ELSE 0 END) AS failed
FROM quality_checks q
JOIN races r ON r.session_key = q.session_key
GROUP BY r.name
ORDER BY r.date;
