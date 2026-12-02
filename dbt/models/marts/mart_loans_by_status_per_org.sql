{#
  How many loans each org has in each status. Counts and statuses only (OQ-04):
  no amount column, no sum or average of money, and no encrypted column is read.
#}

select
    org_id,
    status,
    count(*)::bigint as loan_count
from {{ ref('stg_loans') }}
group by org_id, status
