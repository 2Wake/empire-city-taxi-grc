{#- STD-02 7.6 compensating checks on the catalog extract (GOV-167). One row per problem found today.
      CAT-01  a Secret or Confidential classification added or changed since the previous extract, with no
              change_ref (the Jira key of its approval)
      CAT-02  an entry marked approved without approved_by and approved_on
      CAT-03  the newest catalog extract isn't from today, so the other checks are reading a stale copy
    The third 7.6 check (a change by any account other than the two allowed) needs the audit logs, so it
    runs in the daily security review (CATALOG_CHANGED), not here. -#}
with
days as (
    select max(extract_date) as latest,
           max(if(extract_date < (select max(extract_date) from {{ ref('stg_catalog_column_metadata') }}), extract_date, null)) as previous
    from {{ ref('stg_catalog_column_metadata') }}
),
cur as (select c.* from {{ ref('stg_catalog_column_metadata') }} c, days where c.extract_date = days.latest),
prev as (select p.* from {{ ref('stg_catalog_column_metadata') }} p, days where p.extract_date = days.previous)

select 'CAT-01' as rule_id, concat(cur.layer, '.', cur.table_name, '.', cur.column_name) as record_id,
       concat(coalesce(prev.classification, 'none'), ' -> ', coalesce(cur.classification, 'none'),
              ' with no change_ref') as detail
from cur
left join prev using (layer, table_name, column_name)
where (select previous from days) is not null
  and coalesce(cur.classification, '') != coalesce(prev.classification, '')
  and (cur.classification in ('Secret', 'Confidential') or prev.classification in ('Secret', 'Confidential'))
  and coalesce(cur.change_ref, '') = ''

union all
select 'CAT-02', concat(layer, '.', table_name, '.', column_name),
       concat('approved, but missing ', array_to_string(array(select x from unnest([
           if(approved_by is null, 'approved_by', null), if(approved_on is null, 'approved_on', null)]) x
           where x is not null), ' and '))
from cur
where status = 'approved' and (approved_by is null or approved_on is null)

union all
select 'CAT-03', 'raw.catalog_column_metadata',
       concat('newest extract is from ', coalesce(cast(latest as string), 'never'))
from days
where latest is null or latest < current_date('America/New_York')
