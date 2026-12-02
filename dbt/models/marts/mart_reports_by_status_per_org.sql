{#
  Reports per org by mode and status. Counts and statuses only (OQ-04).
#}

select
    org_id,
    report_mode,
    status,
    count(*)::bigint as report_count
from {{ ref('stg_reports') }}
group by org_id, report_mode, status
