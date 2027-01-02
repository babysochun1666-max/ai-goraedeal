# AG-031 합성 계정 DB 거래 통합 검증 계획 및 실행 코드

## 목적과 범위

- PR #9(AG-024, `9d8cde3f32acf79b584d73d31716eb7441aefa4b`)의 스키마·RPC·RLS **시그니처를 읽기 전용으로 참조**해,
  실제 DB 거래 흐름(요청 → 업체 제출 → 비교 → 선택 → 선택 이후 경계)과 계정별 격리, 실패/재시도 정합성을 검증하는
  **신규 통합 테스트 계획 + 실행 가능한 테스트 코드**를 추가한다.
- PR #9의 3개 파일(`docs/backend/AG-024-core-backend.md`, `supabase/migrations/20270102000100_ag024_core_backend.sql`,
  `supabase/tests/ag024_core_backend.sql`)은 수정·복사하지 않는다. 기존 `ag024_core_backend.sql`이 다루는 기본 권한
  스모크와 중복하지 않고, 다계정·다업체 E2E와 실패/재시도·롤백 정합성에 집중한다.
- 모든 계정은 고정 UUID·`example.invalid` 합성 값이다. 운영 Supabase·실제 Auth JWT·PostgREST·네트워크·비용·인증정보·개인정보는
  사용하지 않는다. 테스트 SQL은 단일 트랜잭션에서 실행되고 마지막에 롤백된다.
- 이 PR은 테스트 계획/테스트 코드만 추가하며 마이그레이션·`index.html`·운영 사이트·기존 PR은 변경하지 않는다.

## 추가 파일

| 파일 | 역할 |
|---|---|
| `docs/backend/AG-031-trade-integration-test-plan.md` | 이 문서 (시나리오 매트릭스·합성 계정·실행 방법·미검증 경계) |
| `supabase/tests/ag031_trade_integration.sql` | 합성 계정 거래 통합 테스트 SQL (115개 체크, `AG031\|PASS/FAIL\|...` 출력, 실패 시 예외 롤백) |
| `scripts/tests/run_ag031_db_integration.py` | 로컬 전용 러너: 임시 `pgserver` 클러스터 + 최소 Supabase 모의 또는 로컬 개발 DB URL. 원격/운영 URL 거부, JSON 결과 출력 |

## 대상 스키마 (PR #9 읽기 전용 참조)

- 공개 테이블: `gorae_accounts`, `gorae_catalog`, `gorae_requests`, `gorae_quotes`, `gorae_selections`
- 비공개 스키마 `gorae_private`: `request_owners`, `invitations`, `quote_owners`
- 공개 RPC 6종: `gorae_register_customer`, `gorae_register_vendor`, `gorae_create_request`,
  `gorae_submit_quote`, `gorae_select_quote`, `gorae_cancel_request`
- 운영자 비공개 함수 2종(service_role 전용): `gorae_private.approve_vendor`, `gorae_private.invite_vendor`
- RLS 정책 5종, 테이블 권한은 `revoke all` 후 select만 최소 부여.

## 합성 계정 (고정 UUID, `example.invalid`)

| 역할 | UUID | 상태/용도 |
|---|---|---|
| 고객 A | `00000000-0000-0000-0000-00000000a101` | 요청 R1·R3 소유, 비교·선택 수행 |
| 고객 B | `00000000-0000-0000-0000-00000000a102` | 타 고객 격리 검증(요청 R2 소유) |
| 미인증 계정 | `00000000-0000-0000-0000-00000000a103` | email_confirmed_at NULL, 등록 거부 검증 |
| 업체 1 | `00000000-0000-0000-0000-00000000b101` | 승인·초대, R1 견적 q1 제출 → 선택됨 |
| 업체 2 | `00000000-0000-0000-0000-00000000b102` | 승인·초대, R1 견적 q2(미선정)·R2 견적 q2b |
| 정지 업체 3 | `00000000-0000-0000-0000-00000000b103` | 승인·초대 후 운영자 정지 시뮬레이션 |
| 미승인 업체 4 | `00000000-0000-0000-0000-00000000b104` | 업체 등록만(pending), 승인·초대 없음 |
| 없는 ID | `...de01`, `...be01` | 존재하지 않는 견적/요청/업체 ID |

카탈로그: `ag031-active`(활성), `ag031-inactive`(비활성).

## 시나리오 매트릭스 (115 체크)

### 1) 전체 거래 흐름 E2E (고객 요청 → 업체2곳 제출 → 비교 → 선택 → 선택 이후 경계)

1. 고객 A 등록(멱등 재시도 포함) → R1 생성(`open`), 동일 입력 재시도 시 별개 요청 R1b 생성(멱등키 없음 확인).
2. 업체 1·2·3 등록(pending) → 운영자(service_role) 승인 → R1에 업체 1·2·3 초대(중복 초대 멱등) → 초대 후 업체 3 정지.
3. 업체 1이 q1 제출(150,000원·설치비 10,000·VAT 포함·보증 12개월), 업체 2가 q2 제출(140,000원·VAT 별도·보증 24개월).
   업체 1·2 각자 자기 견적 1건만 조회(경쟁 견적 비노출).
4. 고객 A가 R1 견적 2건 비교 조회(타 요청 R2 견적은 0건), 선택 전 선택 레코드 0건.
5. 고객 A가 q1 선택 → R1 `selected`·`closed_at` 설정·선택 레코드 q1 1건. 업체 1(선택)·고객 A만 선택 레코드 조회.
6. 선택 이후: 업체 2(미선정) 선택 레코드 0건·q1 0건, 업체 2 추가 견적 제출 거부(22023), 고객 A 재선택/재취소 거부(22023).
7. **채팅**: PR #9 문서에 "채팅·첨부 미구현"으로 명시되어 있고 실제로 채팅 테이블/RPC가 없다(CHAT-07/08).
   따라서 **채팅 송수신 E2E는 실행 불가(미구현)** 로 기록하고, 채팅 채널 접근 경계의 대리 검증으로
   "선택 이후 고객 A·선택 업체 1만 선택 레코드 조회, 미선정 업체 2·타 고객·정지/미승인·anon은 0건 또는 42501"을 확인한다.

### 2) 계정별 데이터 격리

- **anon**: 활성 카탈로그만 조회(비활성 0), 거래 테이블 select 권한 없음, 공개 RPC 6종 execute 권한 없음,
  직접 조회/삽입 42501, `gorae_private` 조회 42501.
- **미인증 계정**: 고객/업체 등록 42501, 거래 테이블 0건.
- **타 고객 B**: A의 계정·요청 R1·q1·선택 0건. R1 취소/선택 시도 42501. B 자신의 R2는 1건.
- **미선정 업체 2**: 타 업체 견적 q1·선택 0건. R1 견적 추가 제출 22023.
  (관찰 OBS-01: 초대된 업체는 선택 후에도 R1 요청 본문 1건 조회 가능 — PR #9 RLS가 초대 여부만 판정)
- **정지 업체 3**: 초대가 있어도 요청·견적·선택 0건, 견적 제출/고객 전환 42501.
- **미승인 업체 4**: 요청·견적·선택 0건, 견적 제출 42501, 초대 시도 22023.
- **직접 DML·권한 상승**: authenticated의 계정 update, 요청/견적/선택 insert, 비공개 관계표 select,
  운영자 함수 직접 실행 모두 42501. 고객이 업체 등록 RPC 호출 시 42501.
- **불변식**: 거래·관계 테이블 8개, RLS 활성 8/8, 정책 5개, 공개 거래 본문에 신원·연락처 컬럼 0, 공개 `gorae_*` 함수 6종 유지.

### 3) 실패/재시도 검증

- **중복 요청/제출/초대**: 고객 등록 재시도 = 같은 UUID(멱등), 업체 등록 재시도 = 같은 UUID(멱등), 중복 초대 = 예외 없이 1건(멱등),
  동일 업체 중복 제출 = 23505, 이미 승인된 업체 재승인 = 22023, 동일 입력 요청 재시도 = 별개 요청 2건 생성(멱등키 없음 — 한계 기록).
- **잘못된 상태 전이**: 선택 전 채팅(채팅 객체 미구현 확인), 취소된 R1b 견적 제출 22023, 취소된 요청 재취소/초대 22023,
  선택 완료 R1 재선택·다른 견적 선택·취소·추가 견적 제출 22023, 선택 완료 후 동일 q1 선택 재시도 22023.
- **입력 검증·없는 ID/NULL**: 비활성/없는/NULL 품목 22023, 잘못된/NULL 지역 23514/23502, 잘못된 과금주기 23514,
  수량 0/10000 23514·NULL 23502, 예산 최소>최대·음수 23514, 다른 요청 견적 선택 22023, 없는/NULL 견적·요청 ID 22023/42501,
  견적 금액 0·음수 설치비·보증 1201개월 23514, NULL VAT 23502. 실패 후 부분 삽입 0(요청 2·견적 0 등 유지).
- **롤백 후 재시도 정합성**: R3에서 타 요청 견적 q1 선택이 22023으로 실패(세이브포인트 롤백) → 직후 R3 `open`·선택 0건 확인 →
  같은 R3에 q3 선택 재시도 성공 → `selected`·선택 1건. 실패한 중복 제출 후에도 `quotes`·`quote_owners` 수 정합(고아 0).

## 실행 방법 (로컬 전용)

```sh
# 1) 임시 로컬 PostgreSQL(pgserver 패키지) + 최소 Supabase 모의 — 권장
python3 scripts/tests/run_ag031_db_integration.py --use-pgserver \
  --migration supabase/migrations/20270102000100_ag024_core_backend.sql \
  --test supabase/tests/ag031_trade_integration.sql \
  --json-out /tmp/ag031-db.json

# 2) 이미 준비된 로컬 개발 DB가 있을 때 (원격/운영 URL은 스크립트가 거부)
python3 scripts/tests/run_ag031_db_integration.py \
  --database-url postgresql://postgres@127.0.0.1:54322/postgres \
  --migration supabase/migrations/20270102000100_ag024_core_backend.sql \
  --test supabase/tests/ag031_trade_integration.sql

# 3) psql 직접
psql "$LOCAL_DEV_DATABASE_URL" -X -v ON_ERROR_STOP=1 -f supabase/tests/ag031_trade_integration.sql
```

- 이 브랜치는 `dev` 기반이므로 **PR #9의 마이그레이션이 먼저 적용된 DB**여야 한다. 적용되지 않은 DB에서는
  `AG-031 preflight: AG-024 migration (PR #9) is not applied`로 즉시 실패한다(사전 조건 검사).
- 러너는 pytest 등 외부 의존성 없이 표준 라이브러리만 사용하며, `pgserver`는 `--use-pgserver`일 때만 선택적으로 import한다.

## 작성 시점 로컬 실행 결과 (2027-01-02, 예약 자동 실행)

- 환경: workspace 내 임시 로컬 클러스터 `pgserver 0.1.4` 내장 **PostgreSQL 16.2**(x86_64-pc-linux-gnu) + 최소 Supabase 모의
  (`anon`/`authenticated`/`service_role`, `auth.users`, `auth.uid()`). 운영 Supabase·네트워크 무접속.
- PR #9 마이그레이션 sha256 `2623c8cc…`(342줄) 적용 후 실행: **PASS 115 / FAIL 0 / TOTAL 115 (rc 0)**.
- 부정 검증: 마이그레이션 미적용 DB → preflight 실패(rc≠0), 원격 `*.supabase.co` URL → 스크립트가 거부(rc 2).

## 실행 미검증 항목 (명확히 구분)

- 실제 Supabase Auth의 JWT 발급·검증(GoTrue), PostgREST의 역할 전환·헤더 처리, 브라우저 PC/모바일 분리 세션 E2E: **미실행**
  (로컬 모의는 `request.jwt.claim.sub`/`claims` 설정으로 `auth.uid()`만 대체).
- 동시 요청 경합(서로 다른 세션 2개가 동시 선택/제출), 운영자 심사·정지·감사로그, 보존·삭제 절차: **미실행**.
- 채팅 송수신 E2E: PR #9에 채팅 스키마/RPC가 없어 **실행 불가(미구현)**. 후속 마이그레이션에서 채팅 테이블·RPC와
  "선택된 요청의 고객·선택 업체만 접근" RLS가 추가되면 본 스위트의 CHAT 구간을 실제 송수신 검증으로 확장해야 한다.
- 클라우드 개발 Supabase 프로젝트 실측: 미실행(운영 접속·인증정보 사용 금지).

## 관찰된 한계 (PR #9 수정 없이 기록만)

1. **채팅 미구현**: 선택 이후 대화 기능은 PR #9 범위 밖. 선택 레코드 노출 경계로만 대리 검증.
2. **미선정 업체의 요청 본문 조회**: RLS가 초대 여부만 판정하므로 선택 완료 후에도 미선정 초대 업체 2가 요청 본문을 조회할 수 있다(OBS-01).
3. **요청 멱등키 없음**: `gorae_create_request` 동일 입력 재시도 시 별개 요청이 생성된다(RETRY-04).
4. **업체 정지 RPC 없음**: 정지 상태 전환 함수가 없어 테스트에서는 DB 관리자 SQL로 시뮬레이션했다.
5. **초대 단위 견적 1건**: 업체·요청당 1건만 허용(중복 제출 23505).
