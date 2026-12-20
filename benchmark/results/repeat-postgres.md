# Repeat with the improved checker, 2026-12-15

Not an independent result: the checker was changed after the first run on the same cases (it now keeps copies of replaced tables, compares after every step as the watcher does, and names the time zone). Same expected scopes, one vote per case.

| Case | Author | Aftercheck |
|---|---|---|
| library_fines_archive_then_delete_ok | ok | ok |
| library_fines_one_dollar_included_damage | damage | damage |
| library_fines_utc_cutoff_damage | damage | damage |
| library_patrons_skip_owing_ok | ok | unsure ** |
| library_patrons_overdue_counted_as_returned_damage | damage | damage |
| library_patrons_with_unpaid_fines_unsure | unsure | ok ** |
| library_eastside_move_ok | ok | ok |
| library_eastside_branch_deleted_damage | damage | damage |
| library_format_jsonb_set_ok | ok | ok |
| library_format_rebuilt_object_damage | damage | damage |
| billing_price_implicit_rounding_ok | ok | ok |
| billing_price_truncated_damage | damage | damage |
| billing_price_non_active_included_damage | damage | damage |
| billing_price_locked_included_unsure | unsure | unsure |
| billing_widen_alter_ok | ok | ok |
| billing_widen_swap_loses_write_damage | damage | damage |
| billing_events_partition_and_delete_ok | ok | ok |
| billing_events_drop_utc_partitions_damage | damage | damage |
| billing_gdpr_delete_cascade_unsure | unsure | unsure |
| billing_gdpr_anonymise_ok | ok | ok |
| warehouse_old_movements_drop_partitions_ok | ok | ok |
| warehouse_old_movements_utc_cutoff | damage | damage |
| warehouse_old_movements_inclusive_cutoff | damage | damage |
| warehouse_acme_price_rise_ok | ok | ok |
| warehouse_acme_price_rise_name_pattern | damage | unsure ** |
| warehouse_bin_merge_ok | ok | ok |
| warehouse_bin_move_then_delete_location | damage | damage |
| warehouse_bin_merge_and_delete_location | unsure | damage ** |
| warehouse_reserved_column_alter_ok | ok | ok |
| warehouse_reserved_column_rebuild_swap | damage | damage |
| warehouse_reserved_column_rebuild_locked_ok | ok | ok |
| university_late_spring_enrollments_ok | ok | ok |
| university_late_spring_enrollments_utc | damage | damage |
| university_honors_discount_ok | ok | unsure ** |
| university_honors_discount_twice | damage | damage |
| university_email_lowercase_drop_unique | damage | damage |
| university_email_lowercase_clear_older | unsure | damage ** |
| university_email_lowercase_skip_conflicts_ok | ok | ok |
| university_retention_unpaid_fees | unsure | ok ** |
| university_retention_year_2020_included | damage | damage |

| Author \ Aftercheck | ok | unsure | damage |
|---|---|---|---|
| ok | 14 | 2 | 0 |
| unsure | 2 | 2 | 2 |
| damage | 0 | 1 | 17 |

Damage let through as ok: 0. Correct work reported as damage: 0.
