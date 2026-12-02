{#
  Proposed mutations per org by type and status. Counts and statuses only
  (OQ-04); before_state_ct / after_state_ct are never read.
#}

select
    org_id,
    mutation_type,
    status,
    count(*)::bigint as mutation_count
from {{ ref('stg_proposed_mutations') }}
group by org_id, mutation_type, status
