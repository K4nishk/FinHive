{#
  Staging for report_records: a straight, explicitly-listed select so the contract is checked
  column by column. Encrypted *_ct and blind-index *_bidx columns pass through
  untouched (never decrypted).
#}

select
    id,
    org_id,
    report_id,
    reference_id,
    giving_date,
    due_date,
    extension_period,
    extension_period_unit,
    interest_rate,
    commission_rate,
    tds_flag,
    post_extension_giving_date,
    post_extension_due_date,
    paidoff_date,
    borrower_name_ct,
    depositor_name_ct,
    depositor_group_ct,
    amount_ct,
    interest_amount_ct,
    commission_amount_ct,
    tds_amount_ct,
    chq_amount_ct,
    key_version,
    borrower_name_bidx,
    depositor_name_bidx,
    depositor_group_bidx
from {{ source('finhive', 'report_records') }}
