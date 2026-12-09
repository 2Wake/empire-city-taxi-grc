{#- The current column classifications: the newest Knowledge Catalog extract, in the same shape as the old
    register seed (GOV-167). Since 2026-12-08 the catalog is the official copy (STD-02 7.1); the register
    CSV is frozen and no longer read by the checks. If today's extract is missing, this is the last full
    copy, and CAT-03 reports it as stale. -#}
select
    layer, table_name, column_name, classification, data_category, treatment, data_owner, data_steward,
    status, proposed_by, approved_by, approved_on, rationale, change_ref, extract_date
from {{ ref('stg_catalog_column_metadata') }}
where extract_date = (select max(extract_date) from {{ ref('stg_catalog_column_metadata') }})
