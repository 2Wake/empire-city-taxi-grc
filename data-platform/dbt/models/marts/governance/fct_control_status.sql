{{ config(materialized='incremental', incremental_strategy='insert_overwrite',
          partition_by={'field': 'status_date', 'data_type': 'date'}) }}
{#- Daily status of every active control in the Common Control Framework (GOV-196). One row per control
    per day, kept as history so trends can be reported.

    Each test link is judged from evidence the warehouse can see:
      - rule tests (ACC, CLS, HR, PCI): today's findings. No findings = pass; any finding = fail.
      - manual evidence (recurring Jira task, minutes, Jira records): the evidence log
        (ccf_control_evidence, PRC-06 Part D). Current until next_due, then overdue. With no evidence yet,
        a recurring task is "not yet due" until its first task's due date (ccf_recurring_tasks).
      - checks that run outside dbt (config checks, security-review alert types, daily commands, unit
        tests): their newest result, loaded daily by ect-control-evidence (stg_control_check_results).
        pass / fail as recorded; overdue once the evidence is older than its max_age_days (3 for daily
        checks, 35 for the monthly configuration check); not_checked stays not_measured. A raised alert
        counts as a fail until a later review is clean. Unit tests: the whole suite passed in today's run.
      - dbt models and dbt tests: still "not measured" (a built model isn't evidence that its control
        operated; judging them is a separate decision).

    A control's status is its worst link: no_test, failing, evidence_overdue, passing,
    partly_tested_passing, evidence_not_yet_due, not_measured (in that order). "passing" needs at least one
    passing link with full coverage: a control whose only passing tests are partial (for example "no
    training overdue" for "keep card data off laptops") is partly_tested_passing, never passing. -#}
with
today as (select current_date('America/New_York') as status_date),

controls as (select * from {{ ref('ccf_controls') }} where status = 'active'),
links as (select * from {{ ref('ccf_control_tests') }}),

rule_findings as (
    select rule_id, count(*) as findings
    from {{ ref('fct_dq_findings') }}
    where regexp_contains(rule_id, r'^(ACC|HR|PCI)-')
    group by rule_id
    union all
    select rule_id, count(*) from {{ ref('fct_classification_findings') }} group by rule_id
    union all
    select rule_id, count(*) from {{ ref('fct_role_access_tests') }} where result != 'pass' group by rule_id
),

check_results as (
    select check_ref, result, evidence_date, max_age_days from {{ ref('stg_control_check_results') }}
),

evidence as (
    select control_id,
           max(performed_on) as last_performed_on,
           max(next_due) as next_due,
           count(*) as evidence_rows
    from {{ ref('ccf_control_evidence') }}
    group by control_id
),

judged as (
    select
        l.control_id,
        l.test_type,
        l.test_ref,
        l.coverage,
        f.findings,
        rt.first_due,
        case
            when l.test_type in ('dq_rule', 'classification_rule', 'pci_rule', 'role_access_test')
                then if(coalesce(f.findings, 0) = 0, 'pass', 'fail')
            when l.test_type in ('config_check', 'security_alert', 'daily_check', 'unit_test') then
                case
                    when cr.result is null or cr.result = 'not_checked' then 'not_measured'
                    when date_diff(t.status_date, cr.evidence_date, day) > cr.max_age_days then 'overdue'
                    when cr.result = 'pass' then 'pass'
                    else 'fail'
                end
            when l.test_type in ('recurring_task', 'meeting_minutes', 'jira_records') then
                case
                    when e.next_due is not null and t.status_date <= e.next_due then 'current'
                    when e.next_due is not null then 'overdue'
                    when rt.first_due is not null and t.status_date <= rt.first_due then 'not_yet_due'
                    when rt.first_due is not null then 'overdue'
                    else 'not_measured'
                end
            else 'not_measured'
        end as link_status
    from links l
    cross join today t
    left join rule_findings f on f.rule_id = l.test_ref
    left join check_results cr
      on cr.check_ref = if(l.test_type = 'unit_test', 'pytest', l.test_ref)
     and l.test_type in ('config_check', 'security_alert', 'daily_check', 'unit_test')
    left join evidence e on e.control_id = l.control_id
    left join {{ ref('ccf_recurring_tasks') }} rt on rt.epic_key = l.test_ref
)

select
    t.status_date,
    c.control_id,
    c.title,
    c.owner_role,
    c.frequency,
    c.nature,
    c.key_control = 'yes' as is_key_control,
    case
        when count(j.test_ref) = 0 then 'no_test'
        when countif(j.link_status = 'fail') > 0 then 'failing'
        when countif(j.link_status = 'overdue') > 0 then 'evidence_overdue'
        when countif(j.link_status in ('pass', 'current') and j.coverage = 'full') > 0 then 'passing'
        when countif(j.link_status in ('pass', 'current')) > 0 then 'partly_tested_passing'
        when countif(j.link_status = 'not_yet_due') > 0 then 'evidence_not_yet_due'
        else 'not_measured'
    end as control_status,
    count(j.test_ref) as test_links,
    countif(j.link_status in ('pass', 'fail', 'current', 'overdue')) as measured_links,
    countif(j.link_status in ('pass', 'current')) as passing_links,
    safe_divide(countif(j.link_status in ('pass', 'current')),
                countif(j.link_status in ('pass', 'fail', 'current', 'overdue'))) as pct_measured_passing,
    sum(j.findings) as findings,
    string_agg(case when j.link_status = 'fail' then concat(j.test_ref, ' (', coalesce(cast(j.findings as string), 'failed'), ')') end,
               ', ' order by j.test_ref) as failing_tests,
    string_agg(case when j.link_status = 'overdue' then j.test_ref end, ', ' order by j.test_ref) as overdue_tests,
    any_value(e.last_performed_on) as last_evidence_on,
    date_diff(t.status_date, any_value(e.last_performed_on), day) as evidence_age_days,
    coalesce(any_value(e.next_due), min(j.first_due)) as evidence_next_due
from controls c
cross join today t
left join judged j on j.control_id = c.control_id
left join evidence e on e.control_id = c.control_id
group by t.status_date, c.control_id, c.title, c.owner_role, c.frequency, c.nature, c.key_control
