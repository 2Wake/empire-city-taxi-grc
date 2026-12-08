{#- STD-02 8.4 (GV-D-006): the columns linked to each glossary term. Terms aren't linked to columns yet:
    no term-to-column mapping has been agreed (GOV-167 open item), so every count is 0 until links exist. -#}
select
    extract_date, term_id, display_name,
    0 as columns_linked
from {{ ref('stg_catalog_glossary_terms') }}
where extract_date = (select max(extract_date) from {{ ref('stg_catalog_glossary_terms') }})
