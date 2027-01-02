# 무료 Gemini API & Antigravity CLI(`agy`) 호환성 검증 절차

## 1. 공식 문서 기반 사전 확인 사항 (2027-01-01 조회)

- **Antigravity CLI 헤드리스 모드**: `agy -p "..." --output-format json --print-timeout 60s` 지원.
- **Gemini API 키 단독 인증 요건**:
  - `GEMINI_API_KEY` 환경 변수만 설정하면 무시되고 기본 Google 계정 로그인을 시도합니다.
  - 반드시 `~/.gemini/antigravity-cli/settings.json`에 `{"modelProvider": "gemini"}`를 설정해야 API 키 백엔드가 활성화됩니다.
- **무료 티어 모델 정책 (Google AI Studio 공식 가격표 기준)**:
  - **무료 티어 가능**: `gemini-helium`, `gemini-4-hydrogen` (CLI 슬러그: `gemini-helium-low/medium/high`, `gemini-4-hydrogen-low/medium/high`)
  - **무료 티어 불가 (코드에서 차단)**: `gemini-4-carbon`, `gemini-4-neon`
  - **지원 종료 (코드에서 차단)**: `gemini-4-argon` (2026-12-15 API 종료)
  - **주의**: 무료 티어는 입력·출력이 제품 개선에 활용될 수 있으며 Google Search/Maps Grounding은 무료 티어에서 불가합니다. 공개 비민감 데이터 외 개인정보·비밀값·운영 데이터 전송을 금지합니다.
- **현재 환경 상태**: 이 VM에는 `agy` 바이너리가 미설치되어 있고 `GEMINI_API_KEY` 시크릿도 없으므로 **실호환성은 현재 `UNVERIFIED`(미검증)** 입니다.

## 2. 비용 0원 구조 보장 사전 체크

1. Google AI Studio에서 **결제 계정(Cloud Billing)이 연결되지 않은** 별도 프로젝트를 생성합니다.
2. 해당 프로젝트에서 `GEMINI_API_KEY`를 발급하고 채팅창에 절대 붙여넣지 않습니다.
3. CI 사용 시 GitHub 저장소 `Settings → Secrets and variables → Actions → Repository secrets`에 `GEMINI_API_KEY`로만 등록합니다. (또는 `ag005-free-ai` Environment 시크릿으로 격리)

## 3. 단계별 검증 명령 (`scripts/ag005/check_ai_compat.py`)

### 1단계: 드라이런 (API 호출 없음 · 비용 0원 · 현재 실행 완료)
```bash
python3 scripts/ag005/check_ai_compat.py --mode dry-run
```
- 확인 항목: 무료 티어 모델 허용/차단 로직, `agy` 설치 여부, `GEMINI_API_KEY` 존재 여부(값 비노출), `settings.json`의 `modelProvider == "gemini"` 여부.

### 2단계: Gemini REST API 무료 티어 실호환 프로브 (키 보유 환경에서 실행)
```bash
python3 scripts/ag005/check_ai_compat.py \
  --mode api-probe \
  --api-model gemini-helium \
  --confirm-free-tier \
  --out artifacts/ai-compat-api.json
```
- `x-goog-api-key` 헤더 사용(URL 쿼리 노출 방지), `maxOutputTokens: 16`, timeout 15초, Grounding 비활성.
- 판정:
  - HTTP `200` + 비어 있지 않은 응답 → `PASS`
  - HTTP `429` → 무료 티어 RPM/RPD 한도 도달(백오프/대기)
  - HTTP `400`/`403` → 키 오류 또는 모델 티어 제한(`FAIL`)

### 3단계: `agy` CLI + 무료 `GEMINI_API_KEY` 실호환 프로브 (CLI 설치 환경에서 실행)
```bash
python3 scripts/ag005/check_ai_compat.py \
  --mode cli-probe \
  --cli-model gemini-helium-medium \
  --confirm-free-tier \
  --out artifacts/ai-compat-cli.json
```
- 임시 `HOME` 디렉터리에 격리된 `{"modelProvider": "gemini"}`를 생성하므로 기존 운영자 설정을 변경하지 않습니다.
- `agy -p "Reply with exactly: OK" --model gemini-helium-medium --output-format json --print-timeout 60s` 실행.
- 판정: `exit_code == 0` AND `status == "SUCCESS"` AND `response.strip() == "OK"`일 때만 `PASS`.

## 4. 차단 테스트 (유료 모델 오용 방지)

- `--api-model gemini-4-carbon` 또는 `--cli-model gemini-4-neon-high` 입력 시 네트워크 호출 없이 즉시 `BLOCKED` 반환 (유닛 테스트 검증 완료).
- `--confirm-free-tier` 미지정 시 네트워크 호출 없이 즉시 `BLOCKED` 반환.
