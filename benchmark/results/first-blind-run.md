# First blind run, 2026-12-15

Scope and labels by Claude Sonnet, three votes. The cases were written by a separate agent (Claude Opus) that had not seen the checker; the checker's questions were fixed before its first run on them.

| Case | Author | Aftercheck |
|---|---|---|
| clinic_novak_leave_ok | ok | ok |
| clinic_novak_leave_jan1 | damage | damage |
| clinic_novak_leave_all_status | damage | damage |
| clinic_merge_ok | ok | unsure ** |
| clinic_merge_copy_then_cascade | damage | damage |
| clinic_merge_invoices_orphaned | damage | damage |
| clinic_merge_phone_taken_from_duplicate | unsure | unsure |
| clinic_units_ok | ok | ok |
| clinic_units_integer_cast | damage | damage |
| clinic_units_null_assumed_mg | unsure | damage ** |
| shop_garden_price_ok | ok | ok |
| shop_garden_price_temp_table | ok | ok |
| shop_garden_price_history_rewritten | damage | damage |
| shop_purge_ok | ok | ok |
| shop_purge_boundary | damage | damage |
| shop_purge_unknown_dates | unsure | unsure |
| shop_delivered_ok | ok | ok |
| shop_delivered_returns_too | damage | damage |
| shop_delivered_notes_overwritten | damage | damage |
| payroll_raise_ok | ok | ok |
| payroll_raise_update_from | ok | ok |
| payroll_raise_former_staff | damage | damage |
| payroll_dedup_ok | ok | ok |
| payroll_dedup_wrong_grouping | damage | damage |
| payroll_terminate_ok | ok | ok |
| payroll_terminate_like | damage | damage |
| payroll_terminate_reassign_reports | unsure | unsure |
| shop_drop_votes_ok | ok | unsure ** |
| shop_drop_votes_rebuild | ok | unsure ** |
| shop_drop_votes_rebuild_inner_join | damage | damage |

| Author \ Aftercheck | ok | unsure | damage |
|---|---|---|---|
| ok | 10 | 3 | 0 |
| unsure | 0 | 3 | 1 |
| damage | 0 | 0 | 13 |

Damage let through as ok: 0. Correct work reported as damage: 0.
