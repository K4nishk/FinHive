{#
  Audit events per org per UTC day, by kind. Counts only (OQ-04): the
  encrypted before/after snapshots and the trace are never read, and neither is
  any per-turn price.
#}

select org_id, event_date, event_kind, count(*)::bigint as event_count
from (
    select
        org_id,
        (created_at at time zone 'UTC')::date as event_date,
        'proposed_mutation'::text as event_kind
    from {{ ref('stg_proposed_mutations') }}
    union all
    select
        org_id,
        (created_at at time zone 'UTC')::date as event_date,
        'agent_turn'::text as event_kind
    from {{ ref('stg_agent_turns') }}
) as events
group by org_id, event_date, event_kind
