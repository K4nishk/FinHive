{#
  Staging for proposed_mutations: a straight, explicitly-listed select so the contract is checked
  column by column. Encrypted *_ct and blind-index *_bidx columns pass through
  untouched (never decrypted).
#}

select
    id,
    org_id,
    loan_id,
    mutation_type,
    before_state_ct,
    after_state_ct,
    status,
    created_by,
    reviewed_by,
    reviewed_at,
    key_version,
    created_at
from {{ source('finhive', 'proposed_mutations') }}
