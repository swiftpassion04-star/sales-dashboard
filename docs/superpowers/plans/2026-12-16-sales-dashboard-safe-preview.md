# Sales Dashboard safe preview

Base: a019f37. Develop with mock data and isolated databases only. No push to main, no live database access, no migration apply, no changes to Google Sheets or permissions. This project does not include Return Evidence or CRM V2.

1. Reporting: prove cross-limit totals and independent lazy exports using fixtures. Keep current reporting scope, identifiers, Bangkok dates, UI paging and order permissions. Measure opening, search, and order form/save separately; do not weaken checks or claim live speed results from local fixtures.
2. Catalog: EDITOR-only Sheets preview/apply; authenticated read-only source and stable variant identity. Dry run and collision/permission tests. Never touch historical manual/order/raw rows. Validate thumbnail handling and permissions, preserve last known good data, and report live activation prerequisites separately.
3. Customer workflow: retire the standalone Follow-up UI and redirect old entry points to Customers, without touching data or changing the existing 0/1/2/3/RESET form and payload. Add a reversible opt-in for legacy navigation and verify both entry points. Keep manual order entry, customer detail, and roles.
4. Integration: compile and run the existing suite plus tests for all three tasks. Review diff/permissions; deliver a preview artifact or non-deploying review branch. Confirm rollout separately if it could interrupt employees.
