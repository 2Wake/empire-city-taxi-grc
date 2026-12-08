{{ config(materialized='incremental', incremental_strategy='insert_overwrite',
          partition_by={'field': 'status_date', 'data_type': 'date'}) }}
{#- STD-02 8.4 (GV-D-006): share of columns classified, approved and owned, by domain and layer, each day.
    Columns come from BigQuery itself, so a column the catalog doesn't know counts against coverage.
    Uses the newest catalog extract (extract_date shows which one). -#}
{%- set datasets = ['raw', 'staging', 'marts'] %}
with
today as (select current_date('America/New_York') as status_date),
latest as (
    select * from {{ ref('stg_catalog_column_metadata') }}
    where extract_date = (select max(extract_date) from {{ ref('stg_catalog_column_metadata') }})
),
physical as (
    {%- for ds in datasets %}
    select '{{ ds }}' as layer, c.table_name, c.column_name, regexp_extract(o.option_value, r'"domain", "([a-z]+)"') as domain
    from `{{ target.project }}.{{ ds }}.INFORMATION_SCHEMA.COLUMNS` c
    left join `{{ target.project }}.{{ ds }}.INFORMATION_SCHEMA.TABLE_OPTIONS` o
      on o.table_name = c.table_name and o.option_name = 'labels'
    {%- if not loop.last %} union all{% endif %}
    {%- endfor %}
)
select
    t.status_date,
    (select max(extract_date) from latest) as extract_date,
    p.layer,
    coalesce(p.domain, 'unlabeled') as domain,
    count(*) as columns_total,
    countif(l.classification is not null) as columns_classified,
    countif(l.status = 'approved' and l.approved_by is not null and l.approved_on is not null) as columns_approved,
    countif(l.data_owner is not null) as columns_owned,
    safe_divide(countif(l.classification is not null), count(*)) as pct_classified,
    safe_divide(countif(l.status = 'approved' and l.approved_by is not null and l.approved_on is not null), count(*)) as pct_approved,
    safe_divide(countif(l.data_owner is not null), count(*)) as pct_owned
from physical p
cross join today t
left join latest l using (layer, table_name, column_name)
group by t.status_date, p.layer, domain
