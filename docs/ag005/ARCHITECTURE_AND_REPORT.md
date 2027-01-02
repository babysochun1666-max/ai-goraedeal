# AG-005 기술검증본부 자동 협업 시스템 아키텍처 및 검증 보고서

## 1. 기존 보고서 YAML 재검토 결과

- 저장소 전체 브랜치(`main`, `dev`, `feat/ag-001-search-qa`), 전체 Git 이력(`*.yml`, `*.yaml`, `.github/*`), Issue #1(댓글 8건), PR #2, 로컬 업로드 경로를 모두 조회했으나 **기존 보고서 및 GitHub Actions YAML 파일은 존재하지 않았습니다.**
- 저장소에 현재 활성화된 워크플로는 GitHub Pages 자동 배포용 동적 워크플로(`pages-build-deployment`) 1건뿐입니다.
- 따라서 존재하지 않는 YAML의 오류를 임의로 꾸며내지 않고, IssueOps/QA 자동화에서 실제로 치명적인 결함(권한 과다, 기본 브랜치 미등록으로 인한 미실행, `issue_comment` PR 혼입, 테스트 0건/누락/오류 PASS 오판, 무한 댓글 루프, `main` 직접 변조, 셸 표현식 인젝션, 미고정 액션 태그)을 원천 차단하는 신규 워크플로 2종을 설계·구현·정적 검증했습니다.
- 기존 YAML 초안이 별도 문서에 있다면 첨부해 주시는 즉시 줄 단위 비교·수정을 수행할 수 있습니다.

공개 수정본은 `branch`와 `commit` 별칭도 읽습니다. 예약 처리 시 `dry_run: false`를 명시한 미편집 댓글만 선택합니다. 예약 기준은 한국 시간 06시와 18시입니다. 자동 회신의 중복 표시는 GitHub Actions 봇이 작성한 것만 인정합니다. 스크립트 검사에서 전체 커밋, PC 5종 및 모바일 5종을 대조하고 AI 실행으로 잘못 표시된 결과는 거부합니다.

## 2. 이벤트별 기본 브랜치 등록 요건 및 `main` 무변경 시험 설계

| 이벤트 | 기본 브랜치(`main`) 등록 필수 여부 | `GITHUB_REF` / `GITHUB_SHA` | Issue #1 / PR 혼입 특성 |
|---|---|---|---|
| `issue_comment` | **필수** (`main`에 파일이 있어야만 트리거) | `main` / `main` 최신 커밋 | 이슈·PR 댓글 모두 발생 → `github.event.issue.pull_request`로 구분 필수 |
| `workflow_dispatch` | **필수** (`main`에 등록 후에만 수동 버튼/API 활성화) | 실행 시 선택한 `--ref` | 입력값 검증 필수 |
| `schedule` | **필수** (`main` 최신 커밋에서만 실행, 최소 주기 5분) | `main` / `main` 최신 커밋 | 자체 페이로드 없음 → 폴러가 댓글을 읽어 1건씩 처리 |
| `pull_request` / `push` | **불필요** (`dev` 대상 PR·작업 브랜치에서 즉시 실행) | PR merge ref / 브랜치 head | `main` 변경 없이 GitHub-hosted 무료 러너에서 실전 검증 가능 |

### `main` 변경 없이 가능한 시험 방법 (3단계)
1. **로컬 실측 리플레이 (완료 · `SCRIPT_ONLY`)**: 실제 `issue_comment`, `workflow_dispatch`, `schedule` 페이로드 및 실제 Issue #1 댓글 8건을 `task_guard.py`, `schedule_poller.py`, `loop_dedup_guard.py`에 통과시켜 검증.
2. **`dev` 대상 `ag-pr-ci.yml` 원격 CI (승인 후 즉시 실행 가능)**: `feat/ag-005-auto-collab` → `dev` Draft PR 생성 시 `main`을 전혀 건드리지 않고 GitHub Actions 무료 러너(`ubuntu-latest`, 공개 저장소 무료)에서 유닛/장애주입/YAML 린트/Playwright 헤드리스 QA/`result_gate` 실전 실행.
3. **별도 공개 샌드박스 저장소(선택 사항 · 승인 필요)**: `ai-goraedeal`의 `main`을 건드리지 않고 테스트 전용 공개 저장소(예: `ai-goraedeal-ci-sandbox`)의 `main`에서 별도 테스트 워크플로를 사용해 `issue_comment` / `workflow_dispatch` / `schedule` 실제 GitHub 트리거를 End-to-End 검증.

## 3. 업무 수신 검증(발신자 · 수신자 · 업무 ID · 대상 커밋)

구현: [`scripts/ag005/task_guard.py`](../../scripts/ag005/task_guard.py)
- 허용 발신자 계정(`babysochun1666-max`), `author_association`(`OWNER`/`MEMBER`/`COLLABORATOR`), 봇 계정 차단(`user.type == "Bot"` 또는 `[bot]`), 선언 발신자 화이트리스트(`GPT`, `AI고래딜 부사장 GPT`, `CEO`, `대표이사` 등).
- **직접 수신자(`Antigravity`)만 허용**: `→ Pickle`, `→ Claude`, `→ Claude → Pickle`, 다중 수신자(`Antigravity, Pickle`)는 모두 차단.
- **업무 ID(`^AG-\d{3,5}$`)**, **대상 브랜치(`main`/`master` 금지)**, **대상 커밋(7~40자 hex + `git rev-parse --verify` 실존 확인 및 지정 브랜치 포함 확인)** 필수.
- `<!-- ag-task: {...} -->` JSON 블록 또는 `[AG-XXX / 발신자 → Antigravity]` + `대상 브랜치:` / `대상 커밋:` 형식 지원.
- **공유 계정 한계 명시**: 현재 Issue #1의 GPT/Pickle/CEO 댓글이 모두 단일 계정(`babysochun1666-max`)으로 작성되므로, 계정 수준만으로는 발신 AI가 암호학적으로 분리되지 않습니다. 이를 보완하기 위해 봇 리포트 마커 차단·직접 수신자 강제·hop 한도를 적용했으며, 장기적으로는 전용 GitHub App/봇 계정 분리를 권장합니다.

## 4. Fail-Closed 결과 게이트 (오판 PASS 차단)

구현: [`scripts/ag005/result_gate.py`](../../scripts/ag005/result_gate.py)
- 결과 파일 누락, 빈 파일, JSON 파싱 실패 → `ERROR` (exit 2)
- 필수 필드 누락, `execution_mode` 누락/비정상 → `FAIL` (exit 1)
- 테스트 0건(`total == 0` 또는 `< min_tests`), 전체 `SKIP` → `FAIL`
- 건수 불일치(`len(results) != total` 또는 합계 불일치) → `FAIL`
- `exit_code != 0`, `errors > 0`, `failed > 0`, `target_commit` 불일치 → `FAIL`
- 리포트가 `status: "PASS"`라고 주장해도 위 조건 중 하나라도 위반되면 `FAIL`로 강제 덮어씀.

## 5. 작업 분리 및 최소 권한 설계

| 잡(Job) | 권한(`permissions`) | `actions/checkout` | 비밀값(Secrets) | 역할 |
|---|---|---|---|---|
| 워크플로 전역 기본값 | `{}` (전면 차단) | — | 없음 | Deny-by-default |
| `guard` | `contents: read`, `issues: read` | 기본 브랜치 신뢰 스크립트만 | 없음 | 이벤트·중복·루프 검증 |
| `verify` | `contents: read` | `_ci`(신뢰) + `_target`(정확한 SHA, 읽기 전용) | 없음 | 테스트·게이트·리포트 렌더링·비밀 스캔 |
| `ai_compat_probe` | `contents: read` | 기본 브랜치 신뢰 스크립트만 | 없음(dry-run) | 무료 AI 호환 사전 점검 |
| `publish_report` | **`issues: write` 단독** | **금지(미수행)** | 없음(`GITHUB_TOKEN`) | 아티팩트 재검사·비밀 스캔·중복 재확인·Issue #1 게시 |

- 검증 잡에서 `issues: write`, `pull-requests: write`, `contents: write` 모두 배제.
- 게시 잡에서 코드 체크아웃 및 타깃 코드 실행을 금지해 프롬프트/코드 인젝션으로 토큰이 탈취되는 경로 차단.
- 모든 액션은 40자 커밋 SHA로 고정(공급망 변조 방지).

## 6. 중복 실행 방지 · 장애 감지 · 재시도 · 무한 루프 차단

- **중복 방지**: `sha256(task_id:target_commit:mode:repo)[:16]` 멱등 키를 `<!-- ag005-idempotency:... -->` 마커로 삽입하고, `guard` 단계와 `publish_report` 게시 직전 **2중 확인** + `concurrency: ag005-issue1-writer` 직렬화.
- **무한 루프 4중 차단**: (1) Bot 행위자 차단, (2) 봇 리포트/멱등 마커 차단, (3) `hop_count <= 2` 제한, (4) 업무당 최대 3회 · 시간당 5건 · 일당 15건 슬라이딩 윈도 한도(`force_rerun: true`여도 시간/일/횟수 한도는 절대 우회 불가).
- **재시도 & 안전 중단**: [`scripts/ag005/retry_runner.py`](../../scripts/ag005/retry_runner.py) — 429/5xx/일시 네트워크 오류만 제한 재시도(최대 2회, 지수 백오프 + `Retry-After` 상한 30초). 400/401/403/404/검증 실패/알 수 없는 예외는 재시도 금지. 연속 실패 3회 시 서킷 브레이커 `OPEN`으로 자동 중단.

## 7. GitHub 댓글 작성 권한 최소 방안 비교 (추가 비용 0원)

| 방안 | 최소 권한 | 비용 | 장점 | 주의점 |
|---|---|---|---|---|
| **1안 (권장): `GITHUB_TOKEN` + `publish_report` 분리 잡** | `permissions: { issues: write }` 단독 (`contents` 쓰기 없음) | 0원 | 토큰 발급/회전 불필요, `github-actions[bot]`으로 작성되어 자기 루프 자연 차단 및 하위 워크플로 미발생 | 저장소 Settings → Actions → Workflow permissions 정책에서 job-level `issues: write` 허용 여부 확인 필요 |
| 2안: 전용 GitHub App | `Issues: R/W`, `Metadata: R` (필요 시 `Pull requests: R/W`) | 0원 | 소유자 계정과 암호학적으로 분리된 독립 봇 아이덴티티, 1시간 단기 토큰 | 앱 생성·설치 및 Secrets 2개 관리 필요 |
| 3안: Fine-grained PAT (비권장 예비) | 단일 저장소 `Issues: R/W`만, 만료 30~90일 | 0원 | 구형/특수 제약 우회 가능 | `babysochun1666-max` 명의로 게시되어 발신자 분리 약화, 만료 갱신 필요 |

## 8. 스크립트 자동 검증 vs 실제 AI 자동 협업 구분

| 구분 | 항목 | 현재 상태 | 비용 |
|---|---|---|---|
| **SCRIPT_ONLY (검증 완료)** | 수신 가드, 중복/루프 차단, fail-closed 결과 게이트, 재시도/서킷 브레이커, 비밀 스캔, YAML 보안 린트, 로컬 Playwright Chrome PC·모바일 스모크 QA | 로컬 실행 완료 | 0원 |
| **AI_LIVE / 원격 (미검증)** | GitHub Actions 원격 실행(`pull_request`→`dev`, `main` 등록 이벤트 3종), Issue #1 실제 쓰기 게시, `agy` CLI + 무료 `GEMINI_API_KEY` 실호환 호출, GPT↔Pickle↔Antigravity 수동 개입 없는 완전 자율 왕복 | **UNVERIFIED (승인·키·런타임 대기)** | 0원(목표) |

## 9. PC·모바일 전원 꺼짐 대응 및 추가 비용 0원 근거

- **구조적 가능 여부**: GitHub Actions는 GitHub 클라우드 러너에서 24/7 동작하므로 대표의 휴대폰·PC 전원이 꺼져 있어도 실행 가능(단, `issue_comment`·`workflow_dispatch`·`schedule`은 `main` 등록 이후에만 동작 — **현재는 구조 설계만 완료, 원격 실실행은 미검증**).
- **비용 0원**: `babysochun1666-max/ai-goraedeal`은 `public` 저장소로 GitHub 공식 정책상 표준 GitHub-hosted 러너 무료. 외부 유료 API·구독 결제 없음. 무료 Gemini API 연동 시에도 **결제 계정 미연결 Google AI Studio 프로젝트** + 무료 티어 허용 모델(`gemini-helium`, `gemini-4-hydrogen`)만 허용하도록 코드로 강제.
