{#- fct_control_status keeps one row per control per day (GOV-196). Any duplicate fails. -#}
select status_date, control_id, count(*) as rows_for_day
from {{ ref('fct_control_status') }}
group by status_date, control_id
having count(*) > 1
