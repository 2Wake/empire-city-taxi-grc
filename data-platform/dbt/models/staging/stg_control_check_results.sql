{#- The newest result of each check that runs outside dbt: configuration checks, security-review alert
    types, daily commands and the unit test suite (ect-control-evidence). One row per check, from the newest
    load. evidence_date is when the evidence was produced; max_age_days is how old it may get before the
    control status counts it as overdue. -#}
select source, check_ref, result, detail, evidence_date, max_age_days, evidence_ref, load_date
from {{ source('raw', 'control_check_results') }}
where load_date = (select max(load_date) from {{ source('raw', 'control_check_results') }})
