{#- Knowledge Catalog column classifications, one row per classified column per extract day (GOV-167).
    The catalog is the official copy (STD-02 7.1); this is its daily extract, never edited. -#}
select
    extract_date, extracted_at, layer, table_name, column_name,
    classification, data_category, treatment, data_owner, data_steward, status,
    proposed_by, approved_by, safe.parse_date('%Y-%m-%d', approved_on) as approved_on, approved_on as approved_on_text,
    rationale, change_ref, aspect_updated_at
from {{ source('raw', 'catalog_column_metadata') }}
