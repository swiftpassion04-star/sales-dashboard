-- Opt-in for staging/approved release only; no backfill or order changes.
create table if not exists public.crm_catalog_sheet_bindings (
  source_key text primary key,
  product_id bigint not null unique references public.crm_product_options(id) on delete cascade
);
