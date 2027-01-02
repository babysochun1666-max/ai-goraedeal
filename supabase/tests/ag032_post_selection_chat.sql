-- AG-032 선택 이후 내부 채팅 합성 계정 테스트 (개발 전용 · 로컬/일회용 PostgreSQL)
--
-- 실행 대상: 아래 두 마이그레이션이 차례대로 적용된 로컬/개발 전용 PostgreSQL.
--   1) supabase/migrations/20270102000100_ag024_core_backend.sql  (PR #9, 접근권한·견적/선택 기반)
--   2) supabase/migrations/20270102000200_ag032_post_selection_chat.sql (이 PR, 채팅 후속)
-- 운영 Supabase 프로젝트에서 실행 금지. 실제 Auth JWT·PostgREST·Realtime 네트워크 E2E를 대체하지 않는다.
-- 모든 계정은 고정 UUID / example.invalid 합성 값이며 전체 트랜잭션은 마지막에 롤백된다.
--
-- 검증 범위:
--   E2E : 고객A ↔ 선정 업체1 방 열기·송신·수신·커서 페이지네이션·멱등 재시도·last_message_at
--   ISO : 미선정 업체·타 고객·정지 업체·미승인 업체·미인증·anon·취소 요청·직접 DML·권한 상승 차단
--   FAIL: 선택 전 송신 차단, 빈/공백/초장문/제어문자, 잘못된 client_msg_id, 중복 client_msg_id(같은 내용 멱등·다른 내용 거부),
--         없는/잘못된 요청 ID, 연락처·이메일·URL·메신저 키워드 최소 가드
--   INV : 테이블/RLS/정책/신원 컬럼 0/SECURITY DEFINER/search_path 고정
--
-- 결과는 stdout 의 `AG032|PASS|FAIL|SUMMARY|<name>|<detail>` 행으로 출력된다.
-- 실행 예:
--   psql "$LOCAL_DEV_DATABASE_URL" -X -v ON_ERROR_STOP=1 -f supabase/tests/ag032_post_selection_chat.sql

\set ON_ERROR_STOP on

-- ---------------------------------------------------------------------------
-- 사전 조건: AG-024(PR #9) + AG-032 마이그레이션이 적용된 DB인지 확인
-- ---------------------------------------------------------------------------
do $$
begin
  if to_regclass('public.gorae_selections') is null
     or to_regprocedure('public.gorae_select_quote(uuid,uuid)') is null
     or to_regprocedure('gorae_private.actor_is(text)') is null then
    raise exception 'AG-032 preflight: AG-024 migration (PR #9) is not applied in this database';
  end if;
  if to_regclass('public.gorae_chat_rooms') is null
     or to_regclass('public.gorae_chat_messages') is null
     or to_regprocedure('public.gorae_chat_open(uuid)') is null
     or to_regprocedure('public.gorae_chat_send(uuid,text,text)') is null
     or to_regprocedure('public.gorae_chat_list(uuid,uuid,integer)') is null then
    raise exception 'AG-032 preflight: AG-032 migration (20270102000200_ag032_post_selection_chat.sql) is not applied in this database';
  end if;
end $$;

begin;

-- ---------------------------------------------------------------------------
-- 테스트 하네스 (트랜잭션과 함께 롤백됨)
-- ---------------------------------------------------------------------------
create schema ag032_harness;
create table ag032_harness.results (
  seq serial primary key,
  name text not null,
  ok boolean not null,
  detail text
);
create function ag032_harness.chk(p_name text, p_ok boolean, p_detail text default null)
returns void language sql security definer set search_path = ''
as $$ insert into ag032_harness.results(name, ok, detail) values (p_name, coalesce(p_ok, false), p_detail); $$;

-- 호출자(현재 role/claims) 그대로 기대 오류 SQLSTATE 검증. 오류 문장은 자동 롤백(세이브포인트).
create function ag032_harness.expect_err(p_name text, p_sql text, p_state text)
returns void language plpgsql security invoker set search_path = ''
as $$
begin
  begin
    execute p_sql;
    perform ag032_harness.chk(p_name, false, 'no exception (expected sqlstate ' || p_state || ')');
  exception
    when others then
      if sqlstate = p_state then
        perform ag032_harness.chk(p_name, true, 'sqlstate=' || sqlstate);
      else
        perform ag032_harness.chk(p_name, false, 'sqlstate=' || sqlstate || ' expected=' || p_state || ' msg=' || sqlerrm);
      end if;
  end;
end $$;
grant usage on schema ag032_harness to anon, authenticated, service_role;
grant execute on function ag032_harness.chk(text, boolean, text) to anon, authenticated, service_role;
grant execute on function ag032_harness.expect_err(text, text, text) to anon, authenticated, service_role;

-- ---------------------------------------------------------------------------
-- 0. 합성 계정·카탈로그
--    고객 A = ...a201, 고객 B = ...a202, 미인증 = ...a203
--    업체1 = ...b201(요청A 선정), 업체2 = ...b202(요청A 초대·미선정), 업체3 = ...b203(요청B 선정), 업체4 = ...b204(미승인 pending)
-- ---------------------------------------------------------------------------
insert into auth.users (id, aud, role, email, email_confirmed_at, created_at, updated_at) values
 ('00000000-0000-0000-0000-00000000a201','authenticated','authenticated','ag032-c1@example.invalid',now(),now(),now()),
 ('00000000-0000-0000-0000-00000000a202','authenticated','authenticated','ag032-c2@example.invalid',now(),now(),now()),
 ('00000000-0000-0000-0000-00000000a203','authenticated','authenticated','ag032-unverified@example.invalid',null,now(),now()),
 ('00000000-0000-0000-0000-00000000b201','authenticated','authenticated','ag032-v1@example.invalid',now(),now(),now()),
 ('00000000-0000-0000-0000-00000000b202','authenticated','authenticated','ag032-v2@example.invalid',now(),now(),now()),
 ('00000000-0000-0000-0000-00000000b203','authenticated','authenticated','ag032-v3@example.invalid',now(),now(),now()),
 ('00000000-0000-0000-0000-00000000b204','authenticated','authenticated','ag032-v4@example.invalid',now(),now(),now());

insert into public.gorae_catalog(item_code, label, active) values
 ('ag032-active', 'AG-032 테스트 품목', true),
 ('ag032-inactive', 'AG-032 비활성 품목', false);

-- 고객 A: 요청 A(선택 완료 예정), 요청 C(선택 전), 요청 D(취소)
reset role;
set local role authenticated;
select set_config('request.jwt.claim.sub','00000000-0000-0000-0000-00000000a201',true);
select set_config('request.jwt.claims','{"sub":"00000000-0000-0000-0000-00000000a201","role":"authenticated"}',true);
select public.gorae_register_customer();
select set_config('ag032.req_a', public.gorae_create_request('ag032-active','seoul','one_off',1,10000,500000)::text, true);
select set_config('ag032.req_c', public.gorae_create_request('ag032-active','seoul','one_off',1,10000,500000)::text, true);
select set_config('ag032.req_d', public.gorae_create_request('ag032-active','seoul','one_off',1,10000,500000)::text, true);
select public.gorae_cancel_request(current_setting('ag032.req_d')::uuid);

-- 고객 B: 요청 B(선택 완료 예정)
select set_config('request.jwt.claim.sub','00000000-0000-0000-0000-00000000a202',true);
select set_config('request.jwt.claims','{"sub":"00000000-0000-0000-0000-00000000a202","role":"authenticated"}',true);
select public.gorae_register_customer();
select set_config('ag032.req_b', public.gorae_create_request('ag032-active','busan','one_off',1,10000,500000)::text, true);

-- 업체 1~4 등록 (업체1,2,3 승인 / 업체4 는 pending 유지)
select set_config('request.jwt.claim.sub','00000000-0000-0000-0000-00000000b201',true);
select set_config('request.jwt.claims','{"sub":"00000000-0000-0000-0000-00000000b201","role":"authenticated"}',true);
select public.gorae_register_vendor();
select set_config('request.jwt.claim.sub','00000000-0000-0000-0000-00000000b202',true);
select set_config('request.jwt.claims','{"sub":"00000000-0000-0000-0000-00000000b202","role":"authenticated"}',true);
select public.gorae_register_vendor();
select set_config('request.jwt.claim.sub','00000000-0000-0000-0000-00000000b203',true);
select set_config('request.jwt.claims','{"sub":"00000000-0000-0000-0000-00000000b203","role":"authenticated"}',true);
select public.gorae_register_vendor();
select set_config('request.jwt.claim.sub','00000000-0000-0000-0000-00000000b204',true);
select set_config('request.jwt.claims','{"sub":"00000000-0000-0000-0000-00000000b204","role":"authenticated"}',true);
select public.gorae_register_vendor();

-- 운영자(service_role): 업체1,2,3 승인 + 요청별 초대 (업체4 는 승인하지 않음)
reset role;
set local role service_role;
select gorae_private.approve_vendor('00000000-0000-0000-0000-00000000b201');
select gorae_private.approve_vendor('00000000-0000-0000-0000-00000000b202');
select gorae_private.approve_vendor('00000000-0000-0000-0000-00000000b203');
select gorae_private.invite_vendor(current_setting('ag032.req_a')::uuid,'00000000-0000-0000-0000-00000000b201');
select gorae_private.invite_vendor(current_setting('ag032.req_a')::uuid,'00000000-0000-0000-0000-00000000b202');
select gorae_private.invite_vendor(current_setting('ag032.req_b')::uuid,'00000000-0000-0000-0000-00000000b203');
select gorae_private.invite_vendor(current_setting('ag032.req_c')::uuid,'00000000-0000-0000-0000-00000000b201');

-- 견적 제출: 업체1->요청A, 업체2->요청A, 업체1->요청C, 업체3->요청B
reset role;
set local role authenticated;
select set_config('request.jwt.claim.sub','00000000-0000-0000-0000-00000000b201',true);
select set_config('request.jwt.claims','{"sub":"00000000-0000-0000-0000-00000000b201","role":"authenticated"}',true);
select set_config('ag032.quote_a1', public.gorae_submit_quote(current_setting('ag032.req_a')::uuid, 1200000, 0, true, 12)::text, true);
select set_config('ag032.quote_c1', public.gorae_submit_quote(current_setting('ag032.req_c')::uuid, 1300000, 0, true, 12)::text, true);
select set_config('request.jwt.claim.sub','00000000-0000-0000-0000-00000000b202',true);
select set_config('request.jwt.claims','{"sub":"00000000-0000-0000-0000-00000000b202","role":"authenticated"}',true);
select set_config('ag032.quote_a2', public.gorae_submit_quote(current_setting('ag032.req_a')::uuid, 1250000, 0, true, 12)::text, true);
select set_config('request.jwt.claim.sub','00000000-0000-0000-0000-00000000b203',true);
select set_config('request.jwt.claims','{"sub":"00000000-0000-0000-0000-00000000b203","role":"authenticated"}',true);
select set_config('ag032.quote_b1', public.gorae_submit_quote(current_setting('ag032.req_b')::uuid, 1100000, 0, true, 12)::text, true);

-- 고객 A 가 요청 A 에서 업체1 견적 선택(선택 완료), 고객 B 가 요청 B 선택. 요청 C 는 선택 전(open) 유지.
select set_config('request.jwt.claim.sub','00000000-0000-0000-0000-00000000a201',true);
select set_config('request.jwt.claims','{"sub":"00000000-0000-0000-0000-00000000a201","role":"authenticated"}',true);
select public.gorae_select_quote(current_setting('ag032.req_a')::uuid, current_setting('ag032.quote_a1')::uuid);
select set_config('request.jwt.claim.sub','00000000-0000-0000-0000-00000000a202',true);
select set_config('request.jwt.claims','{"sub":"00000000-0000-0000-0000-00000000a202","role":"authenticated"}',true);
select public.gorae_select_quote(current_setting('ag032.req_b')::uuid, current_setting('ag032.quote_b1')::uuid);

-- ---------------------------------------------------------------------------
-- 1. anon (비로그인) — 완전 차단
-- ---------------------------------------------------------------------------
reset role;
set local role anon;
select ag032_harness.chk('ISO-01 anon 채팅 테이블 select 권한 없음',
  not has_table_privilege(current_user, 'public.gorae_chat_rooms', 'select')
  and not has_table_privilege(current_user, 'public.gorae_chat_messages', 'select'),
  'privs=0');
select ag032_harness.chk('ISO-02 anon 채팅 테이블 insert/update/delete 권한 없음',
  not has_table_privilege(current_user, 'public.gorae_chat_messages', 'insert')
  and not has_table_privilege(current_user, 'public.gorae_chat_messages', 'update')
  and not has_table_privilege(current_user, 'public.gorae_chat_messages', 'delete'),
  'dml=0');
select ag032_harness.chk('ISO-03 anon 채팅 RPC 3종 execute 권한 없음',
  not has_function_privilege(current_user, 'public.gorae_chat_open(uuid)', 'execute')
  and not has_function_privilege(current_user, 'public.gorae_chat_send(uuid,text,text)', 'execute')
  and not has_function_privilege(current_user, 'public.gorae_chat_list(uuid,uuid,integer)', 'execute'));
select ag032_harness.expect_err('ISO-04 anon gorae_chat_open 거부(42501)',
  $q$select public.gorae_chat_open(current_setting('ag032.req_a')::uuid)$q$, '42501');
select ag032_harness.expect_err('ISO-05 anon gorae_chat_send 거부(42501)',
  $q$select public.gorae_chat_send(current_setting('ag032.req_a')::uuid,'anon-00000001','안녕하세요')$q$, '42501');
select ag032_harness.expect_err('ISO-06 anon gorae_chat_list 거부(42501)',
  $q$select * from public.gorae_chat_list(current_setting('ag032.req_a')::uuid)$q$, '42501');
select ag032_harness.expect_err('ISO-07 anon 채팅 메시지 테이블 직접 조회 거부(42501)',
  $q$select 1 from public.gorae_chat_messages limit 1$q$, '42501');
select ag032_harness.expect_err('ISO-08 anon 채팅 방 테이블 직접 조회 거부(42501)',
  $q$select 1 from public.gorae_chat_rooms limit 1$q$, '42501');
select ag032_harness.expect_err('ISO-09 anon 비공개 스키마 판정 함수 직접 실행 거부(42501)',
  $q$select gorae_private.chat_member_role(current_setting('ag032.req_a')::uuid)$q$, '42501');

-- ---------------------------------------------------------------------------
-- 2. 미인증 계정(a203) — 거부
-- ---------------------------------------------------------------------------
reset role;
set local role authenticated;
select set_config('request.jwt.claim.sub','00000000-0000-0000-0000-00000000a203',true);
select set_config('request.jwt.claims','{"sub":"00000000-0000-0000-0000-00000000a203","role":"authenticated"}',true);
select ag032_harness.expect_err('ISO-10 미인증 계정 채팅 open 거부(42501)',
  $q$select public.gorae_chat_open(current_setting('ag032.req_a')::uuid)$q$, '42501');
select ag032_harness.expect_err('ISO-11 미인증 계정 채팅 send 거부(42501)',
  $q$select public.gorae_chat_send(current_setting('ag032.req_a')::uuid,'unv-00000001','안녕하세요')$q$, '42501');
select ag032_harness.chk('ISO-12 미인증 계정 채팅 방·메시지 0건',
  (select count(*) from public.gorae_chat_rooms) = 0 and (select count(*) from public.gorae_chat_messages) = 0,
  '');

-- ---------------------------------------------------------------------------
-- 3. 선택 완료 전(요청 C, open) — 고객·초대 업체 모두 차단
-- ---------------------------------------------------------------------------
select set_config('request.jwt.claim.sub','00000000-0000-0000-0000-00000000a201',true);
select set_config('request.jwt.claims','{"sub":"00000000-0000-0000-0000-00000000a201","role":"authenticated"}',true);
select ag032_harness.expect_err('FAIL-01 선택 전 고객 chat_open 차단(42501)',
  $q$select public.gorae_chat_open(current_setting('ag032.req_c')::uuid)$q$, '42501');
select ag032_harness.expect_err('FAIL-02 선택 전 고객 chat_send 차단(42501)',
  $q$select public.gorae_chat_send(current_setting('ag032.req_c')::uuid,'c-00000001','선택 전 메시지')$q$, '42501');
select ag032_harness.expect_err('FAIL-03 선택 전 고객 chat_list 차단(42501)',
  $q$select * from public.gorae_chat_list(current_setting('ag032.req_c')::uuid)$q$, '42501');
select set_config('request.jwt.claim.sub','00000000-0000-0000-0000-00000000b201',true);
select set_config('request.jwt.claims','{"sub":"00000000-0000-0000-0000-00000000b201","role":"authenticated"}',true);
select ag032_harness.expect_err('FAIL-04 선택 전 업체 chat_open 차단(42501)',
  $q$select public.gorae_chat_open(current_setting('ag032.req_c')::uuid)$q$, '42501');
select ag032_harness.expect_err('FAIL-05 선택 전 업체 chat_send 차단(42501)',
  $q$select public.gorae_chat_send(current_setting('ag032.req_c')::uuid,'v-00000001','선택 전 업체 메시지')$q$, '42501');
reset role;
select ag032_harness.chk('FAIL-06 선택 전 요청C 채팅 방 0개(자동 생성 안 됨)',
  (select count(*) from public.gorae_chat_rooms where request_id = current_setting('ag032.req_c')::uuid) = 0, '');

-- ---------------------------------------------------------------------------
-- 4. 타 고객(B) · 미선정 업체(2) · 다른 요청 선정 업체(3) · 미승인 업체(4) — 요청 A 차단
-- ---------------------------------------------------------------------------
set local role authenticated;
select set_config('request.jwt.claim.sub','00000000-0000-0000-0000-00000000a202',true);
select set_config('request.jwt.claims','{"sub":"00000000-0000-0000-0000-00000000a202","role":"authenticated"}',true);
select ag032_harness.expect_err('ISO-20 타 고객B 요청A chat_open 차단(42501)',
  $q$select public.gorae_chat_open(current_setting('ag032.req_a')::uuid)$q$, '42501');
select ag032_harness.expect_err('ISO-21 타 고객B 요청A chat_send 차단(42501)',
  $q$select public.gorae_chat_send(current_setting('ag032.req_a')::uuid,'cb-00000001','타 고객 메시지')$q$, '42501');
select ag032_harness.expect_err('ISO-22 타 고객B 요청A chat_list 차단(42501)',
  $q$select * from public.gorae_chat_list(current_setting('ag032.req_a')::uuid)$q$, '42501');
select ag032_harness.chk('ISO-23 타 고객B 요청A 메시지·방 0건(RLS)',
  (select count(*) from public.gorae_chat_rooms where request_id = current_setting('ag032.req_a')::uuid) = 0
  and (select count(*) from public.gorae_chat_messages where request_id = current_setting('ag032.req_a')::uuid) = 0, '');

select set_config('request.jwt.claim.sub','00000000-0000-0000-0000-00000000b202',true);
select set_config('request.jwt.claims','{"sub":"00000000-0000-0000-0000-00000000b202","role":"authenticated"}',true);
select ag032_harness.expect_err('ISO-24 미선정 업체2 요청A chat_open 차단(42501)',
  $q$select public.gorae_chat_open(current_setting('ag032.req_a')::uuid)$q$, '42501');
select ag032_harness.expect_err('ISO-25 미선정 업체2 요청A chat_send 차단(42501)',
  $q$select public.gorae_chat_send(current_setting('ag032.req_a')::uuid,'v2-00000001','미선정 업체 메시지')$q$, '42501');
select ag032_harness.expect_err('ISO-26 미선정 업체2 요청A chat_list 차단(42501)',
  $q$select * from public.gorae_chat_list(current_setting('ag032.req_a')::uuid)$q$, '42501');
select ag032_harness.chk('ISO-27 미선정 업체2 요청A 방·메시지 0건(RLS)',
  (select count(*) from public.gorae_chat_rooms) = 0 and (select count(*) from public.gorae_chat_messages) = 0, '');

select set_config('request.jwt.claim.sub','00000000-0000-0000-0000-00000000b203',true);
select set_config('request.jwt.claims','{"sub":"00000000-0000-0000-0000-00000000b203","role":"authenticated"}',true);
select ag032_harness.expect_err('ISO-28 요청B 선정 업체3 요청A chat_open 차단(42501)',
  $q$select public.gorae_chat_open(current_setting('ag032.req_a')::uuid)$q$, '42501');
select ag032_harness.chk('ISO-29 요청B 선정 업체3 요청A 방 0건(RLS)',
  (select count(*) from public.gorae_chat_rooms where request_id = current_setting('ag032.req_a')::uuid) = 0, '');

-- 업체1 은 요청 A 선정 업체이지만 요청 B 에서는 미선정 → 차단
select set_config('request.jwt.claim.sub','00000000-0000-0000-0000-00000000b201',true);
select set_config('request.jwt.claims','{"sub":"00000000-0000-0000-0000-00000000b201","role":"authenticated"}',true);
select ag032_harness.expect_err('ISO-30 업체1 요청B chat_open 차단(42501)',
  $q$select public.gorae_chat_open(current_setting('ag032.req_b')::uuid)$q$, '42501');
select ag032_harness.expect_err('ISO-31 업체1 요청B chat_send 차단(42501)',
  $q$select public.gorae_chat_send(current_setting('ag032.req_b')::uuid,'v1-00000001','요청B 메시지')$q$, '42501');

-- 미승인 업체4(pending) — 차단
select set_config('request.jwt.claim.sub','00000000-0000-0000-0000-00000000b204',true);
select set_config('request.jwt.claims','{"sub":"00000000-0000-0000-0000-00000000b204","role":"authenticated"}',true);
select ag032_harness.expect_err('ISO-32 미승인 업체4 요청A chat_open 차단(42501)',
  $q$select public.gorae_chat_open(current_setting('ag032.req_a')::uuid)$q$, '42501');
select ag032_harness.expect_err('ISO-33 미승인 업체4 요청A chat_send 차단(42501)',
  $q$select public.gorae_chat_send(current_setting('ag032.req_a')::uuid,'v4-00000001','미승인 업체 메시지')$q$, '42501');

-- 고객 A 도 요청 B(타 요청) 차단
select set_config('request.jwt.claim.sub','00000000-0000-0000-0000-00000000a201',true);
select set_config('request.jwt.claims','{"sub":"00000000-0000-0000-0000-00000000a201","role":"authenticated"}',true);
select ag032_harness.expect_err('ISO-34 고객A 요청B chat_open 차단(42501)',
  $q$select public.gorae_chat_open(current_setting('ag032.req_b')::uuid)$q$, '42501');
select ag032_harness.expect_err('ISO-35 고객A 요청B chat_list 차단(42501)',
  $q$select * from public.gorae_chat_list(current_setting('ag032.req_b')::uuid)$q$, '42501');

-- 취소된 요청 D(고객 A 본인) — 차단
select ag032_harness.expect_err('ISO-36 취소 요청D 고객A chat_open 차단(42501)',
  $q$select public.gorae_chat_open(current_setting('ag032.req_d')::uuid)$q$, '42501');
select ag032_harness.expect_err('ISO-37 취소 요청D 고객A chat_send 차단(42501)',
  $q$select public.gorae_chat_send(current_setting('ag032.req_d')::uuid,'cd-00000001','취소 요청 메시지')$q$, '42501');

-- 없는 요청 ID / NULL 요청 ID
select ag032_harness.expect_err('FAIL-07 없는 요청ID chat_open(42501)',
  $q$select public.gorae_chat_open('00000000-0000-0000-0000-0000000fffff'::uuid)$q$, '42501');
select ag032_harness.expect_err('FAIL-08 없는 요청ID chat_send(42501)',
  $q$select public.gorae_chat_send('00000000-0000-0000-0000-0000000fffff'::uuid,'c-00000002','없는 요청')$q$, '42501');
select ag032_harness.expect_err('FAIL-09 없는 요청ID chat_list(42501)',
  $q$select * from public.gorae_chat_list('00000000-0000-0000-0000-0000000fffff'::uuid)$q$, '42501');
select ag032_harness.expect_err('FAIL-10 NULL 요청ID chat_open(22023)',
  $q$select public.gorae_chat_open(null::uuid)$q$, '22023');
select ag032_harness.expect_err('FAIL-11 NULL 요청ID chat_send(22023)',
  $q$select public.gorae_chat_send(null::uuid,'c-00000003','요청ID 없음')$q$, '22023');
select ag032_harness.expect_err('FAIL-12 NULL 요청ID chat_list(22023)',
  $q$select * from public.gorae_chat_list(null::uuid)$q$, '22023');

-- ---------------------------------------------------------------------------
-- 5. E2E — 선택 완료 요청 A: 고객 A ↔ 선정 업체 1 송수신
-- ---------------------------------------------------------------------------
-- 아직 방이 없다 → 고객 A 첫 open 이 방을 자동 생성(멱등)
select set_config('request.jwt.claim.sub','00000000-0000-0000-0000-00000000a201',true);
select set_config('request.jwt.claims','{"sub":"00000000-0000-0000-0000-00000000a201","role":"authenticated"}',true);
select set_config('ag032.room_a', public.gorae_chat_open(current_setting('ag032.req_a')::uuid)::text, true);
select ag032_harness.chk('E2E-01 고객A chat_open → 요청A 방 자동 생성·반환',
  current_setting('ag032.room_a')::uuid = current_setting('ag032.req_a')::uuid
  and (select count(*) from public.gorae_chat_rooms where request_id = current_setting('ag032.req_a')::uuid) = 1, '');
select ag032_harness.chk('E2E-02 고객A 자기 방 1개만 조회(RLS)',
  (select count(*) from public.gorae_chat_rooms) = 1, '');
select ag032_harness.chk('E2E-03 고객A 방 last_message_at NULL(메시지 전)',
  (select last_message_at from public.gorae_chat_rooms where request_id = current_setting('ag032.req_a')::uuid) is null, '');
select set_config('ag032.room_a2', public.gorae_chat_open(current_setting('ag032.req_a')::uuid)::text, true);
select ag032_harness.chk('E2E-04 chat_open 재호출 멱등(방 1개 유지)',
  current_setting('ag032.room_a2')::uuid = current_setting('ag032.req_a')::uuid
  and (select count(*) from public.gorae_chat_rooms) = 1, '');

-- 고객 A 첫 메시지
select set_config('ag032.m1', public.gorae_chat_send(current_setting('ag032.req_a')::uuid,'cA-00000001','안녕하세요. 방문 일정 협의 가능할까요? 12개월 보증 조건도 확인 부탁드립니다.')::text, true);
select ag032_harness.chk('E2E-05 고객A 첫 메시지 전송 → 메시지 UUID 반환',
  current_setting('ag032.m1') ~ '^[0-9a-f-]{36}$'
  and (select count(*) from public.gorae_chat_messages where request_id = current_setting('ag032.req_a')::uuid) = 1, '');
select ag032_harness.chk('E2E-06 전송 후 방 last_message_at 설정',
  (select last_message_at from public.gorae_chat_rooms where request_id = current_setting('ag032.req_a')::uuid) is not null, '');
select ag032_harness.chk('E2E-07 고객A 조회 1건 · sender_role=customer · 본문 일치',
  (select count(*) from public.gorae_chat_list(current_setting('ag032.req_a')::uuid)) = 1
  and (select sender_role from public.gorae_chat_list(current_setting('ag032.req_a')::uuid)) = 'customer'
  and (select body from public.gorae_chat_list(current_setting('ag032.req_a')::uuid)) = '안녕하세요. 방문 일정 협의 가능할까요? 12개월 보증 조건도 확인 부탁드립니다.', '');

-- 멱등 재시도(같은 client_msg_id + 같은 본문)
select set_config('ag032.m1_retry', public.gorae_chat_send(current_setting('ag032.req_a')::uuid,'cA-00000001','안녕하세요. 방문 일정 협의 가능할까요? 12개월 보증 조건도 확인 부탁드립니다.')::text, true);
select ag032_harness.chk('RETRY-01 같은 client_msg_id 재시도 → 같은 메시지 id · 행 증가 0',
  current_setting('ag032.m1_retry')::uuid = current_setting('ag032.m1')::uuid
  and (select count(*) from public.gorae_chat_messages where request_id = current_setting('ag032.req_a')::uuid) = 1, '');
select ag032_harness.expect_err('RETRY-02 같은 client_msg_id + 다른 본문 → 22023 거부',
  $q$select public.gorae_chat_send(current_setting('ag032.req_a')::uuid,'cA-00000001','다른 내용으로 재사용')$q$, '22023');

-- 선정 업체1 수신
select set_config('request.jwt.claim.sub','00000000-0000-0000-0000-00000000b201',true);
select set_config('request.jwt.claims','{"sub":"00000000-0000-0000-0000-00000000b201","role":"authenticated"}',true);
select ag032_harness.chk('E2E-08 선정 업체1 요청A 방 1개 조회(RLS)',
  (select count(*) from public.gorae_chat_rooms where request_id = current_setting('ag032.req_a')::uuid) = 1, '');
select ag032_harness.chk('E2E-09 선정 업체1 chat_list → 고객A 메시지 1건 수신',
  (select count(*) from public.gorae_chat_list(current_setting('ag032.req_a')::uuid)) = 1
  and (select sender_role from public.gorae_chat_list(current_setting('ag032.req_a')::uuid)) = 'customer'
  and (select client_msg_id from public.gorae_chat_list(current_setting('ag032.req_a')::uuid)) = 'cA-00000001', '');

-- 선정 업체1 답장
select set_config('ag032.m2', public.gorae_chat_send(current_setting('ag032.req_a')::uuid,'v1-00000002','네, 내일 오전 10시 방문 가능합니다. 견적 조건 그대로 진행하겠습니다.')::text, true);
select ag032_harness.chk('E2E-10 선정 업체1 답장 전송 → 메시지 UUID 반환',
  current_setting('ag032.m2') ~ '^[0-9a-f-]{36}$'
  and (select count(*) from public.gorae_chat_list(current_setting('ag032.req_a')::uuid)) = 2, '');
select ag032_harness.chk('E2E-11 업체1 조회 2건 · 순서(customer→vendor) · sender_role 일치',
  (select array_agg(sender_role order by created_at, id) from public.gorae_chat_list(current_setting('ag032.req_a')::uuid)) = array['customer','vendor'], '');
select set_config('ag032.m2_retry', public.gorae_chat_send(current_setting('ag032.req_a')::uuid,'v1-00000002','네, 내일 오전 10시 방문 가능합니다. 견적 조건 그대로 진행하겠습니다.')::text, true);
select ag032_harness.chk('RETRY-03 업체1 같은 client_msg_id 재시도 → 같은 id · 2건 유지',
  current_setting('ag032.m2_retry')::uuid = current_setting('ag032.m2')::uuid
  and (select count(*) from public.gorae_chat_messages where request_id = current_setting('ag032.req_a')::uuid) = 2, '');

-- 고객 A 수신(2건) + 커서 페이지네이션
select set_config('request.jwt.claim.sub','00000000-0000-0000-0000-00000000a201',true);
select set_config('request.jwt.claims','{"sub":"00000000-0000-0000-0000-00000000a201","role":"authenticated"}',true);
select ag032_harness.chk('E2E-12 고객A chat_list 2건 · 마지막이 업체1 답장',
  (select count(*) from public.gorae_chat_list(current_setting('ag032.req_a')::uuid)) = 2
  and (select body from public.gorae_chat_list(current_setting('ag032.req_a')::uuid) order by created_at desc, id desc limit 1)
      = '네, 내일 오전 10시 방문 가능합니다. 견적 조건 그대로 진행하겠습니다.', '');
select ag032_harness.chk('E2E-13 p_after_id=m1 → 이후 1건(m2)만 반환',
  (select count(*) from public.gorae_chat_list(current_setting('ag032.req_a')::uuid, current_setting('ag032.m1')::uuid, 50)) = 1
  and (select id from public.gorae_chat_list(current_setting('ag032.req_a')::uuid, current_setting('ag032.m1')::uuid, 50)) = current_setting('ag032.m2')::uuid, '');
select ag032_harness.chk('E2E-14 p_after_id=m2(마지막) → 0건',
  (select count(*) from public.gorae_chat_list(current_setting('ag032.req_a')::uuid, current_setting('ag032.m2')::uuid, 50)) = 0, '');
select ag032_harness.chk('E2E-15 p_limit=1 → 첫 메시지 1건만',
  (select count(*) from public.gorae_chat_list(current_setting('ag032.req_a')::uuid, null, 1)) = 1
  and (select id from public.gorae_chat_list(current_setting('ag032.req_a')::uuid, null, 1)) = current_setting('ag032.m1')::uuid, '');
select ag032_harness.chk('E2E-16 p_limit=100 허용',
  (select count(*) from public.gorae_chat_list(current_setting('ag032.req_a')::uuid, null, 100)) = 2, '');
select ag032_harness.expect_err('FAIL-13 p_limit=0 거부(22023)',
  $q$select * from public.gorae_chat_list(current_setting('ag032.req_a')::uuid, null, 0)$q$, '22023');
select ag032_harness.expect_err('FAIL-14 p_limit=101 거부(22023)',
  $q$select * from public.gorae_chat_list(current_setting('ag032.req_a')::uuid, null, 101)$q$, '22023');
select ag032_harness.expect_err('FAIL-15 방에 없는 커서(임의 UUID) 거부(22023)',
  $q$select * from public.gorae_chat_list(current_setting('ag032.req_a')::uuid, '00000000-0000-0000-0000-0000000eeee1'::uuid, 50)$q$, '22023');

-- 같은 client_msg_id 라도 발신자가 다르면 별도 메시지(유니크 범위 = 요청·발신역할·client_msg_id)
select set_config('request.jwt.claim.sub','00000000-0000-0000-0000-00000000b201',true);
select set_config('request.jwt.claims','{"sub":"00000000-0000-0000-0000-00000000b201","role":"authenticated"}',true);
select set_config('ag032.m3', public.gorae_chat_send(current_setting('ag032.req_a')::uuid,'cA-00000001','업체는 같은 client_msg_id 로 별도 발신 가능')::text, true);
select ag032_harness.chk('RETRY-04 다른 발신자는 같은 client_msg_id 허용(별도 메시지)',
  current_setting('ag032.m3')::uuid <> current_setting('ag032.m1')::uuid
  and (select count(*) from public.gorae_chat_messages where request_id = current_setting('ag032.req_a')::uuid) = 3, '');
select set_config('request.jwt.claim.sub','00000000-0000-0000-0000-00000000a201',true);
select set_config('request.jwt.claims','{"sub":"00000000-0000-0000-0000-00000000a201","role":"authenticated"}',true);
select ag032_harness.chk('RETRY-05 고객 재시도는 여전히 원래 m1 반환(발신자 범위 분리)',
  public.gorae_chat_send(current_setting('ag032.req_a')::uuid,'cA-00000001','안녕하세요. 방문 일정 협의 가능할까요? 12개월 보증 조건도 확인 부탁드립니다.') = current_setting('ag032.m1')::uuid, '');

-- ---------------------------------------------------------------------------
-- 6. 입력 검증 — 빈 메시지·초장문·제어문자·client_msg_id·연락처 가드
-- ---------------------------------------------------------------------------
select set_config('ag032.cnt_before', (select count(*)::text from public.gorae_chat_messages where request_id = current_setting('ag032.req_a')::uuid), true);
select ag032_harness.expect_err('FAIL-17 빈 본문 거부(22023)',
  $q$select public.gorae_chat_send(current_setting('ag032.req_a')::uuid,'cA-00000010','')$q$, '22023');
select ag032_harness.expect_err('FAIL-18 공백만 본문 거부(22023)',
  $q$select public.gorae_chat_send(current_setting('ag032.req_a')::uuid,'cA-00000011','    ')$q$, '22023');
select ag032_harness.expect_err('FAIL-19 NULL 본문 거부(22023)',
  $q$select public.gorae_chat_send(current_setting('ag032.req_a')::uuid,'cA-00000012',null)$q$, '22023');
select ag032_harness.expect_err('FAIL-20 1001자 초장문 거부(22023)',
  $q$select public.gorae_chat_send(current_setting('ag032.req_a')::uuid,'cA-00000013', repeat('가', 1001))$q$, '22023');
select ag032_harness.chk('FAIL-21 1000자 경계 허용',
  public.gorae_chat_send(current_setting('ag032.req_a')::uuid,'cA-00000014', repeat('가', 1000)) is not null, '');
select ag032_harness.expect_err('FAIL-22 제어문자(BEL) 포함 본문 거부(22023)',
  $q$select public.gorae_chat_send(current_setting('ag032.req_a')::uuid,'cA-00000015', E'안녕\u0007하세요')$q$, '22023');
select ag032_harness.chk('FAIL-23 줄바꿈 포함 일반 본문 허용',
  public.gorae_chat_send(current_setting('ag032.req_a')::uuid,'cA-00000016', E'안녕하세요\n방문 일정 문의드립니다') is not null, '');
select ag032_harness.expect_err('FAIL-24 client_msg_id 65자 거부(22023)',
  $q$select public.gorae_chat_send(current_setting('ag032.req_a')::uuid, repeat('a', 65), '본문입니다')$q$, '22023');
select ag032_harness.expect_err('FAIL-25 client_msg_id 공백 포함 거부(22023)',
  $q$select public.gorae_chat_send(current_setting('ag032.req_a')::uuid, 'cA 00000017', '본문입니다')$q$, '22023');
select ag032_harness.expect_err('FAIL-26 client_msg_id 한글 거부(22023)',
  $q$select public.gorae_chat_send(current_setting('ag032.req_a')::uuid, '메시지아이디0001', '본문입니다')$q$, '22023');
select ag032_harness.expect_err('FAIL-27 client_msg_id NULL 거부(22023)',
  $q$select public.gorae_chat_send(current_setting('ag032.req_a')::uuid, null, '본문입니다')$q$, '22023');

-- 직거래 유도(연락처·이메일·URL·메신저) 최소 가드 — 모두 22023
select ag032_harness.expect_err('GUARD-01 휴대폰 번호(하이픈) 차단(22023)',
  $q$select public.gorae_chat_send(current_setting('ag032.req_a')::uuid,'cA-00000020','연락처 010-1234-5678 로 주세요')$q$, '22023');
select ag032_harness.expect_err('GUARD-02 휴대폰 번호(붙여쓰기) 차단(22023)',
  $q$select public.gorae_chat_send(current_setting('ag032.req_a')::uuid,'cA-00000021','제 번호 01012345678 입니다')$q$, '22023');
select ag032_harness.expect_err('GUARD-03 지역번호 전화 차단(22023)',
  $q$select public.gorae_chat_send(current_setting('ag032.req_a')::uuid,'cA-00000022','사무실 02-123-4567 입니다')$q$, '22023');
select ag032_harness.expect_err('GUARD-04 띄어쓴 휴대폰 번호 차단(22023)',
  $q$select public.gorae_chat_send(current_setting('ag032.req_a')::uuid,'cA-00000023','010 1234 5678')$q$, '22023');
select ag032_harness.expect_err('GUARD-05 이메일 주소 차단(22023)',
  $q$select public.gorae_chat_send(current_setting('ag032.req_a')::uuid,'cA-00000024','견적서를 help@example.com 으로 보내주세요')$q$, '22023');
select ag032_harness.expect_err('GUARD-06 https URL 차단(22023)',
  $q$select public.gorae_chat_send(current_setting('ag032.req_a')::uuid,'cA-00000025','여기로 주문하세요 https://example.com/order')$q$, '22023');
select ag032_harness.expect_err('GUARD-07 www 도메인 차단(22023)',
  $q$select public.gorae_chat_send(current_setting('ag032.req_a')::uuid,'cA-00000026','www.example.kr 에서 확인하세요')$q$, '22023');
select ag032_harness.expect_err('GUARD-08 도메인 형태 차단(22023)',
  $q$select public.gorae_chat_send(current_setting('ag032.req_a')::uuid,'cA-00000027','naver.com 에서 연락드려요')$q$, '22023');
select ag032_harness.expect_err('GUARD-09 카카오톡 유도 차단(22023)',
  $q$select public.gorae_chat_send(current_setting('ag032.req_a')::uuid,'cA-00000028','카카오톡으로 연락 주세요')$q$, '22023');
select ag032_harness.expect_err('GUARD-10 계좌번호 차단(22023)',
  $q$select public.gorae_chat_send(current_setting('ag032.req_a')::uuid,'cA-00000029','계좌 110-123-456789 로 입금해 주세요')$q$, '22023');

select ag032_harness.chk('GUARD-11 차단 10건 시도 후에도 메시지 수 증가 없음(차단 실패 10건은 저장 안 됨)',
  (select count(*)::text from public.gorae_chat_messages where request_id = current_setting('ag032.req_a')::uuid)
    = (current_setting('ag032.cnt_before')::int + 2)::text, '');  -- 위에서 허용된 2건(1000자·줄바꿈)만 증가
select ag032_harness.chk('GUARD-12 금액·날짜·기간이 든 정상 본문 허용(오탐 없음)',
  public.gorae_chat_send(current_setting('ag032.req_a')::uuid,'cA-00000030','견적 25000원, 12개월 보증 가능합니다. 2027년 1월 5일 오전 10시 방문 희망합니다.') is not null
  and public.gorae_chat_send(current_setting('ag032.req_a')::uuid,'cA-00000031','총 15000000원 예상됩니다. 설치비 포함 금액입니다.') is not null, '');

-- ---------------------------------------------------------------------------
-- 7. 선택 완료 전환 — 요청 C 가 선택되면 같은 고객·업체에 채팅 허용
-- ---------------------------------------------------------------------------
select ag032_harness.chk('FAIL-28 선택 후 요청C 방 자동 생성 전 0개 유지',
  (select count(*) from public.gorae_chat_rooms where request_id = current_setting('ag032.req_c')::uuid) = 0, '');
select public.gorae_select_quote(current_setting('ag032.req_c')::uuid, current_setting('ag032.quote_c1')::uuid);
select set_config('ag032.rc_msg', public.gorae_chat_send(current_setting('ag032.req_c')::uuid,'cA-00000100','선택 완료 후 첫 메시지입니다.')::text, true);
select ag032_harness.chk('E2E-17 요청C 선택 완료 → 고객A 채팅 전송 허용·방 1개 생성',
  current_setting('ag032.rc_msg') ~ '^[0-9a-f-]{36}$'
  and (select count(*) from public.gorae_chat_rooms) = 2, '');
select set_config('request.jwt.claim.sub','00000000-0000-0000-0000-00000000b201',true);
select set_config('request.jwt.claims','{"sub":"00000000-0000-0000-0000-00000000b201","role":"authenticated"}',true);
select ag032_harness.chk('E2E-18 요청C 선택 후 선정 업체1 chat_list 수신',
  (select count(*) from public.gorae_chat_list(current_setting('ag032.req_c')::uuid)) = 1
  and (select body from public.gorae_chat_list(current_setting('ag032.req_c')::uuid)) = '선택 완료 후 첫 메시지입니다.', '');
select ag032_harness.chk('E2E-19 업체1 방 2개(요청A·요청C)만 조회(RLS)',
  (select count(*) from public.gorae_chat_rooms) = 2, '');

-- 방·메시지 RLS 노출 경계 (요청 B 메시지는 A·업체1에게 보이지 않는다)
select set_config('request.jwt.claim.sub','00000000-0000-0000-0000-00000000b203',true);
select set_config('request.jwt.claims','{"sub":"00000000-0000-0000-0000-00000000b203","role":"authenticated"}',true);
select set_config('ag032.rb_msg', public.gorae_chat_send(current_setting('ag032.req_b')::uuid,'v3-00000001','요청B 업체 답변입니다.')::text, true);
select ag032_harness.chk('ISO-40 요청B 선정 업체3 요청B 방 1개·메시지 1건만 조회',
  (select count(*) from public.gorae_chat_rooms) = 1 and (select count(*) from public.gorae_chat_messages) = 1, '');
select set_config('request.jwt.claim.sub','00000000-0000-0000-0000-00000000a201',true);
select set_config('request.jwt.claims','{"sub":"00000000-0000-0000-0000-00000000a201","role":"authenticated"}',true);
select ag032_harness.chk('ISO-41 고객A 요청B 메시지는 0건(RLS)',
  (select count(*) from public.gorae_chat_messages where request_id = current_setting('ag032.req_b')::uuid) = 0
  and (select count(*) from public.gorae_chat_messages) = (select count(*) from public.gorae_chat_messages where request_id in (current_setting('ag032.req_a')::uuid, current_setting('ag032.req_c')::uuid)), '');
select set_config('request.jwt.claim.sub','00000000-0000-0000-0000-00000000b201',true);
select set_config('request.jwt.claims','{"sub":"00000000-0000-0000-0000-00000000b201","role":"authenticated"}',true);
select ag032_harness.chk('ISO-42 업체1 요청B 메시지 0건 · 전체 조회 = 요청A+C 합계',
  (select count(*) from public.gorae_chat_messages where request_id = current_setting('ag032.req_b')::uuid) = 0
  and (select count(*) from public.gorae_chat_messages) = (select count(*) from public.gorae_chat_messages where request_id in (current_setting('ag032.req_a')::uuid, current_setting('ag032.req_c')::uuid)), '');
select set_config('request.jwt.claim.sub','00000000-0000-0000-0000-00000000a201',true);
select set_config('request.jwt.claims','{"sub":"00000000-0000-0000-0000-00000000a201","role":"authenticated"}',true);
select ag032_harness.expect_err('ISO-43 고객A 요청A 커서로 요청B 메시지 커서 교차 사용 거부(22023)',
  $q$select * from public.gorae_chat_list(current_setting('ag032.req_a')::uuid, current_setting('ag032.rb_msg')::uuid, 50)$q$, '22023');
select set_config('request.jwt.claim.sub','00000000-0000-0000-0000-00000000a202',true);
select set_config('request.jwt.claims','{"sub":"00000000-0000-0000-0000-00000000a202","role":"authenticated"}',true);
select ag032_harness.chk('ISO-44 고객B 자기 요청B 방·메시지 1건만 조회',
  (select count(*) from public.gorae_chat_rooms) = 1 and (select count(*) from public.gorae_chat_messages) = 1, '');
select set_config('request.jwt.claim.sub','00000000-0000-0000-0000-00000000b202',true);
select set_config('request.jwt.claims','{"sub":"00000000-0000-0000-0000-00000000b202","role":"authenticated"}',true);
select ag032_harness.chk('ISO-45 미선정 업체2 방·메시지 0건(RLS)',
  (select count(*) from public.gorae_chat_rooms) = 0 and (select count(*) from public.gorae_chat_messages) = 0, '');

-- ---------------------------------------------------------------------------
-- 8. 업체 상태 변경 — 정지/미승인 업체 즉시 차단, 고객 조회는 유지
-- ---------------------------------------------------------------------------
reset role;
update public.gorae_accounts set status = 'suspended' where user_id = '00000000-0000-0000-0000-00000000b201';
set local role authenticated;
select set_config('request.jwt.claim.sub','00000000-0000-0000-0000-00000000b201',true);
select set_config('request.jwt.claims','{"sub":"00000000-0000-0000-0000-00000000b201","role":"authenticated"}',true);
select ag032_harness.expect_err('ISO-50 정지 업체1 chat_open 차단(42501)',
  $q$select public.gorae_chat_open(current_setting('ag032.req_a')::uuid)$q$, '42501');
select ag032_harness.expect_err('ISO-51 정지 업체1 chat_send 차단(42501)',
  $q$select public.gorae_chat_send(current_setting('ag032.req_a')::uuid,'v1-00000050','정지 후 메시지')$q$, '42501');
select ag032_harness.expect_err('ISO-52 정지 업체1 chat_list 차단(42501)',
  $q$select * from public.gorae_chat_list(current_setting('ag032.req_a')::uuid)$q$, '42501');
select ag032_harness.chk('ISO-53 정지 업체1 방·메시지 0건(RLS)',
  (select count(*) from public.gorae_chat_rooms) = 0 and (select count(*) from public.gorae_chat_messages) = 0, '');
select set_config('request.jwt.claim.sub','00000000-0000-0000-0000-00000000a201',true);
select set_config('request.jwt.claims','{"sub":"00000000-0000-0000-0000-00000000a201","role":"authenticated"}',true);
select ag032_harness.chk('ISO-54 정지 업체의 방이라도 고객A 본인 채팅 조회는 유지',
  (select count(*) from public.gorae_chat_list(current_setting('ag032.req_a')::uuid)) > 0, '');

reset role;
update public.gorae_accounts set status = 'pending' where user_id = '00000000-0000-0000-0000-00000000b201';
set local role authenticated;
select set_config('request.jwt.claim.sub','00000000-0000-0000-0000-00000000b201',true);
select set_config('request.jwt.claims','{"sub":"00000000-0000-0000-0000-00000000b201","role":"authenticated"}',true);
select ag032_harness.expect_err('ISO-55 미승인(pending) 상태 업체1 chat_open 차단(42501)',
  $q$select public.gorae_chat_open(current_setting('ag032.req_a')::uuid)$q$, '42501');

reset role;
update public.gorae_accounts set status = 'approved' where user_id = '00000000-0000-0000-0000-00000000b201';
set local role authenticated;
select set_config('request.jwt.claim.sub','00000000-0000-0000-0000-00000000b201',true);
select set_config('request.jwt.claims','{"sub":"00000000-0000-0000-0000-00000000b201","role":"authenticated"}',true);
select ag032_harness.chk('ISO-56 승인 복원 후 업체1 채팅 조회 재허용',
  (select count(*) from public.gorae_chat_list(current_setting('ag032.req_a')::uuid)) > 0, '');

-- ---------------------------------------------------------------------------
-- 9. 직접 DML·권한 상승 차단
-- ---------------------------------------------------------------------------
select set_config('request.jwt.claim.sub','00000000-0000-0000-0000-00000000a201',true);
select set_config('request.jwt.claims','{"sub":"00000000-0000-0000-0000-00000000a201","role":"authenticated"}',true);
select ag032_harness.chk('ISO-60 authenticated 채팅 테이블 select 외 DML 권한 없음',
  has_table_privilege(current_user, 'public.gorae_chat_messages', 'select')
  and not has_table_privilege(current_user, 'public.gorae_chat_messages', 'insert')
  and not has_table_privilege(current_user, 'public.gorae_chat_messages', 'update')
  and not has_table_privilege(current_user, 'public.gorae_chat_messages', 'delete')
  and not has_table_privilege(current_user, 'public.gorae_chat_rooms', 'insert')
  and not has_table_privilege(current_user, 'public.gorae_chat_rooms', 'update')
  and not has_table_privilege(current_user, 'public.gorae_chat_rooms', 'delete'), '');
select ag032_harness.chk('ISO-61 authenticated 채팅 RPC 3종 execute 허용 · 내부 가드 함수는 불가',
  has_function_privilege(current_user, 'public.gorae_chat_open(uuid)', 'execute')
  and has_function_privilege(current_user, 'public.gorae_chat_send(uuid,text,text)', 'execute')
  and has_function_privilege(current_user, 'public.gorae_chat_list(uuid,uuid,integer)', 'execute')
  and not has_function_privilege(current_user, 'gorae_private.chat_contact_blocked(text)', 'execute')
  and not has_function_privilege(current_user, 'gorae_private.approve_vendor(uuid)', 'execute'), '');
select ag032_harness.expect_err('ISO-62 고객A 채팅 메시지 테이블 직접 INSERT 거부(42501)',
  $q$insert into public.gorae_chat_messages(request_id, sender_role, client_msg_id, body) values (current_setting('ag032.req_b')::uuid,'customer','direct-0001','직접 삽입 시도')$q$, '42501');
select ag032_harness.expect_err('ISO-63 고객A 채팅 방 테이블 직접 INSERT 거부(42501)',
  $q$insert into public.gorae_chat_rooms(request_id) values (current_setting('ag032.req_d')::uuid)$q$, '42501');
select ag032_harness.expect_err('ISO-64 고객A 채팅 메시지 직접 UPDATE 거부(42501)',
  $q$update public.gorae_chat_messages set body = '변조' where request_id = current_setting('ag032.req_a')::uuid$q$, '42501');
select ag032_harness.expect_err('ISO-65 고객A 채팅 메시지 직접 DELETE 거부(42501)',
  $q$delete from public.gorae_chat_messages where request_id = current_setting('ag032.req_a')::uuid$q$, '42501');
select ag032_harness.expect_err('ISO-66 고객A 채팅 방 last_message_at 직접 UPDATE 거부(42501)',
  $q$update public.gorae_chat_rooms set last_message_at = now() where request_id = current_setting('ag032.req_a')::uuid$q$, '42501');
select ag032_harness.expect_err('ISO-67 고객A 내부 가드 함수 직접 실행 거부(42501)',
  $q$select gorae_private.chat_contact_blocked('010-1234-5678')$q$, '42501');
select ag032_harness.expect_err('ISO-68 고객A 비공개 관계표 직접 조회 거부(42501)',
  $q$select 1 from gorae_private.quote_owners limit 1$q$, '42501');

-- 서비스 롤도 직접 쓰기 권한은 없다(읽기 select 만 부여, 상태 변경은 RPC/운영자 함수로만).
reset role;
set local role service_role;
select ag032_harness.chk('INV-01 service_role 채팅 테이블 select 만 보유(insert/update/delete 없음)',
  has_table_privilege(current_user, 'public.gorae_chat_messages', 'select')
  and not has_table_privilege(current_user, 'public.gorae_chat_messages', 'insert')
  and not has_table_privilege(current_user, 'public.gorae_chat_messages', 'update')
  and not has_table_privilege(current_user, 'public.gorae_chat_messages', 'delete'), '');

-- ---------------------------------------------------------------------------
-- 10. 불변식 — 테이블/RLS/정책/신원 컬럼/함수 속성
-- ---------------------------------------------------------------------------
reset role;
do $$
declare n int;
begin
  select count(*) into n from pg_catalog.pg_class c join pg_catalog.pg_namespace ns on ns.oid = c.relnamespace
   where (ns.nspname = 'public' and c.relname in ('gorae_accounts','gorae_catalog','gorae_requests','gorae_quotes','gorae_selections','gorae_chat_rooms','gorae_chat_messages'))
      or (ns.nspname = 'gorae_private' and c.relname in ('request_owners','invitations','quote_owners'));
  perform ag032_harness.chk('INV-02 거래·채팅 테이블 10개 존재(기존 8 + 신규 2)', n = 10, 'tables=' || n);

  select count(*) into n from pg_catalog.pg_class c join pg_catalog.pg_namespace ns on ns.oid = c.relnamespace
   where ((ns.nspname = 'public' and c.relname in ('gorae_accounts','gorae_catalog','gorae_requests','gorae_quotes','gorae_selections','gorae_chat_rooms','gorae_chat_messages'))
       or (ns.nspname = 'gorae_private' and c.relname in ('request_owners','invitations','quote_owners')))
     and c.relrowsecurity;
  perform ag032_harness.chk('INV-03 10개 테이블 모두 RLS 활성', n = 10, 'rls_enabled=' || n);

  select count(*) into n from information_schema.columns
   where table_schema = 'public' and table_name in ('gorae_chat_rooms','gorae_chat_messages')
     and column_name in ('customer_id','vendor_id','user_id','email','phone','address','name','sender_id');
  perform ag032_harness.chk('INV-04 공개 채팅 테이블에 신원·연락처 컬럼 없음', n = 0, 'identity_cols=' || n);

  select count(*) into n from pg_catalog.pg_policies
   where schemaname in ('public','gorae_private');
  perform ag032_harness.chk('INV-05 RLS 정책 7개(기존 5 + 채팅 2)', n = 7, 'policies=' || n);

  select count(*) into n from pg_catalog.pg_policies
   where schemaname = 'public' and tablename in ('gorae_chat_rooms','gorae_chat_messages')
     and cmd = 'SELECT' and roles = array['authenticated']::name[];
  perform ag032_harness.chk('INV-06 채팅 정책은 authenticated SELECT 2개뿐(쓰기 정책 없음)', n = 2, 'chat_select_policies=' || n);

  select count(*) into n from pg_catalog.pg_proc p join pg_catalog.pg_namespace ns on ns.oid = p.pronamespace
   where ns.nspname = 'public' and p.proname in ('gorae_chat_open','gorae_chat_send','gorae_chat_list')
     and p.prosecdef and p.proconfig @> array['search_path=""']::text[];
  perform ag032_harness.chk('INV-07 공개 채팅 RPC 3종 SECURITY DEFINER + 고정 search_path', n = 3, 'rpc=' || n);

  select count(*) into n from pg_catalog.pg_proc p join pg_catalog.pg_namespace ns on ns.oid = p.pronamespace
   where ns.nspname = 'gorae_private' and p.proname in ('chat_member_role','chat_contact_blocked')
     and p.prosecdef and p.proconfig @> array['search_path=""']::text[];
  perform ag032_harness.chk('INV-08 비공개 채팅 판정·가드 함수 2종 SECURITY DEFINER + 고정 search_path', n = 2, 'private_fn=' || n);

  select count(*) into n from pg_catalog.pg_class c join pg_catalog.pg_namespace ns on ns.oid = c.relnamespace
   where ns.nspname = 'public' and c.relname in ('gorae_chat_rooms','gorae_chat_messages') and c.relkind = 'r';
  perform ag032_harness.chk('INV-09 채팅 신규 테이블 2개는 public 일반 테이블', n = 2, 'new_tables=' || n);
end $$;

-- ---------------------------------------------------------------------------
-- 결과 출력 + 실패 시 예외(롤백)
-- ---------------------------------------------------------------------------
reset role;
select 'AG032|' || case when ok then 'PASS' else 'FAIL' end || '|' || name || '|' || coalesce(detail, '')
  from ag032_harness.results order by seq;
select 'AG032|SUMMARY|pass=' || count(*) filter (where ok) || '|fail=' || count(*) filter (where not ok) || '|total=' || count(*)
  from ag032_harness.results;

do $$
declare v_fail int;
begin
  select count(*) filter (where not ok) into v_fail from ag032_harness.results;
  if v_fail > 0 then
    raise exception 'AG-032 post-selection chat test failed: % check(s)', v_fail;
  end if;
end $$;

rollback;
\echo 'AG-032 post-selection chat test completed; transaction rolled back'
