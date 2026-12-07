{#- Common Control Framework gaps found today (GOV-196). One row per problem, checked by the CCF-02 to
    CCF-04 warnings. CCF-01 (a requirement with no control) comes with the requirement catalogs (GOV-193).
      CCF-02  an active control with no test linked (a recorded gap, PRC-06: never invent a test)
      CCF-03  an active control that no policy statement points to
      CCF-04  a manual control whose evidence is overdue (PRC-06 Part D) -#}
with controls as (select * from {{ ref('dim_controls') }} where status = 'active')

select 'CCF-02' as rule_id, control_id, 'no test linked in ccf_control_tests' as detail
from controls
where test_links = 0

union all
select 'CCF-03', control_id, 'no policy statement links to this control'
from controls
where statement_links = 0

union all
select 'CCF-04', control_id,
       concat('evidence overdue: ', coalesce(overdue_tests, 'see evidence log'),
              '; next due was ', cast(evidence_next_due as string))
from {{ ref('fct_control_status') }}
where status_date = current_date('America/New_York')
  and control_status = 'evidence_overdue'
