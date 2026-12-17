-- Vendor Purchase Requisition (PR) app — PostgreSQL schema (Replit's built-in database)
-- The app runs this file by itself on startup (backend/repo.py). It is safe to re-run.

-- ---------------------------------------------------------------------------
-- SETTINGS: every preset value lives here, never in code.
-- ---------------------------------------------------------------------------
create table if not exists settings (
  key         text primary key,
  value       text not null,
  label       text,
  updated_at  timestamptz not null default now()
);

insert into settings (key, value, label) values
  ('vendor.responsible_department',     'NIAT_tutors',      'Vendor: Responsible Department'),
  ('vendor.country_region_code',        'IN',               'Vendor: Country/Region Code'),
  ('vendor.gen_bus_posting_group',      'Creditor',         'Vendor: Gen. Bus. Posting Group'),
  ('vendor.vendor_posting_group',       'Non MSME',         'Vendor: Vendor Posting Group'),
  ('pr.responsible_department_general', 'NIAT_tutors',      'PR: Responsible Department (General)'),
  ('pr.program_code',                   'NIAT',             'PR: Program Code'),
  ('pr.sub_program_code',               'NIAT 352',         'PR: Sub-program / Product Code'),
  ('pr.responsible_department_invoice', 'NIAT_tutors',      'PR: Responsible Department (Invoice Details)'),
  ('pr.beneficiary_department',         'NIAT_tutors',      'PR: Beneficiary Department'),
  ('pr.ship_to_location',               'HBT',              'PR: Shipping and Payment — Location Code'),
  ('pr.pay_to',                         'Default (Vendor)', 'PR: Pay-to'),
  ('pr.expense_type',                   'OPEX',             'PR Details: Expense Type'),
  ('pr.po_line_type',                   'G/L Account',      'Required PO Details: Type'),
  ('pr.po_location_code',               'HBT',              'Required PO Details: Location Code'),
  ('pr.gst_group_code',                 'S18',              'Required PO Details: GST Group Code (set S18, set type, then clear)'),
  ('pr.gst_group_type',                 'Service',          'Required PO Details: GST Group Type'),
  ('pr.included_in_budget',             'Yes',              'PR Details: Included in Budget'),
  ('gst_vendor_type.Individual',        'Unregistered',     'GST Vendor Type when Partner Type is Individual'),
  ('gst_vendor_type.Company',           'Registered',       'GST Vendor Type when Partner Type is Company'),
  ('payment_terms.Invoice',             '100% payment after service / goods delivered', 'Payment Terms when PR Type is Invoice'),
  ('payment_terms.Quotation',           '100% advance payment',                         'Payment Terms when PR Type is Quotation'),
  ('payment_terms.E-commerce',          '',                                             'Payment Terms when PR Type is E-commerce (blank = choose on the form)'),
  ('ocr.confidence_threshold',          '0.85',             'OCR values below this confidence are marked amber'),
  ('invoice.company_gstins',            '',                 'Our own GSTINs (comma-separated) to ignore on vendor invoices'),
  ('approval.budget_team_email',       'harini.v@nxtwave.co.in',          'Approvals: who is emailed for the budget line number (their replies are read)'),
  ('approval.manager_email',            'dharavath.jayanth@nxtwave.co.in', 'Approvals: HOD / manager who approves or rejects PRs'),
  ('invoice.company_names',             'NxtWave, NIAT',    'Our own company names (comma-separated), so they are never read as the vendor''s company'),
  ('aadhaar.require_masked',            'false',            'true = reject an Aadhaar that shows the full number; false = accept it, keep only the last 4 digits')
on conflict (key) do nothing;

-- Fill the approval addresses in databases created before they were known (never overwrites a value set later).
update settings set value = 'harini.v@nxtwave.co.in'
  where key = 'approval.budget_team_email' and value = '';
update settings set value = 'dharavath.jayanth@nxtwave.co.in'
  where key = 'approval.manager_email' and value = '';

-- Spec v3 (9 Dec 2026): shipping Location Code is HBT. Only replaces the old default, never a value you set.
update settings set value = 'HBT', label = 'PR: Shipping and Payment — Location Code'
where key = 'pr.ship_to_location' and value = 'Brigade Towers';

-- ---------------------------------------------------------------------------
-- VENDOR CARD
-- ---------------------------------------------------------------------------
create table if not exists vendors (
  id                       uuid primary key default gen_random_uuid(),
  vendor_no                text,                                   -- entered later by purchasing
  vendor_name              text not null,
  pan                      text not null unique check (pan ~ '^[A-Z]{5}[0-9]{4}[A-Z]$'),
  responsible_department   text not null,
  address                  text not null check (char_length(address) <= 100),
  address_2                text check (char_length(address_2) <= 50),
  city                     text not null,
  post_code                text not null check (post_code ~ '^[1-9][0-9]{5}$'),
  country_region_code      text not null,
  phone_no                 text not null check (phone_no ~ '^[6-9][0-9]{9}$'),
  email                    text not null,
  gen_bus_posting_group    text not null,
  vendor_posting_group     text not null,
  partner_type             text not null check (partner_type in ('Individual', 'Company')),
  preferred_bank_account_id uuid,                                  -- FK added below
  aadhaar_last4            char(4) check (aadhaar_last4 ~ '^[0-9]{4}$'),  -- never the full number
  field_meta               jsonb not null default '{}'::jsonb,     -- per-field source / confidence / confirmed
  created_at               timestamptz not null default now(),
  updated_at               timestamptz not null default now()
);

-- ---------------------------------------------------------------------------
-- VENDOR BANK ACCOUNT
-- ---------------------------------------------------------------------------
create table if not exists vendor_bank_accounts (
  id                    uuid primary key default gen_random_uuid(),
  vendor_id             uuid not null references vendors(id) on delete cascade,
  code                  text,                                      -- meaning not yet confirmed
  bank_account_no       text not null check (bank_account_no ~ '^[0-9]{9,18}$'),
  ifsc_code             text not null check (ifsc_code ~ '^[A-Z]{4}0[A-Z0-9]{6}$'),
  account_holder_name   text not null,
  bank_branch_no        text,
  bank_address          text not null,
  account_holder_email  text,
  field_meta            jsonb not null default '{}'::jsonb,
  created_at            timestamptz not null default now(),
  unique (vendor_id, bank_account_no)
);

alter table vendors add column if not exists preferred_bank_account_code text;  -- as shown/edited on the form

do $$ begin
  alter table vendors
    add constraint vendors_preferred_bank_fk
    foreign key (preferred_bank_account_id) references vendor_bank_accounts(id) on delete set null;
exception when duplicate_object then null; end $$;

-- ---------------------------------------------------------------------------
-- PR REQUEST
-- ---------------------------------------------------------------------------
create table if not exists purchase_requisitions (
  id                              uuid primary key default gen_random_uuid(),
  vendor_id                       uuid not null references vendors(id),
  bank_account_id                 uuid not null references vendor_bank_accounts(id),
  -- snapshot copied from the vendor at submit time
  vendor_name                     text not null,
  vendor_address                  text not null,
  vendor_contact                  text not null,
  responsible_department_general  text not null,
  amount                          numeric(14,2) not null check (amount > 0),
  invoice_number                  text not null,
  invoice_date                    date not null,
  gst_number                      text check (gst_number ~ '^[0-9]{2}[A-Z]{5}[0-9]{4}[A-Z][1-9A-Z]Z[0-9A-Z]$'),
  gst_rate                        numeric(5,2) check (gst_rate > 0 and gst_rate <= 28),
  gst_amount                      numeric(14,2) check (gst_amount > 0),
  purpose                         text not null,
  program_code                    text not null,
  sub_program_code                text not null,
  responsible_department_invoice  text not null,
  beneficiary_department          text not null,
  ship_to_location                text not null,
  pay_to                          text not null,
  status                          text not null default 'Submitted',
  field_meta                      jsonb not null default '{}'::jsonb,
  created_at                      timestamptz not null default now(),
  -- GST fields: all three or none
  constraint gst_all_or_none check (
    (gst_number is null and gst_rate is null and gst_amount is null) or
    (gst_number is not null and gst_rate is not null and gst_amount is not null)
  )
);

-- Fields added in spec v3 (PR Details, Required PO Details, GST Vendor Type).
-- Nullable so the file can be re-run on a table that already has rows; the server requires them on submit.
alter table purchase_requisitions
  add column if not exists pr_type                  text,
  add column if not exists budget_line_no           text,
  add column if not exists preferred_bank_account   text,
  add column if not exists purchase_request_amount  numeric(14,2),
  add column if not exists payment_terms            text,
  add column if not exists start_date               date,
  add column if not exists end_date                 date,
  add column if not exists expense_type             text,
  add column if not exists service_delivered        text,
  add column if not exists service_delivered_remark text,
  add column if not exists po_line_type             text,
  add column if not exists gl_account_no            text,
  add column if not exists po_description           text,
  add column if not exists po_location_code         text,
  add column if not exists quantity                 numeric(12,2),
  add column if not exists line_amount_excl_vat     numeric(14,2),
  add column if not exists gst_group_code           text,
  add column if not exists gst_group_type           text,
  add column if not exists gst_vendor_type          text,
  -- spec v4
  add column if not exists invoice_received_date    date,
  add column if not exists included_in_budget       text,
  add column if not exists budget_period            text,
  add column if not exists payment_nature           text;

-- Approval workflow (Dec 2026). status: Submitted -> Awaiting budget line -> Awaiting approval -> Approved / Rejected
alter table purchase_requisitions
  add column if not exists requester_name           text,
  add column if not exists requester_email          text,
  add column if not exists ref                      text unique,   -- short code in email subjects, e.g. [PR 7F3K2Q9A]
  add column if not exists approval_token           text unique,   -- secret part of the manager's Approve / Reject link
  add column if not exists status_note              text,          -- e.g. why an email could not be sent
  add column if not exists budget_reply             text,          -- the budget team's reply, as received
  add column if not exists budget_requested_at      timestamptz,
  add column if not exists budget_received_at       timestamptz,
  add column if not exists approval_requested_at    timestamptz,
  add column if not exists decided_at               timestamptz,
  add column if not exists decided_by               text,
  add column if not exists decision_note            text;

-- What happened to each PR, in order (emails sent, replies read, decisions).
create table if not exists pr_events (
  id          bigserial primary key,
  pr_id       uuid not null references purchase_requisitions(id) on delete cascade,
  at          timestamptz not null default now(),
  kind        text not null,
  detail      text
);
create index if not exists pr_events_pr on pr_events (pr_id, at);

-- Small key/value store for the app itself (e.g. up to when the mailbox was read).
create table if not exists app_state (
  key    text primary key,
  value  text not null
);

do $$ begin
  alter table purchase_requisitions
    add constraint pr_dates_in_order check (end_date is null or start_date is null or end_date >= start_date);
exception when duplicate_object then null; end $$;

-- ---------------------------------------------------------------------------
-- DOCUMENTS (Aadhaar images are processed in memory and never stored)
-- ---------------------------------------------------------------------------
create table if not exists documents (
  id            uuid primary key default gen_random_uuid(),
  vendor_id     uuid references vendors(id) on delete cascade,
  pr_id         uuid references purchase_requisitions(id) on delete cascade,
  doc_type      text not null check (doc_type in ('pan', 'passbook', 'invoice')),
  storage_path  text not null,
  mime_type     text not null,
  size_bytes    integer not null,
  created_at    timestamptz not null default now()
);

-- The uploaded files themselves are kept in Replit App Storage (or data/uploads/ on a PC);
-- storage_path above is their name there.

-- ---------------------------------------------------------------------------
-- submit_pr: writes vendor + bank account + PR + documents in ONE transaction.
-- Vendor is matched on PAN (updated if it already exists; vendor_no is kept).
-- ---------------------------------------------------------------------------
create or replace function submit_pr(p jsonb)
returns jsonb
language plpgsql
security definer
set search_path = public
as $$
declare
  v jsonb := p->'vendor';
  b jsonb := p->'bank';
  r jsonb := p->'pr';
  v_id uuid;
  b_id uuid;
  pr_id uuid;
  d jsonb;
begin
  insert into vendors (
    vendor_name, pan, responsible_department, address, address_2, city, post_code,
    country_region_code, phone_no, email, gen_bus_posting_group, vendor_posting_group,
    partner_type, aadhaar_last4, field_meta, vendor_no, preferred_bank_account_code
  ) values (
    v->>'vendor_name', v->>'pan', v->>'responsible_department', v->>'address',
    nullif(v->>'address_2', ''), v->>'city', v->>'post_code', v->>'country_region_code',
    v->>'phone_no', v->>'email', v->>'gen_bus_posting_group', v->>'vendor_posting_group',
    v->>'partner_type', nullif(v->>'aadhaar_last4', ''), coalesce(v->'field_meta', '{}'::jsonb),
    nullif(v->>'vendor_no', ''), nullif(v->>'preferred_bank_account_code', '')
  )
  on conflict (pan) do update set
    vendor_name = excluded.vendor_name,
    responsible_department = excluded.responsible_department,
    address = excluded.address, address_2 = excluded.address_2,
    city = excluded.city, post_code = excluded.post_code,
    country_region_code = excluded.country_region_code,
    phone_no = excluded.phone_no, email = excluded.email,
    gen_bus_posting_group = excluded.gen_bus_posting_group,
    vendor_posting_group = excluded.vendor_posting_group,
    partner_type = excluded.partner_type,
    aadhaar_last4 = coalesce(excluded.aadhaar_last4, vendors.aadhaar_last4),
    vendor_no = coalesce(excluded.vendor_no, vendors.vendor_no),
    preferred_bank_account_code = excluded.preferred_bank_account_code,
    field_meta = excluded.field_meta,
    updated_at = now()
  returning id into v_id;

  insert into vendor_bank_accounts (
    vendor_id, code, bank_account_no, ifsc_code, account_holder_name,
    bank_branch_no, bank_address, account_holder_email, field_meta
  ) values (
    v_id, nullif(b->>'code', ''), b->>'bank_account_no', b->>'ifsc_code',
    b->>'account_holder_name', nullif(b->>'bank_branch_no', ''), b->>'bank_address',
    nullif(b->>'account_holder_email', ''), coalesce(b->'field_meta', '{}'::jsonb)
  )
  on conflict (vendor_id, bank_account_no) do update set
    code = excluded.code, ifsc_code = excluded.ifsc_code,
    account_holder_name = excluded.account_holder_name,
    bank_branch_no = excluded.bank_branch_no, bank_address = excluded.bank_address,
    account_holder_email = excluded.account_holder_email,
    field_meta = excluded.field_meta
  returning id into b_id;

  update vendors set preferred_bank_account_id = b_id where id = v_id;

  insert into purchase_requisitions (
    vendor_id, bank_account_id, vendor_name, vendor_address, vendor_contact,
    responsible_department_general, amount, invoice_number, invoice_date,
    gst_number, gst_rate, gst_amount, purpose, program_code, sub_program_code,
    responsible_department_invoice, beneficiary_department, ship_to_location, pay_to, field_meta,
    pr_type, budget_line_no, preferred_bank_account, purchase_request_amount, payment_terms,
    start_date, end_date, expense_type, service_delivered, service_delivered_remark,
    po_line_type, gl_account_no, po_description, po_location_code, quantity,
    line_amount_excl_vat, gst_group_code, gst_group_type, gst_vendor_type,
    invoice_received_date, included_in_budget, budget_period, payment_nature,
    requester_name, requester_email
  ) values (
    v_id, b_id, r->>'vendor_name', r->>'vendor_address', r->>'vendor_contact',
    r->>'responsible_department_general', (r->>'amount')::numeric, r->>'invoice_number',
    (r->>'invoice_date')::date, nullif(r->>'gst_number', ''),
    nullif(r->>'gst_rate', '')::numeric, nullif(r->>'gst_amount', '')::numeric,
    r->>'purpose', r->>'program_code', r->>'sub_program_code',
    r->>'responsible_department_invoice', r->>'beneficiary_department',
    r->>'ship_to_location', r->>'pay_to', coalesce(r->'field_meta', '{}'::jsonb),
    r->>'pr_type', nullif(r->>'budget_line_no', ''), r->>'preferred_bank_account',
    (r->>'purchase_request_amount')::numeric, r->>'payment_terms',
    (r->>'start_date')::date, (r->>'end_date')::date, r->>'expense_type',
    r->>'service_delivered', r->>'service_delivered_remark',
    r->>'po_line_type', nullif(r->>'gl_account_no', ''), r->>'po_description', r->>'po_location_code',
    (r->>'quantity')::numeric, (r->>'line_amount_excl_vat')::numeric,
    r->>'gst_group_code', r->>'gst_group_type', r->>'gst_vendor_type',
    (r->>'invoice_received_date')::date, nullif(r->>'included_in_budget', ''),
    nullif(r->>'budget_period', ''), r->>'payment_nature',
    nullif(r->>'requester_name', ''), nullif(r->>'requester_email', '')
  )
  returning id into pr_id;

  for d in select * from jsonb_array_elements(coalesce(p->'documents', '[]'::jsonb)) loop
    insert into documents (vendor_id, pr_id, doc_type, storage_path, mime_type, size_bytes)
    values (v_id, pr_id, d->>'doc_type', d->>'storage_path', d->>'mime_type', (d->>'size_bytes')::int);
  end loop;

  return jsonb_build_object('vendor_id', v_id, 'bank_account_id', b_id, 'pr_id', pr_id);
end;
$$;

revoke all on function submit_pr(jsonb) from public;
