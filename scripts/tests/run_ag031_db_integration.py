#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""AG-031 합성 계정 DB 거래 통합 테스트 로컬 러너.

AG-024(PR #9) 마이그레이션이 적용된 '로컬/개발 전용' PostgreSQL에서
`supabase/tests/ag031_trade_integration.sql`을 실행하고 PASS/FAIL 수치를 집계한다.

- 운영 Supabase 프로젝트에는 연결하지 않는다. 원격 호스트 URL은 거부한다.
- 인증정보·비밀키를 읽거나 전송하지 않는다. 네트워크 요청을 하지 않는다.
- 기본 모드(--use-pgserver)는 pip 패키지 `pgserver`(로컬 임시 클러스터)와
  최소 Supabase 모의(auth.users/auth.uid, anon/authenticated/service_role)를
  임시 디렉터리에 만들어 실행한 뒤 정리한다.
- 이미 준비된 로컬 개발 DB가 있으면 --database-url 로 지정한다.

사용 예 (저장소 루트):
  python3 scripts/tests/run_ag031_db_integration.py --use-pgserver \
    --migration supabase/migrations/20270102000100_ag024_core_backend.sql \
    --test supabase/tests/ag031_trade_integration.sql --json-out /tmp/ag031-db.json

  python3 scripts/tests/run_ag031_db_integration.py \
    --database-url postgresql://postgres@127.0.0.1:54322/postgres \
    --migration supabase/migrations/20270102000100_ag024_core_backend.sql \
    --test supabase/tests/ag031_trade_integration.sql
"""
import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import urllib.parse

MOCK_SUPABASE_SQL = r"""
-- AG-031 isolated minimal Supabase mock (local throwaway cluster only, no real Supabase connection).
do $bootstrap$
begin
  if not exists (select 1 from pg_roles where rolname = 'anon') then
    create role anon nologin noinherit;
  end if;
  if not exists (select 1 from pg_roles where rolname = 'authenticated') then
    create role authenticated nologin noinherit;
  end if;
  if not exists (select 1 from pg_roles where rolname = 'service_role') then
    create role service_role nologin noinherit bypassrls;
  end if;
end
$bootstrap$;

grant usage on schema public to anon, authenticated, service_role;
alter default privileges in schema public grant all on tables to anon, authenticated, service_role;
alter default privileges in schema public grant all on functions to anon, authenticated, service_role;
alter default privileges in schema public grant all on sequences to anon, authenticated, service_role;

create schema if not exists auth;
create table if not exists auth.users (
  instance_id uuid,
  id uuid primary key,
  aud varchar(255),
  role varchar(255),
  email varchar(255),
  encrypted_password varchar(255),
  email_confirmed_at timestamptz,
  phone text,
  phone_confirmed_at timestamptz,
  created_at timestamptz default now(),
  updated_at timestamptz default now()
);
grant usage on schema auth to anon, authenticated, service_role;

create or replace function auth.uid() returns uuid language sql stable as $fn$
  select coalesce(
    nullif(current_setting('request.jwt.claim.sub', true), ''),
    nullif(current_setting('request.jwt.claims', true), '')::jsonb ->> 'sub'
  )::uuid
$fn$;
grant execute on function auth.uid() to anon, authenticated, service_role;
"""

FORBIDDEN_URL_PARTS = ('supabase.co', 'supabase.in', 'supabase.com', '18338859', 'goraedeal')
ALLOWED_HOSTS = ('localhost', '127.0.0.1', '::1', '')


def is_local_url(url: str) -> bool:
    low = url.lower()
    if any(part in low for part in FORBIDDEN_URL_PARTS):
        return False
    try:
        parsed = urllib.parse.urlparse(url)
    except ValueError:
        return False
    if parsed.scheme in ('postgres', 'postgresql'):
        # unix socket URI: postgresql:///db?host=/tmp/socketdir
        qs = urllib.parse.parse_qs(parsed.query)
        host = parsed.hostname or ''
        if host in ALLOWED_HOSTS:
            return True
        sock = (qs.get('host') or [''])[0]
        return sock.startswith('/')
    return False


def find_psql():
    exe = shutil.which('psql')
    if exe:
        return exe
    try:
        import pgserver  # type: ignore
        cand = os.path.join(os.path.dirname(pgserver.__file__), 'pginstall', 'bin', 'psql')
        if os.path.exists(cand):
            return cand
    except Exception:
        pass
    return None


def run_psql(psql, uri, sql_file=None, sql_text=None, timeout=180):
    args = [psql, uri, '-X', '-q', '-t', '-A', '-v', 'ON_ERROR_STOP=1']
    if sql_file:
        args += ['-f', sql_file]
    elif sql_text is not None:
        args += ['-c', sql_text]
    p = subprocess.run(args, capture_output=True, text=True, timeout=timeout)
    return p.returncode, p.stdout, p.stderr


def parse_results(stdout: str):
    checks = []
    summary = {}
    for line in stdout.splitlines():
        if not line.startswith('AG031|'):
            continue
        parts = line.split('|', 3)
        if len(parts) >= 3 and parts[1] in ('PASS', 'FAIL'):
            checks.append({
                'status': parts[1],
                'name': parts[2],
                'detail': parts[3] if len(parts) > 3 else '',
            })
        elif len(parts) >= 3 and parts[1] == 'SUMMARY':
            tail = line.split('|')
            for kv in tail[2:]:
                if '=' in kv:
                    k, v = kv.split('=', 1)
                    try:
                        summary[k] = int(v)
                    except ValueError:
                        summary[k] = v
    return checks, summary


def main():
    ap = argparse.ArgumentParser(description='AG-031 synthetic-account DB trade integration test runner (local/dev only)')
    ap.add_argument('--migration', help='AG-024 migration SQL file to apply before the test')
    ap.add_argument('--test', required=True, help='ag031_trade_integration.sql path')
    ap.add_argument('--database-url', help='Existing LOCAL dev database URL (remote/production URLs are refused)')
    ap.add_argument('--use-pgserver', action='store_true', help='Start an isolated throwaway local PostgreSQL via the pgserver package')
    ap.add_argument('--with-mock-bootstrap', action='store_true', help='Apply the minimal Supabase mock before the migration (default on for --use-pgserver)')
    ap.add_argument('--pgserver-path', help='Optional directory to add to sys.path to import pgserver')
    ap.add_argument('--json-out', help='Write JSON result summary to this path')
    ap.add_argument('--timeout', type=int, default=180)
    args = ap.parse_args()

    if bool(args.database_url) == bool(args.use_pgserver):
        ap.error('choose exactly one of --database-url or --use-pgserver')

    psql = find_psql()
    if not psql:
        print('ERROR: psql binary not found (install PostgreSQL client or pgserver package)', file=sys.stderr)
        return 2

    out = {'mode': None, 'migration_applied': False, 'setup_errors': []}
    db = None
    tmpdir = None
    try:
        if args.use_pgserver:
            out['mode'] = 'local-pgserver'
            if args.pgserver_path:
                sys.path.insert(0, args.pgserver_path)
            try:
                import pgserver  # type: ignore
            except Exception as exc:
                print('ERROR: pgserver package not importable: %s' % exc, file=sys.stderr)
                return 2
            tmpdir = tempfile.mkdtemp(prefix='ag031-pgserver-')
            db = pgserver.get_server(os.path.join(tmpdir, 'pgdata'))
            uri = db.get_uri()
            dbname = 'ag031_test'
            db.psql('drop database if exists %s;' % dbname)
            db.psql('create database %s;' % dbname)
            uri = uri.replace('/postgres?', '/%s?' % dbname)
            if '/%s?' % dbname not in uri:
                uri = db.get_uri().rstrip('/') + '/' + dbname
            ver = db.psql('select version();')
            out['server_version'] = next((l.strip() for l in ver.splitlines() if 'PostgreSQL' in l), ver.strip())
            code, so, se = run_psql(psql, uri, sql_text=MOCK_SUPABASE_SQL, timeout=args.timeout)
            if code != 0:
                out['setup_errors'].append({'step': 'mock_bootstrap', 'rc': code, 'stderr': se[-2000:]})
                print(se[-2000:], file=sys.stderr)
                return 1
        else:
            out['mode'] = 'database-url'
            if not is_local_url(args.database_url):
                print('ERROR: refusing non-local or production database URL', file=sys.stderr)
                return 2
            uri = args.database_url
            if args.with_mock_bootstrap:
                code, so, se = run_psql(psql, uri, sql_text=MOCK_SUPABASE_SQL, timeout=args.timeout)
                if code != 0:
                    out['setup_errors'].append({'step': 'mock_bootstrap', 'rc': code, 'stderr': se[-2000:]})
                    print(se[-2000:], file=sys.stderr)
                    return 1

        if args.migration:
            code, so, se = run_psql(psql, uri, sql_file=args.migration, timeout=args.timeout)
            out['migration_applied'] = (code == 0)
            if code != 0:
                out['setup_errors'].append({'step': 'migration', 'rc': code, 'stderr': se[-2000:]})
                print('ERROR applying migration:\n' + se[-2000:], file=sys.stderr)
                return 1

        code, so, se = run_psql(psql, uri, sql_file=args.test, timeout=args.timeout)
        checks, summary = parse_results(so)
        out['test_rc'] = code
        out['checks'] = checks
        out['summary'] = summary
        out['stdout_tail'] = so[-4000:]
        out['stderr_tail'] = se[-4000:]
        passed = sum(1 for c in checks if c['status'] == 'PASS')
        failed = sum(1 for c in checks if c['status'] == 'FAIL')
        out['pass'] = passed
        out['fail'] = failed
        out['total'] = len(checks)

        print('AG-031 DB integration test (%s): PASS=%d FAIL=%d TOTAL=%d rc=%d' % (out['mode'], passed, failed, len(checks), code))
        for c in checks:
            if c['status'] == 'FAIL':
                print('  FAIL: %s | %s' % (c['name'], c['detail']))
        if code != 0:
            print('psql stderr tail:\n' + se[-2000:], file=sys.stderr)

        ok = (code == 0 and failed == 0 and len(checks) > 0)
        out['ok'] = ok
        if args.json_out:
            with open(args.json_out, 'w', encoding='utf-8') as f:
                json.dump(out, f, ensure_ascii=False, indent=1)
        return 0 if ok else 1
    finally:
        if db is not None:
            try:
                db.cleanup()
            except Exception:
                pass
        if tmpdir and os.path.isdir(tmpdir):
            shutil.rmtree(tmpdir, ignore_errors=True)


if __name__ == '__main__':
    sys.exit(main())
