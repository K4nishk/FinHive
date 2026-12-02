{#
  Staging for report_meta: a straight, explicitly-listed select so the contract is checked
  column by column. Encrypted *_ct and blind-index *_bidx columns pass through
  untouched (never decrypted).
#}

select
    org_id,
    report_date,
    last_order
from {{ source('finhive', 'report_meta') }}
