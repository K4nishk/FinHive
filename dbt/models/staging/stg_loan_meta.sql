{#
  Staging for loan_meta: a straight, explicitly-listed select so the contract is checked
  column by column. Encrypted *_ct and blind-index *_bidx columns pass through
  untouched (never decrypted).
#}

select
    org_id,
    year_month,
    last_order
from {{ source('finhive', 'loan_meta') }}
