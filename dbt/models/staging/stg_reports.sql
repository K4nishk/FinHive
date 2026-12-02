{#
  Staging for reports: a straight, explicitly-listed select so the contract is checked
  column by column. Encrypted *_ct and blind-index *_bidx columns pass through
  untouched (never decrypted).
#}

select
    id,
    org_id,
    report_id,
    report_mode,
    status,
    created_at,
    updated_at
from {{ source('finhive', 'reports') }}
