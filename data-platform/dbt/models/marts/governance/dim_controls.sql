{#- Common Control Framework controls (GOV-196): one row per control, with how many policy statements
    it meets and how many tests it has. Built from the CCF seeds only. -#}
with
controls as (select * from {{ ref('ccf_controls') }}),

statements as (
    select control_id,
           count(*) as statement_links,
           string_agg(distinct policy_id order by policy_id) as policies
    from {{ ref('ccf_control_statements') }}
    where control_id is not null
    group by control_id
),

tests as (
    select control_id,
           count(*) as test_links,
           countif(coverage = 'full') as full_test_links,
           string_agg(distinct test_type order by test_type) as test_types
    from {{ ref('ccf_control_tests') }}
    group by control_id
)

select
    c.control_id,
    regexp_extract(c.control_id, r'^ECT-([A-Z]+)-') as domain,
    c.title,
    c.description,
    c.test_description,
    c.owner_role,
    c.frequency,
    c.type,
    c.nature,
    c.key_control = 'yes' as is_key_control,
    c.p2_crosswalk,
    c.status,
    coalesce(s.statement_links, 0) as statement_links,
    s.policies,
    coalesce(t.test_links, 0) as test_links,
    coalesce(t.full_test_links, 0) as full_test_links,
    t.test_types
from controls c
left join statements s using (control_id)
left join tests t using (control_id)
