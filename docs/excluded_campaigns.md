# Excluded campaigns (managed view filters)

This repo manages the BigQuery view `reporting-446813.marketing_analytics.gads_mcc`.

Some campaigns are intentionally **excluded from the view** because they are known-bad / nonstandard and would otherwise create misleading NULL dimensions or break downstream assumptions.

## Current exclusions

- **Pattern**: `Sales-Display-1`  
  - **Where applied**: `dbt/models/marts/gads_mcc.sql` (final `WHERE NOT REGEXP_CONTAINS(...)`)  
  - **Reason**: Known-bad campaign naming; would leave many dimension columns NULL while being “expected OK”.

## How to add a new exclusion

1. Add it to the `WHERE NOT REGEXP_CONTAINS(...)` filter in `dbt/models/marts/gads_mcc.sql`
2. Record it in this file with:
   - pattern (exact string or regex)
   - reason / context
   - date + owner (optional but recommended)

