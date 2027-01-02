-- AG-024: 최소 거래 백엔드 초안. 신규 개발 DB 전용.
-- 운영 적용 전 실제 Supabase Auth / RLS 통합 검증 및 별도 승인 필요.
begin;

create schema gorae_private;
revoke all on schema gorae_private from public, anon, authenticated, service_role;
grant usage on schema gorae_private to authenticated, service_role;

-- 인증 식별자는 자기 계정 조회에만 사용한다. 고객/업체 역할은 서버가 관리한다.
create table public.gorae_accounts (
  user_id uuid primary key references auth.users(id) on delete restrict,
  account_kind text not null check (account_kind in ('customer', 'vendor')),
  status text not null check (status in ('pending', 'approved', 'suspended')),
  created_at timestamptz not null default now(),
  check (account_kind <> 'customer' or status <> 'pending')
);

-- 운영자가 확인한 품목만 활성화한다. 초기 데이터는 의도적으로 비워 둔다.
create table public.gorae_catalog (
  item_code text primary key check (item_code ~ '^[a-z0-9][a-z0-9_-]{0,63}$'),
  label text not null check (char_length(label) between 1 and 100),
  active boolean not null default false
);

-- 공개 요청 본문에는 소유자 식별값, 연락처, 세부 주소, 자유 입력 문자열이 없다.
create table public.gorae_requests (
  id uuid primary key default pg_catalog.gen_random_uuid(),
  item_code text not null references public.gorae_catalog(item_code) on delete restrict,
  region_code text not null check (region_code in (
    'seoul','busan','daegu','incheon','gwangju','daejeon','ulsan','sejong',
    'gyeonggi','gangwon','chungbuk','chungnam','jeonbuk','jeonnam',
    'gyeongbuk','gyeongnam','jeju','online'
  )),
  pricing_basis text not null check (pricing_basis in ('one_off','monthly')),
  quantity integer not null check (quantity between 1 and 9999),
  budget_min_krw bigint check (budget_min_krw between 0 and 1000000000000),
  budget_max_krw bigint check (budget_max_krw between 0 and 1000000000000),
  status text not null default 'open' check (status in ('open','selected','cancelled')),
  created_at timestamptz not null default now(),
  closed_at timestamptz,
  check (budget_min_krw is null or budget_max_krw is null or budget_min_krw <= budget_max_krw),
  check ((status = 'open' and closed_at is null) or (status <> 'open' and closed_at is not null))
);

create table gorae_private.request_owners (
  request_id uuid primary key references public.gorae_requests(id) on delete restrict,
  customer_id uuid not null references public.gorae_accounts(user_id) on delete restrict
);
create index request_owners_actor_idx on gorae_private.request_owners(customer_id, request_id);

create table gorae_private.invitations (
  request_id uuid not null references public.gorae_requests(id) on delete restrict,
  vendor_id uuid not null references public.gorae_accounts(user_id) on delete restrict,
  created_at timestamptz not null default now(),
  primary key (request_id, vendor_id)
);
create index invitations_actor_idx on gorae_private.invitations(vendor_id, request_id);

-- 견적은 실제 참여에만 생성된다. 모든 금액은 원화, 요청과 같은 과금 주기.
-- 세금 포함 여부 / 설치비는 별도 구조화하며 UI가 비교 기준을 명확하게 표시해야 한다.
create table public.gorae_quotes (
  id uuid primary key default pg_catalog.gen_random_uuid(),
  request_id uuid not null references public.gorae_requests(id) on delete restrict,
  amount_krw bigint not null check (amount_krw between 1 and 1000000000000),
  installation_fee_krw bigint not null check (installation_fee_krw between 0 and 1000000000000),
  vat_included boolean not null,
  warranty_months integer check (warranty_months between 0 and 1200),
  submitted_at timestamptz not null default now(),
  unique (request_id, id)
);

create table gorae_private.quote_owners (
  quote_id uuid primary key,
  request_id uuid not null,
  vendor_id uuid not null,
  foreign key (request_id, quote_id) references public.gorae_quotes(request_id, id) on delete restrict,
  foreign key (request_id, vendor_id) references gorae_private.invitations(request_id, vendor_id) on delete restrict,
  unique (request_id, vendor_id)
);
create index quote_owners_actor_idx on gorae_private.quote_owners(vendor_id, quote_id);

-- 고객의 선택만 기록한다. 선택은 계약 체결/결제/연락처 공개를 의미하지 않는다.
create table public.gorae_selections (
  request_id uuid primary key references public.gorae_requests(id) on delete restrict,
  quote_id uuid not null unique,
  selected_at timestamptz not null default now(),
  foreign key (request_id, quote_id) references public.gorae_quotes(request_id, id) on delete restrict
);

-- 인증 연락처는 Auth의 비공개 데이터에 유지한다. 직접 연락처 조회 API는 제공하지 않는다.
-- 애플리케이션의 역할 및 관계 판정용 관계표는 API 비노출 스키마에 유지한다.
-- 새 테이블 모두 접근권한을 초기화하고 읽기만 필요한 항목에 명시적으로 부여한다.
revoke all privileges on table
  public.gorae_accounts, public.gorae_catalog, public.gorae_requests,
  public.gorae_quotes, public.gorae_selections,
  gorae_private.request_owners, gorae_private.invitations, gorae_private.quote_owners
from public, anon, authenticated, service_role;

alter table public.gorae_accounts enable row level security;
alter table public.gorae_catalog enable row level security;
alter table public.gorae_requests enable row level security;
alter table public.gorae_quotes enable row level security;
alter table public.gorae_selections enable row level security;
alter table gorae_private.request_owners enable row level security;
alter table gorae_private.invitations enable row level security;
alter table gorae_private.quote_owners enable row level security;

grant select on public.gorae_catalog to anon, authenticated, service_role;
grant select on public.gorae_accounts, public.gorae_requests, public.gorae_quotes,
  public.gorae_selections to authenticated, service_role;
grant insert, update on public.gorae_catalog to service_role;

-- SECURITY DEFINER 도우미는 고정 search_path, 스키마 명시, 현재 인증 주체 기준으로만 판정.
-- private 테이블의 RLS 우회는 아래 고정된 소유자 함수에만 의도적으로 허용된다.
create function gorae_private.actor_verified() returns boolean
language sql stable security definer set search_path = ''
as $$
  select exists (
    select 1 from auth.users u
    where u.id = auth.uid()
      and (u.email_confirmed_at is not null or u.phone_confirmed_at is not null)
  );
$$;
create function gorae_private.actor_is(p_kind text) returns boolean
language sql stable security definer set search_path = ''
as $$
  select gorae_private.actor_verified()
    and exists (select 1 from public.gorae_accounts a
      where a.user_id = auth.uid() and a.account_kind = p_kind and a.status = 'approved');
$$;
create function gorae_private.owns_request(p_request_id uuid) returns boolean
language sql stable security definer set search_path = ''
as $$
  select gorae_private.actor_is('customer')
    and exists (select 1 from gorae_private.request_owners r
      where r.request_id = p_request_id and r.customer_id = auth.uid());
$$;
create function gorae_private.invited_to_request(p_request_id uuid) returns boolean
language sql stable security definer set search_path = ''
as $$
  select gorae_private.actor_is('vendor')
    and exists (select 1 from gorae_private.invitations i
      where i.request_id = p_request_id and i.vendor_id = auth.uid());
$$;
create function gorae_private.owns_quote(p_quote_id uuid) returns boolean
language sql stable security definer set search_path = ''
as $$
  select gorae_private.actor_is('vendor')
    and exists (select 1 from gorae_private.quote_owners q
      where q.quote_id = p_quote_id and q.vendor_id = auth.uid());
$$;

revoke all on function gorae_private.actor_verified(), gorae_private.actor_is(text),
  gorae_private.owns_request(uuid), gorae_private.invited_to_request(uuid),
  gorae_private.owns_quote(uuid) from public, anon, authenticated, service_role;
grant execute on function gorae_private.actor_verified(),
  gorae_private.owns_request(uuid), gorae_private.invited_to_request(uuid),
  gorae_private.owns_quote(uuid) to authenticated;

create policy gorae_catalog_public_read on public.gorae_catalog
  for select to anon, authenticated using (active);
create policy gorae_accounts_self_read on public.gorae_accounts
  for select to authenticated using (user_id = auth.uid() and gorae_private.actor_verified());
create policy gorae_requests_member_read on public.gorae_requests
  for select to authenticated using (
    gorae_private.owns_request(id) or gorae_private.invited_to_request(id)
  );
create policy gorae_quotes_member_read on public.gorae_quotes
  for select to authenticated using (
    gorae_private.owns_request(request_id) or gorae_private.owns_quote(id)
  );
create policy gorae_selections_member_read on public.gorae_selections
  for select to authenticated using (
    gorae_private.owns_request(request_id) or gorae_private.owns_quote(quote_id)
  );

-- 인증 후 첫 등록. 사용자가 기존 계정의 역할 또는 승인 상태를 변경할 수 없다.
create function public.gorae_register_customer() returns uuid
language plpgsql security definer set search_path = ''
as $$
declare v_id uuid := auth.uid();
begin
  if not gorae_private.actor_verified() then
    raise exception 'Verified authentication required' using errcode = '42501';
  end if;
  insert into public.gorae_accounts(user_id, account_kind, status)
    values (v_id, 'customer', 'approved') on conflict (user_id) do nothing;
  if not gorae_private.actor_is('customer') then
    raise exception 'Account role or status does not permit this action' using errcode = '42501';
  end if;
  return v_id;
end;
$$;

create function public.gorae_register_vendor() returns uuid
language plpgsql security definer set search_path = ''
as $$
declare v_id uuid := auth.uid();
begin
  if not gorae_private.actor_verified() then
    raise exception 'Verified authentication required' using errcode = '42501';
  end if;
  insert into public.gorae_accounts(user_id, account_kind, status)
    values (v_id, 'vendor', 'pending') on conflict (user_id) do nothing;
  if not exists (select 1 from public.gorae_accounts
    where user_id = v_id and account_kind = 'vendor' and status in ('pending','approved')) then
    raise exception 'Account role or status does not permit this action' using errcode = '42501';
  end if;
  return v_id;
end;
$$;

-- 승인과 배정은 trusted operator만 실행한다. 브라우저 API로 노출하지 않는다.
create function gorae_private.approve_vendor(p_vendor_id uuid) returns void
language plpgsql security definer set search_path = ''
as $$
begin
  update public.gorae_accounts set status = 'approved'
    where user_id = p_vendor_id and account_kind = 'vendor' and status = 'pending';
  if not found then
    raise exception 'Pending vendor not found' using errcode = '22023';
  end if;
end;
$$;

create function gorae_private.invite_vendor(p_request_id uuid, p_vendor_id uuid) returns void
language plpgsql security definer set search_path = ''
as $$
begin
  perform 1 from public.gorae_requests
    where id = p_request_id and status = 'open' for update;
  if not found then raise exception 'Open request required' using errcode = '22023'; end if;
  perform 1 from public.gorae_accounts
    where user_id = p_vendor_id and account_kind = 'vendor' and status = 'approved'
    for share;
  if not found then raise exception 'Approved vendor required' using errcode = '22023'; end if;
  insert into gorae_private.invitations(request_id, vendor_id)
    values (p_request_id, p_vendor_id) on conflict do nothing;
end;
$$;

create function public.gorae_create_request(p_item_code text, p_region_code text,
  p_pricing_basis text, p_quantity integer, p_budget_min_krw bigint, p_budget_max_krw bigint)
returns uuid language plpgsql security definer set search_path = ''
as $$
declare v_request_id uuid;
begin
  if not gorae_private.actor_is('customer') then
    raise exception 'Approved customer required' using errcode = '42501';
  end if;
  perform 1 from public.gorae_catalog where item_code = p_item_code and active for share;
  if not found then raise exception 'Active catalog item required' using errcode = '22023'; end if;
  insert into public.gorae_requests(item_code, region_code, pricing_basis, quantity,
    budget_min_krw, budget_max_krw)
    values (p_item_code, p_region_code, p_pricing_basis, p_quantity,
      p_budget_min_krw, p_budget_max_krw) returning id into v_request_id;
  insert into gorae_private.request_owners(request_id, customer_id)
    values (v_request_id, auth.uid());
  return v_request_id;
end;
$$;

create function public.gorae_submit_quote(p_request_id uuid, p_amount_krw bigint,
  p_installation_fee_krw bigint, p_vat_included boolean, p_warranty_months integer)
returns uuid language plpgsql security definer set search_path = ''
as $$
declare v_quote_id uuid;
begin
  if not gorae_private.invited_to_request(p_request_id) then
    raise exception 'Approved invited vendor required' using errcode = '42501';
  end if;
  perform 1 from public.gorae_requests
    where id = p_request_id and status = 'open' for update;
  if not found then raise exception 'Open request required' using errcode = '22023'; end if;
  if exists (select 1 from gorae_private.quote_owners
    where request_id = p_request_id and vendor_id = auth.uid()) then
    raise exception 'One proposal per vendor and request' using errcode = '23505';
  end if;
  insert into public.gorae_quotes(request_id, amount_krw, installation_fee_krw,
    vat_included, warranty_months)
    values (p_request_id, p_amount_krw, p_installation_fee_krw,
      p_vat_included, p_warranty_months) returning id into v_quote_id;
  insert into gorae_private.quote_owners(quote_id, request_id, vendor_id)
    values (v_quote_id, p_request_id, auth.uid());
  return v_quote_id;
end;
$$;

-- 동일 요청의 상태 전이는 행 잠금으로 직렬화한다. 선택한 입찰의 소유자와 승인 여부 재검증.
create function public.gorae_select_quote(p_request_id uuid, p_quote_id uuid)
returns uuid language plpgsql security definer set search_path = ''
as $$
begin
  if not gorae_private.owns_request(p_request_id) then
    raise exception 'Request owner required' using errcode = '42501';
  end if;
  perform 1 from public.gorae_requests
    where id = p_request_id and status = 'open' for update;
  if not found then raise exception 'Open request required' using errcode = '22023'; end if;
  perform 1 from gorae_private.quote_owners q
    join public.gorae_accounts a on a.user_id = q.vendor_id
    where q.request_id = p_request_id and q.quote_id = p_quote_id
      and a.account_kind = 'vendor' and a.status = 'approved'
    for share of a;
  if not found then raise exception 'Eligible quote for this request required' using errcode = '22023'; end if;
  insert into public.gorae_selections(request_id, quote_id) values (p_request_id, p_quote_id);
  update public.gorae_requests set status = 'selected', closed_at = now() where id = p_request_id;
  return p_quote_id;
end;
$$;

create function public.gorae_cancel_request(p_request_id uuid) returns void
language plpgsql security definer set search_path = ''
as $$
begin
  if not gorae_private.owns_request(p_request_id) then
    raise exception 'Request owner required' using errcode = '42501';
  end if;
  update public.gorae_requests set status = 'cancelled', closed_at = now()
    where id = p_request_id and status = 'open';
  if not found then raise exception 'Open request required' using errcode = '22023'; end if;
end;
$$;

revoke all on function
  public.gorae_register_customer(), public.gorae_register_vendor(),
  public.gorae_create_request(text,text,text,integer,bigint,bigint),
  public.gorae_submit_quote(uuid,bigint,bigint,boolean,integer),
  public.gorae_select_quote(uuid,uuid), public.gorae_cancel_request(uuid),
  gorae_private.approve_vendor(uuid), gorae_private.invite_vendor(uuid,uuid)
from public, anon, authenticated, service_role;

grant execute on function
  public.gorae_register_customer(), public.gorae_register_vendor(),
  public.gorae_create_request(text,text,text,integer,bigint,bigint),
  public.gorae_submit_quote(uuid,bigint,bigint,boolean,integer),
  public.gorae_select_quote(uuid,uuid), public.gorae_cancel_request(uuid)
to authenticated;
grant execute on function gorae_private.approve_vendor(uuid),
  gorae_private.invite_vendor(uuid,uuid) to service_role;

commit;
