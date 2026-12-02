{#
  Staging for agent_turns: a straight, explicitly-listed select so the contract is checked
  column by column. Encrypted *_ct and blind-index *_bidx columns pass through
  untouched (never decrypted).
#}

select
    id,
    org_id,
    user_id,
    user_message,
    react_trace_ct,
    prompt_tokens,
    completion_tokens,
    cost_usd,
    latency_ms,
    model,
    feedback,
    key_version,
    created_at
from {{ source('finhive', 'agent_turns') }}
