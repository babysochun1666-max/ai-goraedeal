# AG-032 — 선택 이후 내부 채팅 후속 마이그레이션 (개발 초안)

## 범위와 의존성

- **선행 필수**: AG-024 핵심 백엔드(PR #9, `supabase/migrations/20270102000100_ag024_core_backend.sql`, head `9d8cde3f32acf79b584d73d71716eb7441aefa4b`).
  이 PR 은 그 파일·PR #12 파일을 수정·복사하지 않고 **읽기 전용으로 참조**만 한다. 순서: `AG-024` → `AG-032`.
  AG-024 없이 이 마이그레이션만 적용하면 사전 확인 블록이 `42P01` 로 즉시 실패한다.
- 신규 파일만 추가: 이 문서, `supabase/migrations/20270102000200_ag032_post_selection_chat.sql`, `supabase/tests/ag032_post_selection_chat.sql`.
- 기존 테이블(`gorae_accounts`/`gorae_catalog`/`gorae_requests`/`gorae_quotes`/`gorae_selections`)·기존 `gorae_private` 관계표·기존 RPC·기존 RLS 정책은 **변경하지 않는다**. `gorae_private` 에 판정·가드 함수만 추가한다.
- 실제 Supabase Auth/PostgREST/Realtime 프로젝트에 적용하거나 운영 사이트(`index.html`, 96품목)를 변경하지 않는다. 운영 적용은 별도 승인·검증 후.
- UI 연동(채팅 화면)은 이 PR 범위가 아니다. 지금까지 앱은 채팅을 쓰지 않는다.

## 데이터 구조 (신규 테이블 2개, 신원 컬럼 0개)

| 테이블 | 컬럼 | 비고 |
|---|---|---|
| `public.gorae_chat_rooms` | `request_id`(PK, `gorae_selections.request_id` 참조), `created_at`, `last_message_at` | **선택 완료된 요청 1건당 방 1개**. 선택 전·취소 요청은 행 자체를 만들 수 없다(FK). |
| `public.gorae_chat_messages` | `id`(PK), `seq`(출신 순번 identity, 정렬·커서용), `request_id`(방 FK), `sender_role`(`customer`/`vendor`), `client_msg_id`, `body`, `created_at` | 발신자 식별값(`user_id`)이나 연락처 컬럼을 두지 않는다. 누가 보낸지는 방 안에서의 역할만 저장한다. |

- `unique (request_id, sender_role, client_msg_id)` — 같은 발신자의 재시도만 자기 범위에서 멱등 처리한다(다른 발신자는 같은 `client_msg_id` 를 쓸 수 있다).
- `body` 체크: 1~1000자, 공백만 불가, 제어문자(`0x01~0x08, 0x0B, 0x0C, 0x0E~0x1F, 0x7F`) 불가. 줄바꿈(`0x0A`)·탭(`0x09`)은 허용.
- `client_msg_id` 체크: `^[A-Za-z0-9_-]{8,64}$`.
- 인덱스: `(request_id, seq)` — 방별 시간순 조회용.

## 접근권한 (RLS·권한·RPC)

- 두 테이블 모두 `revoke all` 후 `authenticated`, `service_role` 에 **SELECT 만** 부여한다. INSERT/UPDATE/DELETE 는 누구에게도 부여하지 않고 아래 SECURITY DEFINER RPC 로만 수행한다.
- RLS 정책 2개(둘 다 `authenticated` SELECT 전용): `gorae_private.chat_member_role(request_id) is not null`.
- `gorae_private.chat_member_role(p_request_id)` 판정(현재 `auth.uid()` 기준):
  - `customer`: AG-024 의 `owns_request` (승인된 고객 + 요청 소유자 + 인증 확인) **이면서** 그 요청에 `gorae_selections` 행이 있을 때만.
  - `vendor`: AG-024 의 `actor_is('vendor')` (승인된 업체 + 인증 확인) **이면서** 그 요청의 선택된 견적(`gorae_selections` ↔ `quote_owners`)의 임자가 `auth.uid()` 일 때만.
  - 그 외(미인증·미승인·정지 업체·미선정 초대 업체·타 고객·취소/선택 전 요청·anon): `null` → RLS 로 0건, RPC 는 `42501`.
- 업체 상태가 `suspended`/`pending` 으로 바뀌면 별도 조치 없이 즉시 차단되고, `approved` 로 돌아오면 다시 허용된다. 고객 본인의 조회는 상대 업체 상태와 무관하게 유지된다.

### RPC (모두 `SECURITY DEFINER`, `set search_path = ''`, `authenticated` 에게만 EXECUTE)

| RPC | 하는 일 | 오류 |
|---|---|---|
| `public.gorae_chat_open(p_request_id uuid) returns uuid` | 구성원 확인 후 방이 없으면 자동 생성(멱등), `request_id` 반환 | NULL→`22023`, 비구성원/없는 요청→`42501` |
| `public.gorae_chat_send(p_request_id uuid, p_client_msg_id text, p_body text) returns uuid` | 본문 검증(트림 후 1..1000자·제어문자·연락처 가드) → 방 자동 생성·행 잠금 → 멱등 확인 → 메시지 저장 → `last_message_at` 갱신 | NULL 요청→`22023`, 비구성원→`42501`, 잘못된 `client_msg_id`/빈·초장문 본문·가드 차단·같은 `client_msg_id` 다른 본문→`22023` |
| `public.gorae_chat_list(p_request_id uuid, p_after_id uuid default null, p_limit integer default 50) returns table(id, sender_role, client_msg_id, body, created_at)` | 구성원 확인 후 `seq` 순으로 최대 `p_limit`(1..100)건, `p_after_id` 이후만 | NULL 요청→`22023`, 비구성원→`42501`, limit 범위 밖/이 방에 없는 커서→`22023` |

- 멱등: 같은 발신자가 같은 `client_msg_id` + 같은 (트림된) 본문으로 재시도하면 **새 행 없이 기존 메시지 id 를 반환**한다. 같은 `client_msg_id` 로 다른 본문을 보내면 `22023` 거부. 같은 방 전송은 방 행 잠금(`for update`)으로 직렬화하고, 동시 재시도로 유니크 충돌이 나면 같은 내용일 때만 기존 id 로 수렴한다.
- 정렬·커서는 `seq`(발신 순번) 기준이라 같은 트랜잭션·동시 발신에서도 순서가 흔들리지 않는다.

## 개인정보 비노출·연락처 차단 원칙

- 공개 채팅 테이블에 이름·전화·이메일·주소·`user_id` 등 신원 컬럼을 두지 않는다(불변식 테스트 `INV-04`). 상대방이 누구인지는 AG-024 관계표로만 서버가 판정한다.
- 메시지는 `authenticated` SELECT + RLS 로 **그 방의 두 구성원에게만** 보인다. `anon` 은 테이블·RPC 모두 권한이 없다.
- `gorae_private.chat_contact_blocked(text)` 최소 가드(전송 시 `22023` 거부, 저장하지 않음):
  - 이메일 형태, `http(s)://`·`www.`·도메인 형태(`.com/.net/.org/.kr/.io/.ly/.me/.app/.shop`)
  - 휴대폰(`01[016789]` + 3~4자리 + 4자리, `-`/`.`/공백/붙여쓰기), 지역번호 전화(`0[2-9]…`, `070` 포함), 붙여쓴 10자리 이상 숫자, `000-000-0000` 형태 계좌번호
  - `카카오톡/카톡/오픈채팅/텔레그램/왓츠앱/위챗/직거래/계좌이체/현금거래`
  - 숫자는 메시지 전체를 이어 붙이지 않고 전화·계좌 형태 토막별로만 판정해 `견적 25000원, 12개월 보증, 2027년 1월 5일 오전 10시`, `총 15000000원` 같은 정상 본문의 오탐을 피한다(테스트 `GUARD-12`).
  - 한계: `공일공`, 특이 구분자 등 난독화는 막지 못한다. 최종 차단은 애플리케이션 신고·운영 정책과 함께 보완한다. 이 가드는 "직거래 유도를 최소한 줄이는" 장치이며 법적·보안적 완전 차단을 주장하지 않는다.

## 로컬 검증 (실행 완료)

환경: 임시 `pgserver 0.1.4` 내장 **PostgreSQL 16.2** + 최소 Supabase 모의(`auth.users`, `auth.uid()`, `anon/authenticated/service_role`). 운영 Supabase·네트워크 무접속.

1. `20270102000100_ag024_core_backend.sql`(PR #9, sha256 `2623c8cc…`) 적용 → `20270102000200_ag032_post_selection_chat.sql` 적용 → `supabase/tests/ag032_post_selection_chat.sql` 실행: **PASS 124 / FAIL 0 / TOTAL 124 (rc 0)**.
2. 부정 검증(모두 기대대로 실패): AG-024 없이 AG-032 마이그레이션 단독 적용 → `42P01`(사전 확인), 마이그레이션 없이 테스트 → AG-032 preflight 실패, AG-024 만 적용하고 테스트 → AG-032 preflight 실패.
3. 같은 DB 에서 PR #9 의 `supabase/tests/ag024_core_backend.sql` 재실행: **rc 0(회귀 없음)**.

테스트 스위트 구성(합성 계정 고정 UUID·`example.invalid`, 전 트랜잭션 롤백):

- E2E(고객A↔선정 업체1): 방 자동 생성·`open` 멱등, 첫 메시지·답장 송수신, `sender_role`·순서, `last_message_at`, 커서(`p_after_id`) 페이지네이션, `p_limit` 경계(1/100/0/101), 발신자별 `client_msg_id` 범위 분리, 선택 완료 요청 C 전환 후 허용.
- ISO(격리): anon 전면 차단, 미인증, 타 고객B, 미선정 업체2, 다른 요청 선정 업체3, 미승인 업체4(pending), 정지 업체1(전환 즉시 차단·고객 조회 유지·승인 복원 후 재허용), 취소 요청D, 선택 전 요청C, 없는/NULL 요청 ID, 메시지 테이블 RLS 노출 경계(요청B 0건), 커서 교차 사용 거부, 직접 INSERT/UPDATE/DELETE 거부(`42501`), 내부 가드 함수·비공개 관계표 직접 실행/조회 거부.
- FAIL/RETRY: 선택 전 전송 차단, 빈/공백/NULL/1001자/제어문자 본문, 1000자·줄바꿈 허용 경계, 잘못된 `client_msg_id`(65자·공백·한글·NULL), 중복 `client_msg_id` 멱등(같은 내용 → 같은 id·행 증가 0)과 다른 내용 거부(`22023`), 연락처·이메일·URL·도메인·카톡·계좌 차단 10건 + 정상 금액·날짜 본문 허용 2건.
- INV: 테이블 10(기존 8+신규 2)·RLS 10/10·신원 컬럼 0·정책 7(기존 5+채팅 2)·채팅 SELECT 정책만·RPC 3종·비공개 함수 2종 `SECURITY DEFINER` + `search_path=''`.

## 실제 서버 미검증 항목 (로컬 모의 결과와 구분)

아래는 이 PR 에서 **실행하지 않았고 통과로 주장하지 않는다**.

- 실제 Supabase Auth 로그인·JWT 발급·만료·세션 분리(브라우저별 실제 토큰), `auth.uid()` 의 실환경 동작.
- PostgREST(데이터 API) 스키마 노출·RPC 호출 권한, `gorae_private` 스키마 API 비노출 설정.
- **Realtime**: 이 마이그레이션은 `supabase_realtime` publication 을 변경하지 않는다. 실시간 수신을 쓰려면 개발 프로젝트에서 `alter publication supabase_realtime add table public.gorae_chat_messages;` 및 RLS/토큰 설정을 별도 검증해야 한다(현재 미검증).
- 클라우드 개발/운영 Supabase 프로젝트 적용, 동시 다중 세션 부하, RLS 정책 성능.
- 앱 UI(채팅 화면) 연동·신고/차단/운영 감사·보존·삭제 절차·첨부파일(미구현).

## 기존 테스트와의 관계

- PR #12 의 `ag031_trade_integration.sql` 불변식(`INV-02 테이블 8`, `INV-03 RLS 8`, `INV-05 정책 5`)은 **AG-024 단독 DB 기준** 값이다. AG-032 를 얹은 DB 에서는 각각 10/10/7 이 되므로 그 테스트를 그대로 다시 돌리면 불변식 3건이 어긋난다(PR #12 는 이 PR 에서 수정하지 않는다). AG-032 테스트의 `INV-02/03/05` 가 새 기준값을 검증한다. PR #9 자체 테스트(`ag024_core_backend.sql`)는 AG-032 적용 후에도 rc 0 이다.

## 운영 적용 전 남은 일

1. 실제 개발 Supabase 프로젝트에서 AG-024 → AG-032 순서 적용 및 Auth JWT·PostgREST·Realtime 실측.
2. 채팅 UI 연결, 신고·차단·운영 감사·보존/삭제 정책, 연락처 공개 요건 별도 검토.
3. 운영 반영·요금·약관은 별도 승인.
