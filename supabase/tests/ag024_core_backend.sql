-- AG-024 개발 전용 Supabase DB에서만 실행. 고정 UUID / example.invalid 합성 계정.
-- SQL 세션은 테스트 fixture 및 역할 변경이 가능한 로컬 DB 관리자여야 한다.
-- 실제 Auth 로그인/E2E 테스트를 대체하지 않는다. 오류 시 ON_ERROR_STOP으로 종료 후 롤백.
\set ON_ERROR_STOP on
begin;

insert into auth.users (id, aud, role, email, email_confirmed_at, created_at, updated_at)
values
 ('00000000-0000-0000-0000-0000000000a1','authenticated','authenticated','ag024-c1@example.invalid',now(),now(),now()),
 ('00000000-0000-0000-0000-0000000000a2','authenticated','authenticated','ag024-c2@example.invalid',now(),now(),now()),
 ('00000000-0000-0000-0000-0000000000b1','authenticated','authenticated','ag024-v1@example.invalid',now(),now(),now()),
 ('00000000-0000-0000-0000-0000000000b2','authenticated','authenticated','ag024-v2@example.invalid',now(),now(),now()),
 ('00000000-0000-0000-0000-0000000000b3','authenticated','authenticated','ag024-v3@example.invalid',now(),now(),now()),
 ('00000000-0000-0000-0000-0000000000c1','authenticated','authenticated','ag024-unverified@example.invalid',null,now(),now());

insert into public.gorae_catalog(item_code,label,active) values
 ('ag024-fixture','테스트 품목',true),('ag024-inactive','비활성 테스트 품목',false);

set local role anon;
do $$
begin
  if (select count(*) from public.gorae_catalog where item_code like 'ag024-%') <> 1 then
    raise exception 'anonymous active catalog visibility';
  end if;
  if has_table_privilege(current_user, 'public.gorae_requests', 'select') then
    raise exception 'anonymous request privilege';
  end if;
  if has_function_privilege(current_user, 'public.gorae_register_customer()', 'execute') then
    raise exception 'anonymous registration privilege';
  end if;
end $$;
reset role;

set local role authenticated;
select set_config('request.jwt.claim.sub','00000000-0000-0000-0000-0000000000c1',true);
select set_config('request.jwt.claims','{"sub":"00000000-0000-0000-0000-0000000000c1","role":"authenticated"}',true);
do $$
begin
  begin
    perform public.gorae_register_customer();
    raise exception 'unverified customer registration allowed';
  exception when insufficient_privilege then null;
  end;
end $$;

select set_config('request.jwt.claim.sub','00000000-0000-0000-0000-0000000000a1',true);
select set_config('request.jwt.claims','{"sub":"00000000-0000-0000-0000-0000000000a1","role":"authenticated"}',true);
select public.gorae_register_customer();
select set_config('ag024.request_a', public.gorae_create_request('ag024-fixture','seoul','monthly',1,10000,100000)::text,true);
do $$
begin
  if (select count(*) from public.gorae_accounts) <> 1 then raise exception 'account self isolation'; end if;
  if (select count(*) from public.gorae_requests) <> 1 then raise exception 'request owner read'; end if;
  if has_table_privilege(current_user, 'public.gorae_accounts', 'update') then raise exception 'account mutation privilege'; end if;
  if has_table_privilege(current_user, 'public.gorae_requests', 'update') then raise exception 'request mutation privilege'; end if;
  if has_table_privilege(current_user, 'public.gorae_quotes', 'insert') then raise exception 'direct quote mutation privilege'; end if;
  if has_table_privilege(current_user, 'gorae_private.request_owners', 'select') then raise exception 'private request-owner privilege'; end if;
  if has_table_privilege(current_user, 'gorae_private.quote_owners', 'select') then raise exception 'private quote-owner privilege'; end if;
  if has_table_privilege(current_user, 'gorae_private.invitations', 'select') then raise exception 'private invitation privilege'; end if;
  if has_function_privilege(current_user, 'gorae_private.approve_vendor(uuid)', 'execute') then raise exception 'operator privilege'; end if;
  if has_function_privilege(current_user, 'gorae_private.invite_vendor(uuid,uuid)', 'execute') then raise exception 'invitation operator privilege'; end if;
  begin
    perform public.gorae_register_vendor();
    raise exception 'existing role changed';
  exception when insufficient_privilege then null;
  end;
  begin
    perform public.gorae_create_request('ag024-inactive','seoul','monthly',1,null,null);
    raise exception 'inactive item request allowed';
  exception when invalid_parameter_value then null;
  end;
  begin
    perform public.gorae_create_request('ag024-fixture','seoul','monthly',1,200,100);
    raise exception 'invalid budget allowed';
  exception when check_violation then null;
  end;
end $$;

select set_config('request.jwt.claim.sub','00000000-0000-0000-0000-0000000000a2',true);
select set_config('request.jwt.claims','{"sub":"00000000-0000-0000-0000-0000000000a2","role":"authenticated"}',true);
select public.gorae_register_customer();
select set_config('ag024.request_b', public.gorae_create_request('ag024-fixture','busan','monthly',1,null,null)::text,true);
do $$
begin
  if exists(select 1 from public.gorae_requests where id=current_setting('ag024.request_a')::uuid) then
    raise exception 'cross customer request visibility';
  end if;
  begin
    perform public.gorae_cancel_request(current_setting('ag024.request_a')::uuid);
    raise exception 'cross customer state transition';
  exception when insufficient_privilege then null;
  end;
end $$;

select set_config('request.jwt.claim.sub','00000000-0000-0000-0000-0000000000b1',true);
select set_config('request.jwt.claims','{"sub":"00000000-0000-0000-0000-0000000000b1","role":"authenticated"}',true);
select public.gorae_register_vendor();
do $$
begin
  if (select status from public.gorae_accounts) is distinct from 'pending' then raise exception 'vendor pending state'; end if;
  if exists(select 1 from public.gorae_requests) then raise exception 'pending vendor request visibility'; end if;
  begin
    perform public.gorae_submit_quote(current_setting('ag024.request_a')::uuid,100,0,true,1);
    raise exception 'pending vendor quote allowed';
  exception when insufficient_privilege then null;
  end;
end $$;

select set_config('request.jwt.claim.sub','00000000-0000-0000-0000-0000000000b2',true);
select set_config('request.jwt.claims','{"sub":"00000000-0000-0000-0000-0000000000b2","role":"authenticated"}',true);
select public.gorae_register_vendor();

select set_config('request.jwt.claim.sub','00000000-0000-0000-0000-0000000000b3',true);
select set_config('request.jwt.claims','{"sub":"00000000-0000-0000-0000-0000000000b3","role":"authenticated"}',true);
select public.gorae_register_vendor();
reset role;

set local role service_role;
select gorae_private.approve_vendor('00000000-0000-0000-0000-0000000000b1');
select gorae_private.approve_vendor('00000000-0000-0000-0000-0000000000b2');
select gorae_private.approve_vendor('00000000-0000-0000-0000-0000000000b3');
select gorae_private.invite_vendor(current_setting('ag024.request_a')::uuid,'00000000-0000-0000-0000-0000000000b1');
select gorae_private.invite_vendor(current_setting('ag024.request_a')::uuid,'00000000-0000-0000-0000-0000000000b2');
select gorae_private.invite_vendor(current_setting('ag024.request_b')::uuid,'00000000-0000-0000-0000-0000000000b3');
reset role;

set local role authenticated;
select set_config('request.jwt.claim.sub','00000000-0000-0000-0000-0000000000b1',true);
select set_config('request.jwt.claims','{"sub":"00000000-0000-0000-0000-0000000000b1","role":"authenticated"}',true);
select set_config('ag024.quote_a',public.gorae_submit_quote(current_setting('ag024.request_a')::uuid,20000,0,true,12)::text,true);
do $$
begin
  if (select count(*) from public.gorae_requests) <> 1 then raise exception 'invited vendor request visibility'; end if;
  begin
    perform public.gorae_submit_quote(current_setting('ag024.request_b')::uuid,100,0,true,1);
    raise exception 'non invited quote allowed';
  exception when insufficient_privilege then null;
  end;
  begin
    perform public.gorae_submit_quote(current_setting('ag024.request_a')::uuid,100,0,true,1);
    raise exception 'duplicate quote allowed';
  exception when unique_violation then null;
  end;
end $$;

select set_config('request.jwt.claim.sub','00000000-0000-0000-0000-0000000000b2',true);
select set_config('request.jwt.claims','{"sub":"00000000-0000-0000-0000-0000000000b2","role":"authenticated"}',true);
select set_config('ag024.quote_b',public.gorae_submit_quote(current_setting('ag024.request_a')::uuid,21000,0,true,12)::text,true);
do $$
begin
  if (select count(*) from public.gorae_quotes) <> 1 then raise exception 'vendor quote isolation'; end if;
  if exists(select 1 from public.gorae_quotes where id=current_setting('ag024.quote_a')::uuid) then raise exception 'competitor quote visible'; end if;
end $$;

select set_config('request.jwt.claim.sub','00000000-0000-0000-0000-0000000000b3',true);
select set_config('request.jwt.claims','{"sub":"00000000-0000-0000-0000-0000000000b3","role":"authenticated"}',true);
select set_config('ag024.quote_c',public.gorae_submit_quote(current_setting('ag024.request_b')::uuid,22000,0,true,12)::text,true);

select set_config('request.jwt.claim.sub','00000000-0000-0000-0000-0000000000a1',true);
select set_config('request.jwt.claims','{"sub":"00000000-0000-0000-0000-0000000000a1","role":"authenticated"}',true);
do $$
begin
  if (select count(*) from public.gorae_quotes) <> 2 then raise exception 'request owner must see both quotes only'; end if;
  begin
    perform public.gorae_select_quote(current_setting('ag024.request_a')::uuid,current_setting('ag024.quote_c')::uuid);
    raise exception 'quote/request mismatch selected';
  exception when invalid_parameter_value then null;
  end;
end $$;
select public.gorae_select_quote(current_setting('ag024.request_a')::uuid,current_setting('ag024.quote_a')::uuid);
do $$
begin
  if (select status from public.gorae_requests where id=current_setting('ag024.request_a')::uuid) <> 'selected' then
    raise exception 'selection status mismatch';
  end if;
  begin
    perform public.gorae_select_quote(current_setting('ag024.request_a')::uuid,current_setting('ag024.quote_b')::uuid);
    raise exception 'duplicate selection allowed';
  exception when invalid_parameter_value then null;
  end;
end $$;

select set_config('request.jwt.claim.sub','00000000-0000-0000-0000-0000000000b1',true);
select set_config('request.jwt.claims','{"sub":"00000000-0000-0000-0000-0000000000b1","role":"authenticated"}',true);
do $$
begin
  if (select count(*) from public.gorae_selections) <> 1 then raise exception 'selected vendor visibility'; end if;
end $$;

select set_config('request.jwt.claim.sub','00000000-0000-0000-0000-0000000000b2',true);
select set_config('request.jwt.claims','{"sub":"00000000-0000-0000-0000-0000000000b2","role":"authenticated"}',true);
do $$
begin
  if exists(select 1 from public.gorae_selections) then raise exception 'unselected vendor selection visibility'; end if;
end $$;
reset role;

-- 신규 공개 거래 테이블에는 신원 또는 연락처 값 컬럼이 없다.
do $$
begin
  if exists(select 1 from information_schema.columns
    where table_schema='public' and table_name in ('gorae_requests','gorae_quotes','gorae_selections')
      and column_name in ('customer_id','vendor_id','user_id','email','phone','address','name')) then
    raise exception 'identity data column in blind payload';
  end if;
end $$;

rollback;
\echo 'AG-024 SQL fixture checks completed; transaction rolled back'
