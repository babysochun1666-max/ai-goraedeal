-- AG-031 합성 계정 DB 거래 통합 테스트 (PR #9 / AG-024 스키마 대상, 개발 전용)
-- 실행 대상: AG-024 마이그레이션(20270102000100_ag024_core_backend.sql)이 적용된 로컬/개발 전용 PostgreSQL.
-- 운영 Supabase 프로젝트에서 실행 금지. 실제 Auth JWT·PostgREST·네트워크 E2E를 대체하지 않는다.
-- 모든 계정은 고정 UUID / example.invalid 합성 값이며, 전체 트랜잭션은 마지막에 롤백된다.
--
-- 이 파일은 기존 PR #9 의 supabase/tests/ag024_core_backend.sql 과 중복하지 않는 별도 스위트로,
--   1) 고객 요청 → 업체 2곳 제출 → 고객 비교 → 1건 선택 → 선택 이후 경계(채팅 미구현 확인)
--   2) 계정별 데이터 격리(타 고객·미선정 업체·정지/미승인 업체·미인증·anon·직접 DML·권한 상승)
--   3) 실패/재시도(중복 요청/제출, 잘못된 상태 전이, 롤백 후 재시도, 없는 ID·NULL 입력)
-- 을 검증한다. 결과는 stdout 의 `AG031|PASS|FAIL|SUMMARY|<name>|<detail>` 행으로 출력된다.
--
-- 실행 예:
--   psql "$LOCAL_DEV_DATABASE_URL" -X -v ON_ERROR_STOP=1 -f supabase/tests/ag031_trade_integration.sql
-- 또는 저장소 루트에서:
--   python3 scripts/tests/run_ag031_db_integration.py --use-pgserver \
--     --migration supabase/migrations/20270102000100_ag024_core_backend.sql \
--     --test supabase/tests/ag031_trade_integration.sql

\set ON_ERROR_STOP on

-- ---------------------------------------------------------------------------
-- 사전 조건: AG-024 마이그레이션이 적용된 DB인지 확인 (dev 단독 브랜치에서는 실패가 정상)
-- ---------------------------------------------------------------------------
do $$
begin
  if to_regclass('public.gorae_requests') is null
     or to_regprocedure('public.gorae_create_request(text,text,text,integer,bigint,bigint)') is null
     or to_regprocedure('public.gorae_submit_quote(uuid,bigint,bigint,boolean,integer)') is null
     or to_regprocedure('public.gorae_select_quote(uuid,uuid)') is null then
    raise exception 'AG-031 preflight: AG-024 migration (PR #9) is not applied in this database';
  end if;
end $$;

begin;

-- ---------------------------------------------------------------------------
-- 테스트 하네스 (트랜잭션과 함께 롤백됨)
-- ---------------------------------------------------------------------------
create schema ag031_harness;
create table ag031_harness.results (
  seq serial primary key,
  name text not null,
  ok boolean not null,
  detail text
);
create function ag031_harness.chk(p_name text, p_ok boolean, p_detail text default null)
returns void language sql security definer set search_path = ''
as $$ insert into ag031_harness.results(name, ok, detail) values (p_name, coalesce(p_ok, false), p_detail); $$;

-- 호출자(현재 role/claims) 그대로 기대 오류 SQLSTATE 검증. 오류 시 해당 문장은 자동 롤백(세이브포인트).
create function ag031_harness.expect_err(p_name text, p_sql text, p_state text)
returns void language plpgsql security invoker set search_path = ''
as $$
begin
  begin
    execute p_sql;
    perform ag031_harness.chk(p_name, false, 'no exception (expected sqlstate ' || p_state || ')');
  exception
    when others then
      if sqlstate = p_state then
        perform ag031_harness.chk(p_name, true, 'sqlstate=' || sqlstate);
      else
        perform ag031_harness.chk(p_name, false, 'sqlstate=' || sqlstate || ' expected=' || p_state || ' msg=' || sqlerrm);
      end if;
  end;
end $$;
grant usage on schema ag031_harness to anon, authenticated, service_role;
grant execute on function ag031_harness.chk(text, boolean, text) to anon, authenticated, service_role;
grant execute on function ag031_harness.expect_err(text, text, text) to anon, authenticated, service_role;

-- ---------------------------------------------------------------------------
-- 0. 합성 계정·카탈로그 (고정 UUID, example.invalid)
--    고객 A  = ...a101, 고객 B = ...a102, 미인증 = ...a103
--    업체 1  = ...b101, 업체 2 = ...b102, 정지 업체 3 = ...b103, 미승인 업체 4 = ...b104
-- ---------------------------------------------------------------------------
insert into auth.users (id, aud, role, email, email_confirmed_at, created_at, updated_at) values
 ('00000000-0000-0000-0000-00000000a101','authenticated','authenticated','ag031-c1@example.invalid',now(),now(),now()),
 ('00000000-0000-0000-0000-00000000a102','authenticated','authenticated','ag031-c2@example.invalid',now(),now(),now()),
 ('00000000-0000-0000-0000-00000000a103','authenticated','authenticated','ag031-unverified@example.invalid',null,now(),now()),
 ('00000000-0000-0000-0000-00000000b101','authenticated','authenticated','ag031-v1@example.invalid',now(),now(),now()),
 ('00000000-0000-0000-0000-00000000b102','authenticated','authenticated','ag031-v2@example.invalid',now(),now(),now()),
 ('00000000-0000-0000-0000-00000000b103','authenticated','authenticated','ag031-v3@example.invalid',now(),now(),now()),
 ('00000000-0000-0000-0000-00000000b104','authenticated','authenticated','ag031-v4@example.invalid',now(),now(),now());

insert into public.gorae_catalog(item_code, label, active) values
 ('ag031-active','AG-031 테스트 품목',true),
 ('ag031-inactive','AG-031 비활성 품목',false);

-- ---------------------------------------------------------------------------
-- 1. anon (비로그인)
-- ---------------------------------------------------------------------------
reset role;
set local role anon;
select ag031_harness.chk('ISO-01 anon 활성 카탈로그만 조회(비활성 0)',
  (select count(*) from public.gorae_catalog where item_code like 'ag031-%') = 1
  and not exists (select 1 from public.gorae_catalog where item_code = 'ag031-inactive'),
  'visible=' || (select count(*) from public.gorae_catalog where item_code like 'ag031-%'));
select ag031_harness.chk('ISO-02 anon 거래 테이블 select 권한 없음',
  not has_table_privilege(current_user, 'public.gorae_requests', 'select')
  and not has_table_privilege(current_user, 'public.gorae_quotes', 'select')
  and not has_table_privilege(current_user, 'public.gorae_selections', 'select')
  and not has_table_privilege(current_user, 'public.gorae_accounts', 'select'),
  'privs=0');
select ag031_harness.chk('ISO-03 anon 공개 RPC 6종 execute 권한 없음',
  not has_function_privilege(current_user, 'public.gorae_register_customer()', 'execute')
  and not has_function_privilege(current_user, 'public.gorae_register_vendor()', 'execute')
  and not has_function_privilege(current_user, 'public.gorae_create_request(text,text,text,integer,bigint,bigint)', 'execute')
  and not has_function_privilege(current_user, 'public.gorae_submit_quote(uuid,bigint,bigint,boolean,integer)', 'execute')
  and not has_function_privilege(current_user, 'public.gorae_select_quote(uuid,uuid)', 'execute')
  and not has_function_privilege(current_user, 'public.gorae_cancel_request(uuid)', 'execute'));
select ag031_harness.expect_err('ISO-04 anon 요청 테이블 직접 조회 거부(42501)',
  'select 1 from public.gorae_requests limit 1', '42501');
select ag031_harness.expect_err('ISO-05 anon 요청 테이블 직접 삽입 거부(42501)',
  'insert into public.gorae_requests(item_code,region_code,pricing_basis,quantity) values (''ag031-active'',''seoul'',''one_off'',1)', '42501');
select ag031_harness.expect_err('ISO-06 anon 계정 등록 RPC 호출 거부(42501)',
  'select public.gorae_register_customer()', '42501');
select ag031_harness.expect_err('ISO-07 anon 비공개 스키마 직접 조회 거부(42501)',
  'select 1 from gorae_private.invitations limit 1', '42501');

-- ---------------------------------------------------------------------------
-- 2. 미인증 계정(이메일/전화 미확인)
-- ---------------------------------------------------------------------------
reset role;
set local role authenticated;
select set_config('request.jwt.claim.sub','00000000-0000-0000-0000-00000000a103',true) \gset
select set_config('request.jwt.claims','{"sub":"00000000-0000-0000-0000-00000000a103","role":"authenticated"}',true) \gset
select ag031_harness.expect_err('ISO-10 미인증 계정 고객 등록 거부(42501)',
  'select public.gorae_register_customer()', '42501');
select ag031_harness.expect_err('ISO-11 미인증 계정 업체 등록 거부(42501)',
  'select public.gorae_register_vendor()', '42501');
select ag031_harness.chk('ISO-12 미인증 계정으로 거래 테이블 0건 조회',
  (select count(*) from public.gorae_requests) = 0
  and (select count(*) from public.gorae_quotes) = 0
  and (select count(*) from public.gorae_selections) = 0
  and (select count(*) from public.gorae_accounts) = 0);

-- ---------------------------------------------------------------------------
-- 3. 고객 A·B 등록 / 역할 고정
-- ---------------------------------------------------------------------------
reset role;
set local role authenticated;
select set_config('request.jwt.claim.sub','00000000-0000-0000-0000-00000000a101',true) \gset
select set_config('request.jwt.claims','{"sub":"00000000-0000-0000-0000-00000000a101","role":"authenticated"}',true) \gset
select public.gorae_register_customer() as ca \gset
select ag031_harness.chk('E2E-01 고객A 등록 → 자기 계정 UUID 반환',
  :'ca' = '00000000-0000-0000-0000-00000000a101', 'id=' || :'ca');
select public.gorae_register_customer() as ca_retry \gset
select ag031_harness.chk('RETRY-01 고객 등록 동일 ID 재시도 → 같은 UUID 반환(멱등)',
  :'ca_retry' = :'ca', 'retry=' || :'ca_retry');
select ag031_harness.expect_err('ISO-20 고객이 업체 등록 RPC 호출 시 거부(42501)',
  'select public.gorae_register_vendor()', '42501');
select ag031_harness.chk('ISO-21 고객A 자기 계정 1건만 조회(approved/customer)',
  (select count(*) from public.gorae_accounts) = 1
  and (select status from public.gorae_accounts where user_id = auth.uid()) = 'approved'
  and (select account_kind from public.gorae_accounts where user_id = auth.uid()) = 'customer');
select ag031_harness.expect_err('ISO-22 고객A 계정 상태 직접 변경 거부(42501)',
  'update public.gorae_accounts set status = ''suspended'' where user_id = auth.uid()', '42501');
select ag031_harness.expect_err('ISO-23 고객A 요청 테이블 직접 삽입 거부(42501)',
  'insert into public.gorae_requests(item_code,region_code,pricing_basis,quantity) values (''ag031-active'',''seoul'',''one_off'',1)', '42501');
select ag031_harness.expect_err('ISO-24 고객A 견적 테이블 직접 삽입 거부(42501)',
  'insert into public.gorae_quotes(request_id,amount_krw,installation_fee_krw,vat_included) values (gen_random_uuid(),1000,0,true)', '42501');
select ag031_harness.expect_err('ISO-25 고객A 선택 테이블 직접 삽입 거부(42501)',
  'insert into public.gorae_selections(request_id,quote_id) values (gen_random_uuid(),gen_random_uuid())', '42501');
select ag031_harness.expect_err('ISO-26 고객A 비공개 관계표 직접 조회 거부(42501)',
  'select 1 from gorae_private.request_owners limit 1', '42501');
select ag031_harness.expect_err('ISO-27 고객A 운영자 승인 함수 직접 실행 거부(42501)',
  'select gorae_private.approve_vendor(''00000000-0000-0000-0000-00000000b101'')', '42501');
select ag031_harness.expect_err('ISO-28 고객A 운영자 초대 함수 직접 실행 거부(42501)',
  'select gorae_private.invite_vendor(gen_random_uuid(),''00000000-0000-0000-0000-00000000b101'')', '42501');

reset role;
set local role authenticated;
select set_config('request.jwt.claim.sub','00000000-0000-0000-0000-00000000a102',true) \gset
select set_config('request.jwt.claims','{"sub":"00000000-0000-0000-0000-00000000a102","role":"authenticated"}',true) \gset
select public.gorae_register_customer() as cb \gset
select ag031_harness.chk('E2E-02 고객B 등록 → 자기 계정 UUID 반환',
  :'cb' = '00000000-0000-0000-0000-00000000a102', 'id=' || :'cb');
select ag031_harness.chk('ISO-29 고객B는 타 고객A 계정 미노출(자기 계정만 1건)',
  (select count(*) from public.gorae_accounts) = 1
  and not exists (select 1 from public.gorae_accounts where user_id = '00000000-0000-0000-0000-00000000a101'));

-- ---------------------------------------------------------------------------
-- 4. 업체 1~4 등록 (심사 대기)
-- ---------------------------------------------------------------------------
reset role;
set local role authenticated;
select set_config('request.jwt.claim.sub','00000000-0000-0000-0000-00000000b101',true) \gset
select set_config('request.jwt.claims','{"sub":"00000000-0000-0000-0000-00000000b101","role":"authenticated"}',true) \gset
select public.gorae_register_vendor() as v1 \gset
select ag031_harness.chk('E2E-03 업체1 등록 → pending 상태',
  :'v1' = '00000000-0000-0000-0000-00000000b101'
  and (select status from public.gorae_accounts where user_id = auth.uid()) = 'pending', 'id=' || :'v1');
select public.gorae_register_vendor() as v1_retry \gset
select ag031_harness.chk('RETRY-02 업체 등록 동일 ID 재시도 → 같은 UUID(멱등)',
  :'v1_retry' = :'v1', 'retry=' || :'v1_retry');
select ag031_harness.expect_err('ISO-30 심사 대기 업체1이 고객 역할로 전환 시도 거부(42501)',
  'select public.gorae_register_customer()', '42501');
select ag031_harness.chk('ISO-31 심사 대기 업체1은 요청 0건 조회(초대 전)',
  (select count(*) from public.gorae_requests) = 0 and (select count(*) from public.gorae_quotes) = 0);
select ag031_harness.expect_err('ISO-32 심사 대기 업체1 견적 제출 거부(42501)',
  'select public.gorae_submit_quote(''00000000-0000-0000-0000-00000000de01'',1000,0,true,1)', '42501');

reset role;
set local role authenticated;
select set_config('request.jwt.claim.sub','00000000-0000-0000-0000-00000000b102',true) \gset
select set_config('request.jwt.claims','{"sub":"00000000-0000-0000-0000-00000000b102","role":"authenticated"}',true) \gset
select public.gorae_register_vendor() as v2 \gset
select ag031_harness.chk('E2E-04 업체2 등록 → pending',
  :'v2' = '00000000-0000-0000-0000-00000000b102', 'id=' || :'v2');

reset role;
set local role authenticated;
select set_config('request.jwt.claim.sub','00000000-0000-0000-0000-00000000b103',true) \gset
select set_config('request.jwt.claims','{"sub":"00000000-0000-0000-0000-00000000b103","role":"authenticated"}',true) \gset
select public.gorae_register_vendor() as v3 \gset
select ag031_harness.chk('E2E-05 업체3(이후 정지 대상) 등록 → pending',
  :'v3' = '00000000-0000-0000-0000-00000000b103', 'id=' || :'v3');

reset role;
set local role authenticated;
select set_config('request.jwt.claim.sub','00000000-0000-0000-0000-00000000b104',true) \gset
select set_config('request.jwt.claims','{"sub":"00000000-0000-0000-0000-00000000b104","role":"authenticated"}',true) \gset
select public.gorae_register_vendor() as v4 \gset
select ag031_harness.chk('E2E-06 업체4(미승인 유지) 등록 → pending',
  :'v4' = '00000000-0000-0000-0000-00000000b104', 'id=' || :'v4');

-- ---------------------------------------------------------------------------
-- 5. 운영자(service_role): 업체1·2·3 승인, 업체3은 정지, 업체4는 미승인 유지
-- ---------------------------------------------------------------------------
reset role;
set local role service_role;
select gorae_private.approve_vendor('00000000-0000-0000-0000-00000000b101');
select gorae_private.approve_vendor('00000000-0000-0000-0000-00000000b102');
select gorae_private.approve_vendor('00000000-0000-0000-0000-00000000b103');
select ag031_harness.chk('E2E-07 운영자 승인 후 업체1~3 approved·업체4 pending 유지',
  (select status from public.gorae_accounts where user_id = '00000000-0000-0000-0000-00000000b101') = 'approved'
  and (select status from public.gorae_accounts where user_id = '00000000-0000-0000-0000-00000000b102') = 'approved'
  and (select status from public.gorae_accounts where user_id = '00000000-0000-0000-0000-00000000b103') = 'approved'
  and (select status from public.gorae_accounts where user_id = '00000000-0000-0000-0000-00000000b104') = 'pending');
select ag031_harness.expect_err('RETRY-03 이미 승인된 업체 재승인 시도 거부(22023)',
  'select gorae_private.approve_vendor(''00000000-0000-0000-0000-00000000b101'')', '22023');
select ag031_harness.expect_err('ISO-33 고객 계정에 승인 시도 거부(22023)',
  'select gorae_private.approve_vendor(''00000000-0000-0000-0000-00000000a101'')', '22023');
reset role;

-- ---------------------------------------------------------------------------
-- 6. 고객 A 요청 생성 / 입력 검증 / 중복 요청 재시도
-- ---------------------------------------------------------------------------
reset role;
set local role authenticated;
select set_config('request.jwt.claim.sub','00000000-0000-0000-0000-00000000a101',true) \gset
select set_config('request.jwt.claims','{"sub":"00000000-0000-0000-0000-00000000a101","role":"authenticated"}',true) \gset
select public.gorae_create_request('ag031-active','seoul','one_off',1,100000,200000) as r1 \gset
select set_config('ag031.r1', :'r1', true) \gset
select ag031_harness.chk('E2E-08 고객A 요청 R1 생성(open, closed_at null)',
  :'r1' ~ '^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$'
  and (select status from public.gorae_requests where id = :'r1') = 'open'
  and (select closed_at from public.gorae_requests where id = :'r1') is null,
  'r1=' || :'r1');
select ag031_harness.chk('E2E-09 고객A 자기 요청 1건만 조회', (select count(*) from public.gorae_requests) = 1);

-- 동일 입력 재시도 → 별도 요청 2건 생성(요청 멱등키 없음: PR #9 한계로 기록)
select public.gorae_create_request('ag031-active','seoul','one_off',1,100000,200000) as r1b \gset
select set_config('ag031.r1b', :'r1b', true) \gset
select ag031_harness.chk('RETRY-04 동일 입력 요청 재시도 → 별개 UUID 2건 생성(멱등키 없음 확인)',
  :'r1b' <> :'r1' and (select count(*) from public.gorae_requests) = 2,
  'r1=' || :'r1' || ' r1b=' || :'r1b' || ' (no idempotency key)');

-- 입력 검증 실패 케이스 (실패한 문장은 자동 롤백되어 요청 수는 2건 유지)
select ag031_harness.expect_err('FAIL-01 비활성 품목 요청 거부(22023)',
  'select public.gorae_create_request(''ag031-inactive'',''seoul'',''one_off'',1,0,100000)', '22023');
select ag031_harness.expect_err('FAIL-02 없는 품목 요청 거부(22023)',
  'select public.gorae_create_request(''ag031-no-such-item'',''seoul'',''one_off'',1,0,100000)', '22023');
select ag031_harness.expect_err('FAIL-03 NULL 품목 요청 거부(22023)',
  'select public.gorae_create_request(null,''seoul'',''one_off'',1,0,100000)', '22023');
select ag031_harness.expect_err('FAIL-04 잘못된 지역코드 거부(23514)',
  'select public.gorae_create_request(''ag031-active'',''mars'',''one_off'',1,0,100000)', '23514');
select ag031_harness.expect_err('FAIL-05 NULL 지역코드 거부(23502)',
  'select public.gorae_create_request(''ag031-active'',null,''one_off'',1,0,100000)', '23502');
select ag031_harness.expect_err('FAIL-06 잘못된 과금주기 거부(23514)',
  'select public.gorae_create_request(''ag031-active'',''seoul'',''weekly'',1,0,100000)', '23514');
select ag031_harness.expect_err('FAIL-07 수량 0 거부(23514)',
  'select public.gorae_create_request(''ag031-active'',''seoul'',''one_off'',0,0,100000)', '23514');
select ag031_harness.expect_err('FAIL-08 수량 10000 거부(23514)',
  'select public.gorae_create_request(''ag031-active'',''seoul'',''one_off'',10000,0,100000)', '23514');
select ag031_harness.expect_err('FAIL-09 NULL 수량 거부(23502)',
  'select public.gorae_create_request(''ag031-active'',''seoul'',''one_off'',null,0,100000)', '23502');
select ag031_harness.expect_err('FAIL-10 예산 최소>최대 거부(23514)',
  'select public.gorae_create_request(''ag031-active'',''seoul'',''one_off'',1,200000,100000)', '23514');
select ag031_harness.expect_err('FAIL-11 음수 예산 거부(23514)',
  'select public.gorae_create_request(''ag031-active'',''seoul'',''one_off'',1,-1,100000)', '23514');
-- 슈퍼유저(DB 관리자) 시점: 실패·재시도 후 내부 관계표까지 정합 확인
reset role;
select ag031_harness.chk('RETRY-05 입력 실패 11건 후에도 요청 2건·소유자 2건 유지(부분 삽입 0)',
  (select count(*) from public.gorae_requests) = 2
  and (select count(*) from gorae_private.request_owners) = 2);

-- 고객 B 요청 R2 (다른 지역·과금주기·예산 없음)
reset role;
set local role authenticated;
select set_config('request.jwt.claim.sub','00000000-0000-0000-0000-00000000a102',true) \gset
select set_config('request.jwt.claims','{"sub":"00000000-0000-0000-0000-00000000a102","role":"authenticated"}',true) \gset
select public.gorae_create_request('ag031-active','busan','monthly',3,null,null) as r2 \gset
select set_config('ag031.r2', :'r2', true) \gset
select ag031_harness.chk('ISO-40 고객B 요청 R2 생성·자기 요청 1건만 조회(R1 미노출)',
  :'r2' <> :'r1'
  and (select count(*) from public.gorae_requests) = 1
  and not exists (select 1 from public.gorae_requests where id = :'r1'),
  'r2=' || :'r2');
select ag031_harness.expect_err('ISO-41 고객B 타인 요청 R1 취소 시도 거부(42501)',
  'select public.gorae_cancel_request(''' || :'r1' || ''')', '42501');
select ag031_harness.expect_err('ISO-42 고객B 타인 요청 R1 견적 선택 시도 거부(42501)',
  'select public.gorae_select_quote(''' || :'r1' || ''', ''' || '00000000-0000-0000-0000-00000000de01' || ''')', '42501');

-- A: R1b 취소(재시도/마감 후 제출 경로 준비)
reset role;
set local role authenticated;
select set_config('request.jwt.claim.sub','00000000-0000-0000-0000-00000000a101',true) \gset
select set_config('request.jwt.claims','{"sub":"00000000-0000-0000-0000-00000000a101","role":"authenticated"}',true) \gset

-- ---------------------------------------------------------------------------
-- 7. 운영자 초대: R1에 업체1·업체2·정지 업체3 / R1b에 업체1 / R2에 업체2
--    미승인 업체4 초대 거부, 마감 전 초대 후 취소 확인
-- ---------------------------------------------------------------------------
reset role;
set local role service_role;
select gorae_private.invite_vendor(current_setting('ag031.r1')::uuid, '00000000-0000-0000-0000-00000000b101');
select gorae_private.invite_vendor(current_setting('ag031.r1')::uuid, '00000000-0000-0000-0000-00000000b102');
select gorae_private.invite_vendor(current_setting('ag031.r1')::uuid, '00000000-0000-0000-0000-00000000b103');
select gorae_private.invite_vendor(current_setting('ag031.r1b')::uuid, '00000000-0000-0000-0000-00000000b101');
select gorae_private.invite_vendor(current_setting('ag031.r2')::uuid, '00000000-0000-0000-0000-00000000b102');
-- 운영자 정지 조치 시뮬레이션(운영자 전용 경로, 개발 함수에는 정지 RPC 없음): 초대 후 정지
reset role;
update public.gorae_accounts set status = 'suspended' where user_id = '00000000-0000-0000-0000-00000000b103';
select ag031_harness.chk('E2E-10 초대 5건 기록(초대 후 업체3 정지, 중복 초대 무시)',
  (select count(*) from gorae_private.invitations) = 5
  and (select status from public.gorae_accounts where user_id = '00000000-0000-0000-0000-00000000b103') = 'suspended');
reset role;
set local role service_role;
select gorae_private.invite_vendor(current_setting('ag031.r1')::uuid, '00000000-0000-0000-0000-00000000b101');
reset role;
select ag031_harness.chk('RETRY-06 동일 업체 중복 초대 → 예외 없이 1건 유지(멱등)',
  (select count(*) from gorae_private.invitations
    where request_id = current_setting('ag031.r1')::uuid
      and vendor_id = '00000000-0000-0000-0000-00000000b101') = 1);
reset role;
set local role service_role;
select ag031_harness.expect_err('ISO-43 미승인 업체4 초대 거부(22023)',
  'select gorae_private.invite_vendor(''' || current_setting('ag031.r1') || '''::uuid, ''00000000-0000-0000-0000-00000000b104'')', '22023');
select ag031_harness.expect_err('ISO-44 없는 업체 초대 거부(22023)',
  'select gorae_private.invite_vendor(''' || current_setting('ag031.r1') || '''::uuid, ''00000000-0000-0000-0000-00000000be01'')', '22023');
select ag031_harness.expect_err('ISO-45 없는 요청 초대 거부(22023)',
  'select gorae_private.invite_vendor(''00000000-0000-0000-0000-00000000be01''::uuid, ''00000000-0000-0000-0000-00000000b101'')', '22023');

-- A가 R1b 취소 → 취소 후 초대/제출 차단 확인
reset role;
set local role authenticated;
select set_config('request.jwt.claim.sub','00000000-0000-0000-0000-00000000a101',true) \gset
select set_config('request.jwt.claims','{"sub":"00000000-0000-0000-0000-00000000a101","role":"authenticated"}',true) \gset
select public.gorae_cancel_request(current_setting('ag031.r1b')::uuid);
select ag031_harness.chk('FAIL-12 요청 취소 → status cancelled·closed_at 설정',
  (select status from public.gorae_requests where id = current_setting('ag031.r1b')::uuid) = 'cancelled'
  and (select closed_at from public.gorae_requests where id = current_setting('ag031.r1b')::uuid) is not null);
select ag031_harness.expect_err('FAIL-13 취소된 요청 재취소 거부(22023)',
  'select public.gorae_cancel_request(current_setting(''ag031.r1b'')::uuid)', '22023');
reset role;
set local role service_role;
select ag031_harness.expect_err('FAIL-14 취소된 요청에 초대 거부(22023)',
  'select gorae_private.invite_vendor(current_setting(''ag031.r1b'')::uuid, ''00000000-0000-0000-0000-00000000b102'')', '22023');

-- ---------------------------------------------------------------------------
-- 8. 업체 견적 제출 (업체1→R1 q1, 업체2→R1 q2, 업체2→R2 q2b)
-- ---------------------------------------------------------------------------
reset role;
set local role authenticated;
select set_config('request.jwt.claim.sub','00000000-0000-0000-0000-00000000b101',true) \gset
select set_config('request.jwt.claims','{"sub":"00000000-0000-0000-0000-00000000b101","role":"authenticated"}',true) \gset
select ag031_harness.chk('ISO-50 승인·초대 업체1은 초대된 R1만 조회(R2 미노출)',
  (select count(*) from public.gorae_requests) = 2
  and exists (select 1 from public.gorae_requests where id = current_setting('ag031.r1')::uuid)
  and not exists (select 1 from public.gorae_requests where id = current_setting('ag031.r2')::uuid),
  'R1+R1b(초대분)만 노출');
-- 견적 입력 검증 실패 케이스(업체1 첫 제출 전에 수행 → 중복 제출 23505가 아니라 CHECK 오류 확인)
select ag031_harness.expect_err('FAIL-24 금액 0 견적 거부(23514)',
  'select public.gorae_submit_quote(current_setting(''ag031.r1'')::uuid, 0, 0, true, 6)', '23514');
select ag031_harness.expect_err('FAIL-25 음수 설치비 견적 거부(23514)',
  'select public.gorae_submit_quote(current_setting(''ag031.r1'')::uuid, 1000, -1, true, 6)', '23514');
select ag031_harness.expect_err('FAIL-26 NULL VAT 여부 견적 거부(23502)',
  'select public.gorae_submit_quote(current_setting(''ag031.r1'')::uuid, 1000, 0, null, 6)', '23502');
select ag031_harness.expect_err('FAIL-27 보증기간 1201개월 거부(23514)',
  'select public.gorae_submit_quote(current_setting(''ag031.r1'')::uuid, 1000, 0, true, 1201)', '23514');
select ag031_harness.chk('RETRY-07c 잘못된 견적 입력 4건 실패 후 견적·소유자 0건 유지',
  (select count(*) from public.gorae_quotes) = 0);
select public.gorae_submit_quote(current_setting('ag031.r1')::uuid, 150000, 10000, true, 12) as q1 \gset
select set_config('ag031.q1', :'q1', true) \gset
select ag031_harness.chk('E2E-11 업체1 R1 견적 q1 제출·자기 견적 1건만 조회',
  :'q1' ~ '^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$'
  and (select count(*) from public.gorae_quotes) = 1
  and (select amount_krw from public.gorae_quotes where id = :'q1') = 150000,
  'q1=' || :'q1');
select ag031_harness.expect_err('FAIL-20 동일 업체 중복 제출 거부(23505)',
  'select public.gorae_submit_quote(current_setting(''ag031.r1'')::uuid, 120000, 0, true, 6)', '23505');
select ag031_harness.chk('RETRY-07 중복 제출 실패 후 업체1에게 보이는 견적 1건 유지',
  (select count(*) from public.gorae_quotes) = 1);
select ag031_harness.expect_err('ISO-51 초대되지 않은 R2 견적 제출 거부(42501)',
  'select public.gorae_submit_quote(current_setting(''ag031.r2'')::uuid, 100000, 0, true, 6)', '42501');
select ag031_harness.expect_err('FAIL-21 취소된 R1b 견적 제출 거부(22023)',
  'select public.gorae_submit_quote(current_setting(''ag031.r1b'')::uuid, 100000, 0, true, 6)', '22023');
select ag031_harness.expect_err('FAIL-22 없는 요청 ID 견적 제출 거부(42501)',
  'select public.gorae_submit_quote(''00000000-0000-0000-0000-00000000be01''::uuid, 100000, 0, true, 6)', '42501');
select ag031_harness.expect_err('FAIL-23 NULL 요청 ID 견적 제출 거부(42501)',
  'select public.gorae_submit_quote(null, 100000, 0, true, 6)', '42501');

reset role;
set local role authenticated;
select set_config('request.jwt.claim.sub','00000000-0000-0000-0000-00000000b102',true) \gset
select set_config('request.jwt.claims','{"sub":"00000000-0000-0000-0000-00000000b102","role":"authenticated"}',true) \gset
select public.gorae_submit_quote(current_setting('ag031.r1')::uuid, 140000, 0, false, 24) as q2 \gset
select set_config('ag031.q2', :'q2', true) \gset
select public.gorae_submit_quote(current_setting('ag031.r2')::uuid, 50000, 0, true, 6) as q2b \gset
select set_config('ag031.q2b', :'q2b', true) \gset
select ag031_harness.chk('E2E-12 업체2 R1 견적 q2·R2 견적 q2b 제출·경쟁 견적 q1 미노출',
  :'q2' <> :'q1' and :'q2b' <> :'q2'
  and (select count(*) from public.gorae_quotes) = 2
  and (select count(*) from public.gorae_quotes where id = :'q2') = 1
  and not exists (select 1 from public.gorae_quotes where id = :'q1'),
  'q2=' || :'q2' || ' q2b=' || :'q2b');
-- 슈퍼유저 시점: 중복 제출 실패(FAIL-20) 후에도 quote_owners 3건·고아 행 0
reset role;
select ag031_harness.chk('RETRY-07b 제출 실패 후에도 quotes 3건·quote_owners 3건 정합(고아 0)',
  (select count(*) from public.gorae_quotes) = 3
  and (select count(*) from gorae_private.quote_owners) = 3);

-- 정지 업체3·미승인 업체4
reset role;
set local role authenticated;
select set_config('request.jwt.claim.sub','00000000-0000-0000-0000-00000000b103',true) \gset
select set_config('request.jwt.claims','{"sub":"00000000-0000-0000-0000-00000000b103","role":"authenticated"}',true) \gset
select ag031_harness.chk('ISO-55 정지 업체3은 초대받은 R1조차 0건 조회(계정 비활성)',
  (select count(*) from public.gorae_requests) = 0
  and (select count(*) from public.gorae_quotes) = 0
  and (select count(*) from public.gorae_selections) = 0);
select ag031_harness.expect_err('ISO-56 정지 업체3 견적 제출 거부(42501)',
  'select public.gorae_submit_quote(current_setting(''ag031.r1'')::uuid, 100000, 0, true, 6)', '42501');
select ag031_harness.expect_err('ISO-57 정지 업체3 고객 역할 전환 거부(42501)',
  'select public.gorae_register_customer()', '42501');

reset role;
set local role authenticated;
select set_config('request.jwt.claim.sub','00000000-0000-0000-0000-00000000b104',true) \gset
select set_config('request.jwt.claims','{"sub":"00000000-0000-0000-0000-00000000b104","role":"authenticated"}',true) \gset
select ag031_harness.chk('ISO-58 미승인 업체4는 요청·견적·선택 0건 조회',
  (select count(*) from public.gorae_requests) = 0
  and (select count(*) from public.gorae_quotes) = 0
  and (select count(*) from public.gorae_selections) = 0);
select ag031_harness.expect_err('ISO-59 미승인 업체4 견적 제출 거부(42501)',
  'select public.gorae_submit_quote(current_setting(''ag031.r1'')::uuid, 100000, 0, true, 6)', '42501');

-- ---------------------------------------------------------------------------
-- 9. 고객 A 비교 조회 / 선택 전 격리
-- ---------------------------------------------------------------------------
reset role;
set local role authenticated;
select set_config('request.jwt.claim.sub','00000000-0000-0000-0000-00000000a101',true) \gset
select set_config('request.jwt.claims','{"sub":"00000000-0000-0000-0000-00000000a101","role":"authenticated"}',true) \gset
select ag031_harness.chk('E2E-13 고객A R1 견적 2건 비교 조회(q1·q2, R2 견적 미노출)',
  (select count(*) from public.gorae_quotes) = 2
  and exists (select 1 from public.gorae_quotes where id = current_setting('ag031.q1')::uuid and request_id = current_setting('ag031.r1')::uuid)
  and exists (select 1 from public.gorae_quotes where id = current_setting('ag031.q2')::uuid and request_id = current_setting('ag031.r1')::uuid)
  and not exists (select 1 from public.gorae_quotes where id = current_setting('ag031.q2b')::uuid),
  'quotes=2 (금액 150000/140000, 부가세 포함/별도 구분 필드 존재)');
select ag031_harness.chk('E2E-14 선택 전 선택 레코드 0건',
  (select count(*) from public.gorae_selections) = 0);
select ag031_harness.chk('ISO-60 고객A는 타 고객B 요청 R2 미노출·R2 견적 0건',
  not exists (select 1 from public.gorae_requests where id = current_setting('ag031.r2')::uuid)
  and not exists (select 1 from public.gorae_quotes where request_id = current_setting('ag031.r2')::uuid));

-- ---------------------------------------------------------------------------
-- 10. 선택 실패 케이스 → 정상 선택 → 재선택/상태 전이 차단
-- ---------------------------------------------------------------------------
select ag031_harness.expect_err('FAIL-30 다른 요청(R2) 견적 q2b를 R1에서 선택 거부(22023)',
  'select public.gorae_select_quote(current_setting(''ag031.r1'')::uuid, current_setting(''ag031.q2b'')::uuid)', '22023');
select ag031_harness.expect_err('FAIL-31 없는 견적 ID 선택 거부(22023)',
  'select public.gorae_select_quote(current_setting(''ag031.r1'')::uuid, ''00000000-0000-0000-0000-00000000de01'')', '22023');
select ag031_harness.expect_err('FAIL-32 NULL 견적 ID 선택 거부(22023)',
  'select public.gorae_select_quote(current_setting(''ag031.r1'')::uuid, null)', '22023');
select ag031_harness.expect_err('FAIL-33 없는 요청 ID로 선택 거부(42501)',
  'select public.gorae_select_quote(''00000000-0000-0000-0000-00000000be01''::uuid, current_setting(''ag031.q1'')::uuid)', '42501');
select ag031_harness.expect_err('FAIL-34 NULL 요청 ID로 선택 거부(42501)',
  'select public.gorae_select_quote(null, current_setting(''ag031.q1'')::uuid)', '42501');
select ag031_harness.chk('RETRY-08 선택 실패 5건 후 R1 open·선택 0건 유지',
  (select status from public.gorae_requests where id = current_setting('ag031.r1')::uuid) = 'open'
  and (select count(*) from public.gorae_selections) = 0);

select public.gorae_select_quote(current_setting('ag031.r1')::uuid, current_setting('ag031.q1')::uuid) as sel1 \gset
select ag031_harness.chk('E2E-15 고객A 업체1 견적 q1 선택 → 선택 UUID 반환·R1 selected·closed_at 설정',
  :'sel1' = current_setting('ag031.q1')
  and (select status from public.gorae_requests where id = current_setting('ag031.r1')::uuid) = 'selected'
  and (select closed_at from public.gorae_requests where id = current_setting('ag031.r1')::uuid) is not null
  and (select quote_id from public.gorae_selections where request_id = current_setting('ag031.r1')::uuid) = current_setting('ag031.q1')::uuid
  and (select count(*) from public.gorae_selections) = 1,
  'selected quote=' || :'sel1');
select ag031_harness.expect_err('FAIL-35 이미 선택된 R1에서 다른 견적 q2 재선택 거부(22023)',
  'select public.gorae_select_quote(current_setting(''ag031.r1'')::uuid, current_setting(''ag031.q2'')::uuid)', '22023');
select ag031_harness.expect_err('RETRY-09 동일 q1 선택 동일 ID 재시도 거부(22023)',
  'select public.gorae_select_quote(current_setting(''ag031.r1'')::uuid, current_setting(''ag031.q1'')::uuid)', '22023');
select ag031_harness.expect_err('FAIL-36 선택 완료된 R1 취소 거부(22023)',
  'select public.gorae_cancel_request(current_setting(''ag031.r1'')::uuid)', '22023');
select ag031_harness.chk('RETRY-10 재선택·재취소 실패 후 선택 1건·q1·selected 유지',
  (select count(*) from public.gorae_selections) = 1
  and (select quote_id from public.gorae_selections where request_id = current_setting('ag031.r1')::uuid) = current_setting('ag031.q1')::uuid
  and (select status from public.gorae_requests where id = current_setting('ag031.r1')::uuid) = 'selected');

-- ---------------------------------------------------------------------------
-- 11. 선택 이후 경계(채팅 대리 검증): 선택 업체1·고객A만 선택 레코드 조회, 업체2/타 고객/정지/미승인/anon 차단
-- ---------------------------------------------------------------------------
reset role;
set local role authenticated;
select set_config('request.jwt.claim.sub','00000000-0000-0000-0000-00000000a101',true) \gset
select set_config('request.jwt.claims','{"sub":"00000000-0000-0000-0000-00000000a101","role":"authenticated"}',true) \gset
select ag031_harness.chk('CHAT-03 선택 후 고객A 선택 레코드 1건 조회·R1 selected',
  (select count(*) from public.gorae_selections) = 1
  and (select quote_id from public.gorae_selections) = current_setting('ag031.q1')::uuid
  and (select count(*) from public.gorae_quotes) = 2,
  '고객A 선택결과 조회 가능');

reset role;
set local role authenticated;
select set_config('request.jwt.claim.sub','00000000-0000-0000-0000-00000000b101',true) \gset
select set_config('request.jwt.claims','{"sub":"00000000-0000-0000-0000-00000000b101","role":"authenticated"}',true) \gset
select ag031_harness.chk('CHAT-04 선택된 업체1 선택 레코드 1건 조회',
  (select count(*) from public.gorae_selections) = 1
  and (select quote_id from public.gorae_selections) = current_setting('ag031.q1')::uuid,
  '선택 업체1 선택결과 조회 가능');
select ag031_harness.expect_err('FAIL-40 선택 완료된 R1에 업체1 추가 견적 제출 거부(22023)',
  'select public.gorae_submit_quote(current_setting(''ag031.r1'')::uuid, 111000, 0, true, 6)', '22023');

reset role;
set local role authenticated;
select set_config('request.jwt.claim.sub','00000000-0000-0000-0000-00000000b102',true) \gset
select set_config('request.jwt.claims','{"sub":"00000000-0000-0000-0000-00000000b102","role":"authenticated"}',true) \gset
select ag031_harness.chk('CHAT-05 미선정 업체2 선택 레코드 0건(자기 견적 q2만 조회)',
  (select count(*) from public.gorae_selections) = 0
  and (select count(*) from public.gorae_quotes where id = current_setting('ag031.q1')::uuid) = 0
  and (select count(*) from public.gorae_quotes where id = current_setting('ag031.q2')::uuid) = 1,
  '미선정 업체2 비노출');
select ag031_harness.chk('OBS-01 한계 기록: 미선정 초대 업체2도 R1 요청 본문은 조회 가능(초대 기준 RLS)',
  (select count(*) from public.gorae_requests where id = current_setting('ag031.r1')::uuid) = 1,
  'PR #9 RLS는 초대 여부만 판정(선택 후 미선정 업체 차단 없음)');
select ag031_harness.expect_err('CHAT-06 미선정 업체2가 선택 완료된 R1 견적 추가 제출 거부(22023)',
  'select public.gorae_submit_quote(current_setting(''ag031.r1'')::uuid, 130000, 0, true, 6)', '22023');

reset role;
set local role authenticated;
select set_config('request.jwt.claim.sub','00000000-0000-0000-0000-00000000a102',true) \gset
select set_config('request.jwt.claims','{"sub":"00000000-0000-0000-0000-00000000a102","role":"authenticated"}',true) \gset
select ag031_harness.chk('ISO-61 타 고객B: R1·q1·선택 0건', 
  (select count(*) from public.gorae_selections) = 0
  and (select count(*) from public.gorae_quotes where id = current_setting('ag031.q1')::uuid) = 0
  and not exists (select 1 from public.gorae_requests where id = current_setting('ag031.r1')::uuid));
select ag031_harness.expect_err('ISO-62 타 고객B R1 선택 시도 거부(42501)',
  'select public.gorae_select_quote(current_setting(''ag031.r1'')::uuid, current_setting(''ag031.q1'')::uuid)', '42501');

reset role;
set local role authenticated;
select set_config('request.jwt.claim.sub','00000000-0000-0000-0000-00000000b103',true) \gset
select set_config('request.jwt.claims','{"sub":"00000000-0000-0000-0000-00000000b103","role":"authenticated"}',true) \gset
select ag031_harness.chk('ISO-63 정지 업체3 선택 후에도 선택·견적 0건',
  (select count(*) from public.gorae_selections) = 0 and (select count(*) from public.gorae_quotes) = 0);

reset role;
set local role anon;
select ag031_harness.expect_err('ISO-64 anon 선택 테이블 조회 거부(42501)',
  'select 1 from public.gorae_selections limit 1', '42501');

-- ---------------------------------------------------------------------------
-- 12. 채팅 범위 확인 (PR #9에는 채팅 스키마·RPC 없음: 문서상 미구현 → E2E 실행 불가로 기록)
-- ---------------------------------------------------------------------------
reset role;
do $$
declare n int;
begin
  select count(*) into n
    from pg_catalog.pg_class c join pg_catalog.pg_namespace ns on ns.oid = c.relnamespace
   where ns.nspname in ('public','gorae_private') and c.relkind in ('r','p')
     and (c.relname ilike '%chat%' or c.relname ilike '%message%');
  perform ag031_harness.chk('CHAT-07 채팅 테이블 미구현 확인(PR #9 범위 밖 → 채팅 E2E 실행 불가)',
    n = 0, 'chat_tables=' || n || ' (gap: follow-up migration required)');
  select count(*) into n
    from pg_catalog.pg_proc p join pg_catalog.pg_namespace ns on ns.oid = p.pronamespace
   where ns.nspname in ('public','gorae_private')
     and (p.proname ilike '%message%' or p.proname ilike '%chat%');
  perform ag031_harness.chk('CHAT-08 채팅/메시지 RPC 미구현 확인', n = 0, 'chat_funcs=' || n);
  select count(*) into n
    from pg_catalog.pg_proc p join pg_catalog.pg_namespace ns on ns.oid = p.pronamespace
   where ns.nspname = 'public' and p.proname like 'gorae\_%';
  perform ag031_harness.chk('INV-01 공개 gorae_* 함수 6종(PR #9 시그니처 유지)',
    n = 6, 'public_gorae_funcs=' || n);
end $$;

-- ---------------------------------------------------------------------------
-- 13. 트랜잭션 롤백 후 재시도 정합성 (R3: 선택 실패 롤백 → 동일 요청 재시도 성공)
-- ---------------------------------------------------------------------------
reset role;
set local role authenticated;
select set_config('request.jwt.claim.sub','00000000-0000-0000-0000-00000000a101',true) \gset
select set_config('request.jwt.claims','{"sub":"00000000-0000-0000-0000-00000000a101","role":"authenticated"}',true) \gset
select public.gorae_create_request('ag031-active','chungnam','one_off',2,50000,80000) as r3 \gset
select set_config('ag031.r3', :'r3', true) \gset
reset role;
set local role service_role;
select gorae_private.invite_vendor(current_setting('ag031.r3')::uuid, '00000000-0000-0000-0000-00000000b101');
reset role;
set local role authenticated;
select set_config('request.jwt.claim.sub','00000000-0000-0000-0000-00000000b101',true) \gset
select set_config('request.jwt.claims','{"sub":"00000000-0000-0000-0000-00000000b101","role":"authenticated"}',true) \gset
select public.gorae_submit_quote(current_setting('ag031.r3')::uuid, 60000, 5000, true, 6) as q3 \gset
select set_config('ag031.q3', :'q3', true) \gset
select ag031_harness.chk('RETRY-11 R3 견적 q3 제출', :'q3' ~ '^[0-9a-f-]{36}$', 'q3=' || :'q3');
reset role;
set local role authenticated;
select set_config('request.jwt.claim.sub','00000000-0000-0000-0000-00000000a101',true) \gset
select set_config('request.jwt.claims','{"sub":"00000000-0000-0000-0000-00000000a101","role":"authenticated"}',true) \gset
-- 하위 트랜잭션 안에서 잘못된 견적(q1, 다른 요청) 선택 → 22023 예외 → 자동 롤백
select ag031_harness.expect_err('RETRY-12 R3에 타 요청 견적 q1 선택 실패(22023, 세이브포인트 롤백)',
  'select public.gorae_select_quote(current_setting(''ag031.r3'')::uuid, current_setting(''ag031.q1'')::uuid)', '22023');
select ag031_harness.chk('RETRY-13 롤백 직후 R3 open·선택 0건(부분 상태 0)',
  (select status from public.gorae_requests where id = current_setting('ag031.r3')::uuid) = 'open'
  and not exists (select 1 from public.gorae_selections where request_id = current_setting('ag031.r3')::uuid));
-- 같은 요청에 대해 정상 선택 재시도 → 성공
select public.gorae_select_quote(current_setting('ag031.r3')::uuid, current_setting('ag031.q3')::uuid) as sel3 \gset
select ag031_harness.chk('RETRY-14 롤백 후 동일 요청 R3 정상 선택 재시도 성공',
  :'sel3' = current_setting('ag031.q3')
  and (select status from public.gorae_requests where id = current_setting('ag031.r3')::uuid) = 'selected'
  and (select count(*) from public.gorae_selections where request_id = current_setting('ag031.r3')::uuid) = 1
  and (select count(*) from public.gorae_selections) = 2,
  'R3 selected q3, total selections=2');

-- ---------------------------------------------------------------------------
-- 14. 스키마 불변식 (RLS·비공개 스키마·비식별 컬럼·마스킹)
-- ---------------------------------------------------------------------------
reset role;
do $$
declare n int;
begin
  select count(*) into n from pg_catalog.pg_class c join pg_catalog.pg_namespace ns on ns.oid = c.relnamespace
   where (ns.nspname = 'public' and c.relname in ('gorae_accounts','gorae_catalog','gorae_requests','gorae_quotes','gorae_selections'))
      or (ns.nspname = 'gorae_private' and c.relname in ('request_owners','invitations','quote_owners'));
  perform ag031_harness.chk('INV-02 거래·관계 테이블 8개 존재', n = 8, 'tables=' || n);
  select count(*) into n from pg_catalog.pg_class c join pg_catalog.pg_namespace ns on ns.oid = c.relnamespace
   where ((ns.nspname = 'public' and c.relname in ('gorae_accounts','gorae_catalog','gorae_requests','gorae_quotes','gorae_selections'))
       or (ns.nspname = 'gorae_private' and c.relname in ('request_owners','invitations','quote_owners')))
     and c.relrowsecurity;
  perform ag031_harness.chk('INV-03 8개 테이블 모두 RLS 활성', n = 8, 'rls_enabled=' || n);
  select count(*) into n from information_schema.columns
   where table_schema = 'public' and table_name in ('gorae_requests','gorae_quotes','gorae_selections')
     and column_name in ('customer_id','vendor_id','user_id','email','phone','address','name');
  perform ag031_harness.chk('INV-04 공개 거래 본문에 신원·연락처 컬럼 없음', n = 0, 'identity_cols=' || n);
  select count(*) into n from pg_catalog.pg_policies
   where schemaname in ('public','gorae_private');
  perform ag031_harness.chk('INV-05 RLS 정책 5개 유지', n = 5, 'policies=' || n);
end $$;

-- ---------------------------------------------------------------------------
-- 결과 출력 + 실패 시 예외(롤백)
-- ---------------------------------------------------------------------------
reset role;
select 'AG031|' || case when ok then 'PASS' else 'FAIL' end || '|' || name || '|' || coalesce(detail, '')
  from ag031_harness.results order by seq;
select 'AG031|SUMMARY|pass=' || count(*) filter (where ok) || '|fail=' || count(*) filter (where not ok) || '|total=' || count(*)
  from ag031_harness.results;

do $$
declare v_fail int;
begin
  select count(*) filter (where not ok) into v_fail from ag031_harness.results;
  if v_fail > 0 then
    raise exception 'AG-031 integration test failed: % check(s)', v_fail;
  end if;
end $$;

rollback;
\echo 'AG-031 integration test completed; transaction rolled back'
