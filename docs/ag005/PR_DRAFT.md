> 원본의 로컬 검증 당시 기록입니다. 공개 수정본은 별도의 검증 5건을 추가했으며 최신 결과와 승인 상태는 GitHub PR에서 확인합니다.

# PR 초안 (Draft PR — `base: dev`, `head: feat/ag-005-auto-collab`)

> **상태**: 로컬 브랜치 준비 완료 · **원격 Push / PR 생성은 대표 승인 대기 중**

## 제목
`ci(ag-005): 기술검증본부 자동 협업 가드·결과 게이트·워크플로 및 검증 절차 구축`

## 요약
Issue #1 지시(`AG-005`)에 따라 `dev`(`1e071a99c4fc41acb4b23a3f7f9eb8a726a9091b`) 기준으로 기술검증본부(Antigravity) 자동 협업 인프라를 구축했습니다. **`index.html` 등 운영/사이트 파일 및 `main` 브랜치는 일절 수정하지 않았습니다.**

## 변경 파일
- `.github/workflows/ag-pr-ci.yml` — `main` 변경 없이 `dev` 대상 PR/브랜치에서 즉시 동작하는 CI 워크플로 (`permissions: {}` 기본, `test` 잡 `contents: read` 단독)
- `.github/workflows/ag-tech-verify.yml` — `issue_comment`/`workflow_dispatch`/`schedule` 운영 설계 (`guard` → `verify` → 선택 `ai_compat_probe` → `publish_report` 분리, `publish_report`만 `issues: write` 단독 및 `actions/checkout` 금지, 기본 `dry_run: true`, 40자 SHA 고정)
- `scripts/ag005/task_guard.py` — 발신자·직접 수신자(`Antigravity`)·업무 ID(`AG-XXX`)·대상 커밋(git 실존 검증)·비-`main` 브랜치 검증
- `scripts/ag005/loop_dedup_guard.py` — 멱등 키 중복 방지 + 4중 무한 루프 차단(Bot/리포트 마커/hop/시간·일·업무 횟수 한도)
- `scripts/ag005/schedule_poller.py` — `schedule` 폴링 시 미처리 직접 배정 업무 1건 FIFO 선택
- `scripts/ag005/result_gate.py` — 결과 누락/빈 파일/JSON 오류/0건/건수 불일치/실행 오류/전체 SKIP/커밋 불일치 PASS 오판 차단
- `scripts/ag005/retry_runner.py` — 오류 분류, 제한 재시도(지수 백오프), 연속 실패 서킷 브레이커
- `scripts/ag005/secret_scan.py` — 공개 게시 전 API 키·토큰 패턴 차단
- `scripts/ag005/render_report.py` — `SCRIPT_ONLY`/`AI_LIVE` 구분 및 비밀 스캔 포함 Issue #1 리포트 생성기
- `scripts/ag005/check_ai_compat.py` — 무료 티어 Gemini API & `agy` CLI 호환성 검증 하네스(유료 전용 모델 `gemini-4-carbon`/`gemini-4-neon` 및 종료 모델 `gemini-4-argon` 차단)
- `scripts/ag005/qa_smoke.py` — 로컬 무료 Playwright/Chrome PC·모바일 스모크 QA(`result_gate` 표준 JSON 출력)
- `scripts/ag005/validate_workflows.py` — YAML 구문·최소 권한·SHA 고정·표현식 인젝션 보안 린터
- `tests/ag005/test_ag005.py` — stdlib 유닛·장애주입 테스트 20건
- `docs/ag005/ARCHITECTURE_AND_REPORT.md`, `AI_COMPAT_TEST_PLAN.md`, `PR_DRAFT.md`, `ISSUE1_REPORT_DRAFT.md`

## 실측 검증 결과 (`SCRIPT_ONLY` · 추가 비용 0원)
- 유닛/장애주입 테스트: **20/20 PASS**
- 워크플로 보안 린트: **`ag-pr-ci.yml`, `ag-tech-verify.yml` 모두 `issues: []`**
- 실제 Issue #1 댓글 8건 리플레이: **8/8 안전 차단** (Pickle/Claude/보고 댓글 오탐 0건)
- Playwright + Google Chrome 158 헤드리스 스모크 QA (`dev` @ `1e071a9`): **10/10 PASS** (PC 1280×800 5/5 · 모바일 390×844 5/5)
- `result_gate.py` 판정: **`PASS`** (`execution_mode: SCRIPT_ONLY`, SHA-256 `390c01b576acd55b1719e87e4bd2a97861d3e30f6c684731f1a64213dddec72e`)

## 미검증 항목 (완료로 보고하지 않음)
- 기존 보고서 YAML 원문 재검토(저장소·Issue #1·PR #2·업로드에 원문 부재)
- GitHub Actions 원격 실제 실행(미 Push, `ag-tech-verify.yml`의 `issue_comment`/`workflow_dispatch`/`schedule`은 `main` 등록 필요)
- Issue #1 실제 댓글 쓰기 테스트(승인 대기 중)
- `agy` CLI + 무료 `GEMINI_API_KEY` 실호환 호출(`UNVERIFIED`: 본 VM에 `agy` 및 API 키 미보유)
- GPT↔Pickle↔Antigravity 완전 자율 AI 왕복(`AI_LIVE`)

## 승인 필요 항목
1. `feat/ag-005-auto-collab` 원격 Push 및 `dev` 대상 Draft PR 생성 승인
2. Issue #1에 `ISSUE1_REPORT_DRAFT.md` 등록 승인
3. (추후 별도) `issue_comment`/`workflow_dispatch`/`schedule` 테스트용 샌드박스 저장소 생성 또는 `main` 등록 승인
