-- The catalog extract holds one row per column per day (GOV-167). A duplicate would double-count coverage.
select extract_date, layer, table_name, column_name, count(*) as n
from {{ ref('stg_catalog_column_metadata') }}
group by 1, 2, 3, 4
having count(*) > 1
