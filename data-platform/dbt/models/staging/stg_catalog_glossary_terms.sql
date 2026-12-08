{#- ECT Business Glossary terms in Knowledge Catalog, one row per term per extract day (GOV-167). -#}
select extract_date, extracted_at, term_id, display_name, description, term_updated_at
from {{ source('raw', 'catalog_glossary_terms') }}
