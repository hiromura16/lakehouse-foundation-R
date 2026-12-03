-- 合成の公開世代。実データや Iceberg への接続を必要としない。
CREATE SCHEMA silver;
CREATE SCHEMA gold;

CREATE TABLE silver.events AS
SELECT * FROM (VALUES
    (DATE '2026-01-01', 7),
    (DATE '2026-01-02', 13),
    (DATE '2026-01-03', 29)
) AS events(event_day, units);

CREATE TABLE gold.daily_totals AS
SELECT event_day, sum(units)::BIGINT AS units
FROM silver.events
GROUP BY event_day;
