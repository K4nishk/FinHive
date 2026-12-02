{#
  Staging for users: a straight, explicitly-listed select so the contract is checked
  column by column. Encrypted *_ct and blind-index *_bidx columns pass through
  untouched (never decrypted).
#}

select
    id,
    org_id,
    role,
    created_at
from {{ source('finhive', 'users') }}
