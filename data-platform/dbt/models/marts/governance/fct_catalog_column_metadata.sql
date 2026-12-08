{#- STD-02 8.4 (GV-D-006): one row per classified column per day, so the monthly review can list what
    changed between days (STD-02 7a). From the catalog extract; the catalog is the official copy. -#}
select
    extract_date, layer, table_name, column_name, concat(layer, '.', table_name, '.', column_name) as column_ref,
    classification, data_category, treatment, data_owner, data_steward, status,
    proposed_by, approved_by, approved_on, rationale, change_ref, aspect_updated_at
from {{ ref('stg_catalog_column_metadata') }}
