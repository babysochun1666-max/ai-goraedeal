-- AG-032: 선택 이후 내부 채팅 후속 마이그레이션. 신규 개발 DB 전용.
--
-- 의존성: AG-024 핵심 백엔드(PR #9, supabase/migrations/20270102000100_ag024_core_backend.sql)가 먼저 적용돼 있어야 한다.
--   - public.gorae_accounts / gorae_catalog / gorae_requests / gorae_quotes / gorae_selections
--   - gorae_private.request_owners / invitations / quote_owners
--   - gorae_private.actor_is(text) / owns_request(uuid) / invited_to_request(uuid) / owns_quote(uuid)
-- 이 파일은 위 기존 객체를 변경·삭제하지 않고 새 테이블 2개·함수·RLS 정책만 추가한다.
-- 운영 Supabase 프로젝트에 적용하기 전 실제 Auth JWT·PostgREST·Realtime 통합 검증과 별도 승인 필요.
begin;

-- ---------------------------------------------------------------------------
-- 0. 의존성 사전 확인 (AG-024 없이 단독 적용 금지)
-- ---------------------------------------------------------------------------
do $$
begin
  if to_regclass('public.gorae_accounts') is null
     or to_regclass('public.gorae_requests') is null
     or to_regclass('public.gorae_quotes') is null
     or to_regclass('public.gorae_selections') is null
     or to_regclass('gorae_private.request_owners') is null
     or to_regclass('gorae_private.quote_owners') is null
     or to_regclass('gorae_private.invitations') is null
     or to_regprocedure('gorae_private.actor_is(text)') is null
     or to_regprocedure('gorae_private.owns_request(uuid)') is null
     or to_regprocedure('gorae_private.actor_verified()') is null then
    raise exception 'AG-032 requires AG-024 core backend (PR #9, 20270102000100_ag024_core_backend.sql) to be applied first'
      using errcode = '42P01';
  end if;
end $$;

-- ---------------------------------------------------------------------------
-- 1. 테이블 — 신원 컬럼 없음. 방은 '선택 완료된 요청' 1건당 1개만 존재할 수 있다.
--    고객/업체가 누구인지는 gorae_private 관계표(request_owners, quote_owners, selections)로만 판정한다.
-- ---------------------------------------------------------------------------
create table public.gorae_chat_rooms (
  request_id uuid primary key references public.gorae_selections(request_id) on delete restrict,
  created_at timestamptz not null default now(),
  last_message_at timestamptz
);

-- 메시지: 발신자 식별값(user_id) 대신 방 안에서의 역할(customer/vendor)만 저장한다.
-- 같은 발신자의 client_msg_id 재시도는 멱등(같은 행)으로 수렴한다.
create table public.gorae_chat_messages (
  id uuid primary key default pg_catalog.gen_random_uuid(),
  seq bigint generated always as identity unique,
  request_id uuid not null references public.gorae_chat_rooms(request_id) on delete restrict,
  sender_role text not null check (sender_role in ('customer', 'vendor')),
  client_msg_id text not null check (client_msg_id ~ '^[A-Za-z0-9_-]{8,64}$'),
  body text not null check (
    char_length(body) between 1 and 1000
    and btrim(body) <> ''
    and body !~ E'[\x01-\x08\x0B\x0C\x0E-\x1F\x7F]'
  ),
  created_at timestamptz not null default now(),
  unique (request_id, sender_role, client_msg_id)
);
create index gorae_chat_messages_room_seq_idx on public.gorae_chat_messages(request_id, seq);

revoke all privileges on table public.gorae_chat_rooms, public.gorae_chat_messages
  from public, anon, authenticated, service_role;

alter table public.gorae_chat_rooms enable row level security;
alter table public.gorae_chat_messages enable row level security;

-- 읽기만 직접 허용(SELECT + RLS). INSERT/UPDATE/DELETE 권한은 누구에게도 주지 않고 아래 RPC(SECURITY DEFINER)로만 수행한다.
grant select on public.gorae_chat_rooms, public.gorae_chat_messages to authenticated, service_role;

-- ---------------------------------------------------------------------------
-- 2. 비공개 판정 함수 (고정 search_path, 스키마 명시, 현재 인증 주체 기준)
-- ---------------------------------------------------------------------------
-- 선택 완료된 요청의 채팅 구성원 판정: 승인된 고객(요청 소유자) 또는 선택된 견적의 승인 업체만.
-- 미선정 업체·타 고객·정지/미승인 업체·미인증 계정·anon 은 모두 null 이 된다.
create function gorae_private.chat_member_role(p_request_id uuid) returns text
language sql stable security definer set search_path = ''
as $$
  select case
    when p_request_id is null then null
    when gorae_private.owns_request(p_request_id)
      then case when exists (select 1 from public.gorae_selections s where s.request_id = p_request_id)
                then 'customer' else null end
    when gorae_private.actor_is('vendor')
      then case when exists (
                  select 1
                  from public.gorae_selections s
                  join gorae_private.quote_owners q
                    on q.request_id = s.request_id and q.quote_id = s.quote_id
                  where s.request_id = p_request_id
                    and q.vendor_id = auth.uid())
                then 'vendor' else null end
    else null
  end;
$$;

-- 직거래 유도 최소 가드: 이메일·URL/도메인·전화번호(휴대폰/지역번호)·10자리 이상 연속 숫자·계좌 형태·외부 메신저 키워드.
-- 숫자는 메시지 전체를 이어 붙이지 않고 전화/계좌 형태 토막별로만 판정해 금액·날짜·기간이 섞인 정상 본문의 오탐을 피한다.
-- 난독화(공일공, 특이 구분자 등)를 완전히 막지는 못한다. 최종 차단은 애플리케이션 신고·운영 정책과 함께 검토한다.
create function gorae_private.chat_contact_blocked(p_body text) returns boolean
language sql immutable security definer set search_path = ''
as $$
  select case
    when p_body is null then false
    when p_body ~* '[a-z0-9._%+-]+@[a-z0-9.-]+\.[a-z]{2,}' then true
    when p_body ~* '(https?://|www\.|[a-z0-9-]+\.(com|net|org|kr|io|ly|me|app|shop)([^a-z0-9]|$))' then true
    when p_body ~ '(^|[^0-9])01[016789][ .-]?[0-9]{3,4}[ .-]?[0-9]{4}([^0-9]|$)' then true
    when p_body ~ '(^|[^0-9])0[2-9][0-9]?[ .-]?[0-9]{3,4}[ .-]?[0-9]{4}([^0-9]|$)' then true
    when p_body ~ '[0-9]{10,}' then true
    when p_body ~ '(^|[^0-9])[0-9]{2,6}-[0-9]{2,6}-[0-9]{4,8}([^0-9]|$)' then true
    when p_body ~* '(카카오톡|카톡|오픈채팅|텔레그램|왓츠앱|위챗|직거래|계좌이체|현금거래|현금 거래)' then true
    else false
  end;
$$;

revoke all on function gorae_private.chat_member_role(uuid), gorae_private.chat_contact_blocked(text)
  from public, anon, authenticated, service_role;
-- chat_member_role 은 RLS 정책에서 호출되므로 authenticated 에게만 실행 권한을 준다(자기 자신의 역할만 반환).
grant execute on function gorae_private.chat_member_role(uuid) to authenticated, service_role;
-- chat_contact_blocked 는 SECURITY DEFINER RPC 내부에서만 사용한다(클라이언트 직접 실행 불가).

-- ---------------------------------------------------------------------------
-- 3. RLS 정책 — 구성원에게만 읽기 허용 (방·메시지 각 1개)
-- ---------------------------------------------------------------------------
create policy gorae_chat_rooms_member_read on public.gorae_chat_rooms
  for select to authenticated using (gorae_private.chat_member_role(request_id) is not null);
create policy gorae_chat_messages_member_read on public.gorae_chat_messages
  for select to authenticated using (gorae_private.chat_member_role(request_id) is not null);

-- ---------------------------------------------------------------------------
-- 4. RPC — 방 열기(자동 연결) / 메시지 전송 / 조회
-- ---------------------------------------------------------------------------
-- 선택 완료된 요청의 구성원이 처음 호출할 때 방을 자동 생성한다(멱등).
create function public.gorae_chat_open(p_request_id uuid) returns uuid
language plpgsql security definer set search_path = ''
as $$
declare v_role text;
begin
  if p_request_id is null then
    raise exception 'Request id required' using errcode = '22023';
  end if;
  v_role := gorae_private.chat_member_role(p_request_id);
  if v_role is null then
    raise exception 'Selected chat member required' using errcode = '42501';
  end if;
  insert into public.gorae_chat_rooms(request_id) values (p_request_id)
    on conflict (request_id) do nothing;
  return p_request_id;
end;
$$;

-- 메시지 전송. 같은 발신자의 같은 client_msg_id + 같은 본문 재시도는 기존 메시지 id를 반환(멱등).
-- 같은 client_msg_id로 다른 본문을 보내면 22023 으로 거부한다.
create function public.gorae_chat_send(p_request_id uuid, p_client_msg_id text, p_body text)
returns uuid
language plpgsql security definer set search_path = ''
as $$
declare
  v_role text;
  v_body text := btrim(coalesce(p_body, ''));
  v_msg public.gorae_chat_messages%rowtype;
  v_id uuid;
  v_now timestamptz := clock_timestamp();
begin
  if p_request_id is null then
    raise exception 'Request id required' using errcode = '22023';
  end if;
  v_role := gorae_private.chat_member_role(p_request_id);
  if v_role is null then
    raise exception 'Selected chat member required' using errcode = '42501';
  end if;
  if p_client_msg_id is null or p_client_msg_id !~ '^[A-Za-z0-9_-]{8,64}$' then
    raise exception 'Valid client message id required' using errcode = '22023';
  end if;
  if v_body = '' or char_length(v_body) > 1000 then
    raise exception 'Message body must be 1..1000 characters' using errcode = '22023';
  end if;
  if v_body ~ E'[\x01-\x08\x0B\x0C\x0E-\x1F\x7F]' then
    raise exception 'Control characters are not allowed' using errcode = '22023';
  end if;
  if gorae_private.chat_contact_blocked(v_body) then
    raise exception 'Contact details or off-platform links are not allowed in chat' using errcode = '22023';
  end if;

  insert into public.gorae_chat_rooms(request_id) values (p_request_id)
    on conflict (request_id) do nothing;
  -- 같은 방의 전송을 행 잠금으로 직렬화한다.
  perform 1 from public.gorae_chat_rooms where request_id = p_request_id for update;

  select m.* into v_msg
    from public.gorae_chat_messages m
   where m.request_id = p_request_id and m.sender_role = v_role and m.client_msg_id = p_client_msg_id;
  if found then
    if v_msg.body = v_body then
      return v_msg.id;
    end if;
    raise exception 'client message id already used with different content' using errcode = '22023';
  end if;

  insert into public.gorae_chat_messages(request_id, sender_role, client_msg_id, body, created_at)
    values (p_request_id, v_role, p_client_msg_id, v_body, v_now)
    returning id into v_id;
  update public.gorae_chat_rooms set last_message_at = v_now where request_id = p_request_id;
  return v_id;
exception
  when unique_violation then
    -- 동시 재시도로 유니크 충돌이 나면 같은 내용일 때만 기존 메시지로 수렴한다.
    select m.* into v_msg
      from public.gorae_chat_messages m
     where m.request_id = p_request_id and m.sender_role = v_role and m.client_msg_id = p_client_msg_id;
    if found and v_msg.body = v_body then
      return v_msg.id;
    end if;
    raise;
end;
$$;

-- 메시지 조회. p_after_id 이후(커서 기준 메시지보다 뒤)만 발신 순번(seq) 순으로 반환한다.
create function public.gorae_chat_list(p_request_id uuid, p_after_id uuid default null, p_limit integer default 50)
returns table (id uuid, sender_role text, client_msg_id text, body text, created_at timestamptz)
language plpgsql stable security definer set search_path = ''
as $$
declare
  v_role text;
  v_limit integer := coalesce(p_limit, 50);
  v_cur_seq bigint;
begin
  if p_request_id is null then
    raise exception 'Request id required' using errcode = '22023';
  end if;
  v_role := gorae_private.chat_member_role(p_request_id);
  if v_role is null then
    raise exception 'Selected chat member required' using errcode = '42501';
  end if;
  if v_limit < 1 or v_limit > 100 then
    raise exception 'Limit must be between 1 and 100' using errcode = '22023';
  end if;
  if p_after_id is not null then
    select c.seq into v_cur_seq
      from public.gorae_chat_messages c
     where c.id = p_after_id and c.request_id = p_request_id;
    if not found then
      raise exception 'Cursor message not found in this room' using errcode = '22023';
    end if;
  end if;

  return query
    select m.id, m.sender_role, m.client_msg_id, m.body, m.created_at
      from public.gorae_chat_messages m
     where m.request_id = p_request_id
       and (p_after_id is null or m.seq > v_cur_seq)
     order by m.seq
     limit v_limit;
end;
$$;

revoke all on function
  public.gorae_chat_open(uuid),
  public.gorae_chat_send(uuid,text,text),
  public.gorae_chat_list(uuid,uuid,integer)
from public, anon, authenticated, service_role;

grant execute on function
  public.gorae_chat_open(uuid),
  public.gorae_chat_send(uuid,text,text),
  public.gorae_chat_list(uuid,uuid,integer)
to authenticated;

commit;
