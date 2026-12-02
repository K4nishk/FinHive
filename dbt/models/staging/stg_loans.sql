{#
  Staging for loans: a straight, explicitly-listed select so the contract is checked
  column by column. Encrypted *_ct and blind-index *_bidx columns pass through
  untouched (never decrypted).
#}

select
    id,
    org_id,
    reference_id,
    giving_date,
    due_period,
    due_date,
    status,
    is_active,
    created_at,
    updated_at,
    borrower_name_ct,
    borrower_group_ct,
    depositor_name_ct,
    depositor_group_ct,
    amount_ct,
    key_version,
    borrower_name_bidx,
    borrower_group_bidx,
    depositor_name_bidx,
    depositor_group_bidx
from {{ source('finhive', 'loans') }}
