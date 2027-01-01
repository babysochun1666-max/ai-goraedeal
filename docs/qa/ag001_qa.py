# -*- coding: utf-8 -*-
"""
AI 고래딜 AG-001 회귀 검증 스크립트 (dev 브랜치 공개 코드 기준, 무료 로컬 실행)

사용 (저장소 루트에서):
  python3 docs/qa/ag001_qa.py --view mobile --phase after
  python3 docs/qa/ag001_qa.py --view pc --phase after
  # 수정 전 기준선과 비교하려면 dev 기준 index.html 이 있는 폴더를 --site 로 지정:
  python3 docs/qa/ag001_qa.py --view mobile --phase before --site <dev-체크아웃>

- 로컬 127.0.0.1 HTTP 서버 + Playwright chromium(무료·오프라인)만 사용. 유료 API·외부 네트워크 호출 없음.
- 결과 JSON: <out>/qa-<phase>-<view>.json (기본 out = docs/qa/out)
- 스크린샷: <out>/<phase>-<view>-*.png (phase=after 는 접두어 없음)
- 검증 항목: 13개 분야 탭 전환, 96개 품목 검색(시트 검색·홈 검색 입력→Enter), 빈/없는 검색어,
  검색 예시 키워드·제외 업종, 입력/발송 분리(초안→발송)·대표 시나리오, 콘솔/페이지 에러, 깨진 이미지,
  가로 넘침, 하단 바 가림, 구 브랜드('견적왕') 혼입 0건, 기존 디자인 마커·스타일 지문.
"""
import os, sys, json, re, time, hashlib, threading, functools, http.server, socketserver, pathlib, argparse

if os.path.isdir('/workspace/tmp/pwmin') and 'LD_LIBRARY_PATH' not in os.environ:
    os.environ['LD_LIBRARY_PATH'] = '/workspace/tmp/pwmin'   # 이 실행 환경의 chromium 시스템 라이브러리 경로(없으면 무시)
from playwright.sync_api import sync_playwright

HERE = pathlib.Path(__file__).resolve().parent          # .../docs/qa
REPO = HERE.parents[1] if HERE.name == 'qa' else pathlib.Path.cwd()

ap = argparse.ArgumentParser()
ap.add_argument('--view', choices=['mobile', 'pc'], required=True)
ap.add_argument('--phase', choices=['before', 'after'], required=True, help='before: 수정 전 기준선 / after: 수정 후(또는 현재 코드)')
ap.add_argument('--site', default=str(REPO), help='index.html 이 있는 디렉터리(기본: 저장소 루트)')
ap.add_argument('--out', default=str(HERE / 'out'), help='결과 JSON·스크린샷 저장 폴더')
ap.add_argument('--port', type=int, default=8795)
args = ap.parse_args()

SITE = pathlib.Path(args.site)
OUT = pathlib.Path(args.out)
OUT.mkdir(parents=True, exist_ok=True)
PHASE = args.phase
VIEW = args.view
PORT = args.port
URL = f'http://127.0.0.1:{PORT}/'
RES = []
META = {}

def chk(name, cond, detail=''):
    ok = bool(cond)
    if detail == '':
        d = ''
    elif isinstance(detail, str):
        d = detail[:1200]
    else:
        try: d = json.dumps(detail, ensure_ascii=False, default=str)[:1200]
        except Exception: d = str(detail)[:1200]
    RES.append({'name': name, 'pass': ok, 'detail': d})
    print(('PASS ' if ok else 'FAIL ') + name + ((' | ' + d[:260]) if d != '' else ''))
    sys.stdout.flush()
    return ok

def shot(pg, name):
    fn = (f'{PHASE}-' if PHASE == 'before' else '') + f'{VIEW}-{name}.png'
    p = OUT / fn
    pg.screenshot(path=str(p))
    return str(p)

class H(http.server.SimpleHTTPRequestHandler):
    def log_message(self, *a): pass

def serve():
    socketserver.TCPServer.allow_reuse_address = True
    srv = socketserver.TCPServer(('127.0.0.1', PORT), functools.partial(H, directory=str(SITE)))
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv

# ---------------- JS snippets ----------------
OVERFLOW_JS = r"""() => {
  const vw = window.innerWidth, de = document.documentElement;
  const bad = [];
  for (const el of document.querySelectorAll('body *')) {
    if (el.closest('[hidden]')) continue;
    const cs = getComputedStyle(el);
    if (cs.display === 'none' || cs.visibility === 'hidden') continue;
    const r = el.getBoundingClientRect();
    if (r.width < 1 || r.height < 1) continue;
    let p = el.parentElement, scrollable = false;
    while (p && p !== document.body) {
      const pcs = getComputedStyle(p);
      if (/(auto|scroll|hidden|clip)/.test(pcs.overflowX)) { scrollable = true; break; }
      p = p.parentElement;
    }
    if (scrollable) continue;
    if (r.right > vw + 0.5 || r.left < -0.5) bad.push({tag: el.tagName, cls: String(el.className || '').slice(0, 40), l: Math.round(r.left), r: Math.round(r.right)});
  }
  return { vw, docScroll: de.scrollWidth, bodyScroll: document.body.scrollWidth, bad: bad.slice(0, 8) };
}"""

IMG_JS = r"""() => {
  const imgs = [...document.querySelectorAll('img')];
  return { total: imgs.length, broken: imgs.filter(i => i.complete && i.naturalWidth === 0).map(i => i.getAttribute('src')) };
}"""

BOTTOM_JS = r"""() => {
  const bn = document.getElementById('bnav');
  const out = { bnavPos: '', bnavParent: '', bottomFixed: [] };
  if (bn) { const cs = getComputedStyle(bn); out.bnavPos = cs.position; out.bnavParent = bn.parentElement ? (bn.parentElement.className || bn.parentElement.tagName) : ''; }
  for (const e of document.querySelectorAll('body *')) {
    const cs = getComputedStyle(e);
    if (cs.display === 'none' || cs.visibility === 'hidden') continue;
    if (cs.position !== 'fixed' && cs.position !== 'sticky') continue;
    const r = e.getBoundingClientRect();
    if (r.width > 200 && r.height > 40 && r.bottom >= innerHeight - 2) out.bottomFixed.push((e.id || e.className || e.tagName).toString().slice(0, 30));
  }
  return out;
}"""

DESIGN_FP_JS = r"""() => {
  const pick = (sel) => { const el = document.querySelector(sel); if (!el) return null; const cs = getComputedStyle(el); const r = el.getBoundingClientRect();
    return { bg: cs.backgroundColor, color: cs.color, fs: cs.fontSize, fw: cs.fontWeight, w: Math.round(r.width), h: Math.round(r.height), br: cs.borderRadius, ff: String(cs.fontFamily).slice(0, 30) }; };
  return { title: document.title, body: pick('body'), h1: pick('.ch-title'), hero: pick('#heroCard'), header: pick('.hdr-in'), bnav: pick('#bnav'), cat: pick('.cat'),
           chip: pick('.ch-chip'), search: pick('.ai-search'), catImg: (document.querySelector('.cat-img') || {}).getAttribute ? document.querySelector('.cat-img').getAttribute('src') : null,
           heroImgs: [...document.querySelectorAll('.hero-img')].map(i => i.getAttribute('src')),
           headerLogo: (document.querySelector('.brand img') || {}).getAttribute ? document.querySelector('.brand img').getAttribute('src') : null };
}"""

def new_page(browser, w, h, mobile):
    ua = 'Mozilla/5.0 (Linux; Android 14; SM-S918B) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Mobile Safari/537.36' if mobile else None
    ctx = browser.new_context(viewport={'width': w, 'height': h}, device_scale_factor=1, is_mobile=mobile, has_touch=mobile, user_agent=ua)
    pg = ctx.new_page()
    log = {'console': [], 'pageerror': [], 'failed': [], 'badresp': []}
    pg.on('console', lambda m: log['console'].append(m.text[:300]) if m.type == 'error' else None)
    pg.on('pageerror', lambda e: log['pageerror'].append(str(e)[:300]))
    pg.on('requestfailed', lambda r: log['failed'].append({'url': r.url[:200], 'err': str(r.failure)[:120]}))
    pg.on('response', lambda r: log['badresp'].append({'url': r.url[:200], 'status': r.status}) if r.status >= 400 else None)
    return ctx, pg, log

def errs_of(log):
    return log['console'] + log['pageerror'] + [f['url'] for f in log['failed']] + ['%s %s' % (b['status'], b['url']) for b in log['badresp']]

# ---------------- static ----------------
def static_checks():
    raw = (SITE / 'index.html').read_bytes()
    s = raw.decode('utf-8')
    META['md5'] = hashlib.md5(raw).hexdigest(); META['bytes'] = len(raw); META['lines'] = s.count('\n') + 1
    print('index.html md5=%s bytes=%d lines=%d' % (META['md5'], META['bytes'], META['lines']))
    chk('정적 · 견적왕 0건 (index.html)', s.count('견적왕') == 0, s.count('견적왕'))
    other_hits = []
    for p in SITE.rglob('*'):
        if p.is_dir() or '.git' in p.parts or p.name == 'index.html': continue
        if p.suffix.lower() in ('.html', '.md', '.txt', '.css', '.js', '.json', '.yml', '.yaml'):
            t = p.read_text(encoding='utf-8', errors='ignore')
            if '견적왕' in t: other_hits.append(str(p.relative_to(SITE)))
    chk('정적 · 견적왕 0건 (그 외 텍스트 파일 전체)', len(other_hits) == 0, other_hits)
    # 로컬 자산 참조 존재 확인
    refs = set(re.findall(r'(?:src|href)="([^"#?:]+)"', s))
    local = sorted(r for r in refs if not r.startswith(('http', '//', 'mailto', 'tel', 'javascript', 'data:')) and "'" not in r and '+' not in r and ' ' not in r)
    missing = [r for r in local if r.startswith('./') is False and not (SITE / r).exists() and not r.startswith('/')]
    chk('정적 · index.html 로컬 자산 참조 전부 존재', len(missing) == 0, {'refs': len(local), 'missing': missing[:8]})
    # 디자인 마커(기존 디자인 유지 기준)
    marks = {
        'h1_copy': '이름은 가리고,<br>조건은 <span class="ch-em">한눈에.</span>' in s,
        'og': all(x in s for x in ['og:title', 'og:description', 'og:image', 'twitter:card']),
        'hero_imgs': all(('src="%s"' % x) in s for x in ['hero-living.webp', 'hero-cafe.webp', 'hero-office.webp', 'hero-auto.webp']),
        'header_logo': 'goraedeal-header-c.png' in s,
        'brand': 'AI 고래딜' in s,
        'no_old_brand': s.count('견적왕') == 0,
    }
    chk('정적 · 기존 디자인 마커 유지 (첫 화면 문구·OG·히어로 4장·헤더 로고·브랜드명)', all(marks.values()), marks)
    # 검색 예시 문자열 원문
    m = re.search(r'id="moreSearch"\s+placeholder="([^"]*)"', s)
    META['placeholder'] = m.group(1) if m else ''
    m2 = re.search(r'class="cs-empty">([^<]*)<br>([^<]*)<', s)
    META['empty_example_static'] = (m2.group(1) + ' ' + m2.group(2)) if m2 else ''
    chk('정적 · 검색창 placeholder 존재', bool(META['placeholder']), META['placeholder'])
    return s

# ---------------- home / layout ----------------
def scroll_all(pg):
    y = 0
    h = pg.evaluate("() => document.documentElement.scrollHeight")
    while y < h and y < 40000:
        pg.evaluate("(y) => window.scrollTo(0, y)", y)
        pg.wait_for_timeout(90)
        y += 700
        h = pg.evaluate("() => document.documentElement.scrollHeight")
    pg.wait_for_timeout(250)

def test_home(pg, log, w, h, mobile, tag):
    pg.goto(URL, wait_until='load', timeout=60000)
    pg.wait_for_timeout(1600)
    t = pg.evaluate("() => ({title: document.title, h1: (document.querySelector('h1')||{}).innerText||'', cs1: !document.getElementById('cs1').hidden, heroOn: !!document.querySelector('.hero-img.is-on')})")
    chk(tag + ' · 첫 화면 로드 (제목/문구/홈 표시)', t['title'].startswith('AI 고래딜') and '이름은 가리고' in t['h1'] and t['cs1'] and t['heroOn'], t)
    META['design_fp_' + VIEW] = pg.evaluate(DESIGN_FP_JS)
    ov0 = pg.evaluate(OVERFLOW_JS)
    chk(tag + ' · 첫 화면 가로 넘침 0', ov0['docScroll'] <= w + 0.5 and ov0['bodyScroll'] <= w + 0.5 and not ov0['bad'], ov0)
    pg.screenshot(path=str(OUT / ((f'{PHASE}-' if PHASE == 'before' else '') + f'{VIEW}-home.png')))
    # scroll to bottom: lazy images + footer/bottom bar
    scroll_all(pg)
    im = pg.evaluate(IMG_JS)
    chk(tag + ' · 깨진 이미지 0 (전체 스크롤 후 이미지 %d개)' % im['total'], len(im['broken']) == 0 and im['total'] > 0, im)
    ov1 = pg.evaluate(OVERFLOW_JS)
    chk(tag + ' · 문서 끝 가로 넘침 0', ov1['docScroll'] <= w + 0.5 and not ov1['bad'], ov1)
    bt = pg.evaluate(BOTTOM_JS)
    if mobile:
        occl = pg.evaluate("""() => { const bn=document.getElementById('bnav').getBoundingClientRect(); const f=document.querySelector('.site-foot'); const fr=f?f.getBoundingClientRect():null; return {bnavTop:Math.round(bn.top), footBottom: fr?Math.round(fr.bottom):null, vh:innerHeight}; }""")
        chk(tag + ' · 모바일 하단바 고정 표시 + 문서 끝에서 푸터를 덮지 않음', bt['bnavPos'] == 'fixed' and 'bnav' in bt['bottomFixed'] and occl['footBottom'] is not None and occl['footBottom'] <= occl['bnavTop'] + 1, {'bt': bt, 'occl': occl})
        # 스크롤 중간: 하단바 아래로 마지막 보이는 콘텐츠가 가려지지 않는지(패딩)
        pad = pg.evaluate("""() => { const bn=document.getElementById('bnav').getBoundingClientRect(); const b=document.body; const pb=getComputedStyle(b).paddingBottom; const f=document.querySelector('.site-foot'); const fr=f.getBoundingClientRect(); return {bnavH: Math.round(bn.height), footBottomAtEnd: Math.round(fr.bottom), bnavTop: Math.round(bn.top)}; }""")
        META['mobile_bottom'] = pad
    else:
        chk(tag + ' · PC 하단 고정바 없음(헤더로 이동) + 가림 요소 0', bt['bottomFixed'] == [] and bt['bnavPos'] == 'static', bt)
    pg.evaluate("() => window.scrollTo(0, 0)")
    pg.wait_for_timeout(200)
    chk(tag + ' · 홈 로드 중 콘솔/JS/요청 에러 0', len(errs_of(log)) == 0, errs_of(log)[:4])

# ---------------- category sheet (13 tabs) ----------------
def test_sheet(pg, tag, mobile):
    st0 = pg.evaluate("() => ({hidden: document.getElementById('catSheet').hidden})")
    if st0['hidden']:
        pg.click('.cat-all')
        pg.wait_for_timeout(350)
    chk(tag + ' · 전체 카테고리 시트 열림(.cat-all 클릭)', not pg.evaluate("() => document.getElementById('catSheet').hidden"))
    info = pg.evaluate("""() => { const tabs=[...document.querySelectorAll('#moreTabs .cs-tab')];
        return { n: tabs.length, keys: tabs.map(t=>t.dataset.mtab), labels: tabs.map(t=>t.innerText.trim()),
                 on: tabs.filter(t=>t.classList.contains('is-on')).map(t=>t.dataset.mtab),
                 hit: document.getElementById('moreHit').innerText, cards: document.querySelectorAll('#moreGrid .mcard').length,
                 groups: [...document.querySelectorAll('#moreGrid .mg')].map(s=>s.dataset.group) }; }""")
    data = pg.evaluate("() => window.aiGwUx.OTHER_GROUPS.map(g => ({key:g.key, name:g.name, labels:g.items.map(o=>o.label)}))")
    chk(tag + ' · 분야 탭 14개(전체+13개 분야)', info['n'] == 14 and info['keys'][0] == 'all' and set(info['keys'][1:]) == set(g['key'] for g in data) and len(set(info['keys'])) == 14, info['keys'])
    chk(tag + ' · 13개 분야 / 96개 품목 데이터', len(data) == 13 and sum(len(g['labels']) for g in data) == 96 and len(set(l for g in data for l in g['labels'])) == 96, [len(g['labels']) for g in data])
    chk(tag + ' · 초기(전체) 탭: 96개 카드 + 안내 문구', info['on'] == ['all'] and info['cards'] == 96 and len(info['groups']) == 13 and '13개 분야 · 96가지 견적' in info['hit'], {'on': info['on'], 'cards': info['cards'], 'hit': info['hit']})
    # 13개 탭 전환
    bad = []
    total = 0
    for g in data:
        r = pg.evaluate("""(key) => { const t=document.querySelector('#moreTabs [data-mtab="' + key + '"]'); if(!t) return {noTab:true}; t.click();
            const secs=[...document.querySelectorAll('#moreGrid .mg')];
            const onEl = document.querySelector('#moreTabs .cs-tab.is-on');
            return { on:[...document.querySelectorAll('#moreTabs .cs-tab.is-on')].map(x=>x.dataset.mtab), secs: secs.map(s=>s.dataset.group),
                     labels: secs.length ? [...secs[0].querySelectorAll('.mcard')].map(b=>b.dataset.other) : [],
                     hit: document.getElementById('moreHit').innerText, aria: onEl ? onEl.getAttribute('aria-selected') : null, ariaN: document.querySelectorAll('#moreTabs .cs-tab[aria-selected="true"]').length }; }""", g['key'])
        total += len(r.get('labels', []))
        okc = (r.get('on') == [g['key']] and r.get('secs') == [g['key']] and sorted(r.get('labels', [])) == sorted(g['labels'])
               and (g['name'] in r.get('hit', '')) and ('%d가지' % len(g['labels'])) in r.get('hit', '') and r.get('aria') == 'true' and r.get('ariaN') == 1)
        if not okc: bad.append({'key': g['key'], 'r': r})
    chk(tag + ' · 13개 분야 탭 전환 전수(13/13): 탭 활성·해당 분야만 표시·품목 일치·건수 문구', len(bad) == 0, {'bad': bad[:3], 'tab_sum': total})
    chk(tag + ' · 13개 탭 합계 = 96개', total == 96, total)
    # 검색 시 전체 탭으로 자동 전환 + 지우면 원래 탭 복귀
    r = pg.evaluate("""() => { const t=document.querySelector('#moreTabs [data-mtab="wired"]'); t.click();
        const inp=document.getElementById('moreSearch'); inp.value='도배'; inp.dispatchEvent(new Event('input',{bubbles:true}));
        const a={ on:[...document.querySelectorAll('#moreTabs .cs-tab.is-on')].map(x=>x.dataset.mtab), cards:[...document.querySelectorAll('#moreGrid .mcard')].map(b=>b.dataset.other) };
        const cl=document.getElementById('moreSearchClear'); cl.click();
        const b={ on:[...document.querySelectorAll('#moreTabs .cs-tab.is-on')].map(x=>x.dataset.mtab), cards:[...document.querySelectorAll('#moreGrid .mcard')].map(b=>b.dataset.other), val: document.getElementById('moreSearch').value };
        return {a, b}; }""")
    chk(tag + ' · 분야 탭 상태에서 검색하면 전체 검색으로 전환·결과 표시', r['a']['on'] == ['all'] and len(r['a']['cards']) >= 1 and '도배' in ''.join(r['a']['cards']), r['a'])
    chk(tag + ' · 지우기 버튼 → 입력 비움 + 선택 분야(인터넷·TV 5개)로 복귀', r['b']['on'] == ['wired'] and r['b']['val'] == '' and len(r['b']['cards']) == 5, r['b'])
    pg.screenshot(path=str(OUT / ((f'{PHASE}-' if PHASE == 'before' else '') + f'{VIEW}-sheet.png')))

def sheet_search(pg, q):
    return pg.evaluate("""(qs) => { const inp=document.getElementById('moreSearch'); inp.value=qs; inp.dispatchEvent(new Event('input',{bubbles:true}));
        return { cards:[...document.querySelectorAll('#moreGrid .mcard')].map(b=>b.dataset.other), hit:document.getElementById('moreHit').innerText,
                 empty:(document.querySelector('#moreGrid .cs-empty')||{}).innerText||'' }; }""", q)

def test_sheet_search_96(pg, tag):
    data = pg.evaluate("() => window.aiGwUx.OTHER_GROUPS.map(g => ({key:g.key, labels:g.items.map(o=>o.label)}))")
    labels = [l for g in data for l in g['labels']]
    miss = []
    for lab in labels:
        r = sheet_search(pg, lab)
        if lab not in r['cards']: miss.append({'label': lab, 'hit': r['hit'], 'cards': r['cards'][:5]})
    chk(tag + ' · 시트 검색: 96개 품목 이름 검색 적중 (%d/96)' % (96 - len(miss)), len(miss) == 0, miss[:5])

def test_examples(pg, tag):
    # 탭을 '전체'로 되돌리고 검색어 비움
    pg.evaluate("() => { const t=document.querySelector('#moreTabs [data-mtab=\"all\"]'); if(t) t.click(); const cl=document.getElementById('moreSearchClear'); if(cl) cl.click(); }")
    pg.wait_for_timeout(150)
    ph = pg.evaluate("() => document.getElementById('moreSearch').placeholder || ''")
    r_blank = sheet_search(pg, '')
    chk(tag + ' · 시트 검색: 빈 검색어(전체 탭) → 전체 96개 표시', len(r_blank['cards']) == 96 and '13개 분야 · 96가지 견적' in r_blank['hit'], {'n': len(r_blank['cards']), 'hit': r_blank['hit']})
    # 없는 검색어
    r_empty = sheet_search(pg, '없는품목xyz없음')
    empty_txt = r_empty['empty']
    empty_ok = (len(r_empty['cards']) == 0 and '검색 결과가 없어요' in empty_txt and '검색 결과 0개' in r_empty['hit'])
    chk(tag + ' · 시트 검색: 없는 검색어 → 빈 결과 안내 표시(카드 0)', empty_ok, {'hit': r_empty['hit'], 'empty': empty_txt})
    pg.screenshot(path=str(OUT / ((f'{PHASE}-' if PHASE == 'before' else '') + f'{VIEW}-sheet-empty.png')))
    # 예시 키워드 추출 및 실제 검색 결과 수
    def kw_list(s):
        seg = s.split('예)')[-1] if '예)' in s else s
        return [k.strip() for k in re.split(r'[·,/]', seg) if k.strip()]
    ph_kw = [k.strip() for k in re.sub(r'^.*?예\)\s*', '', ph).split(',') if k.strip()]
    em_kw = kw_list(empty_txt)
    counts = {}
    for k in ph_kw + em_kw:
        if k in counts: continue
        counts[k] = len(sheet_search(pg, k)['cards'])
    META['example_keywords'] = {'placeholder': ph, 'placeholder_kw': ph_kw, 'empty': empty_txt, 'empty_kw': em_kw, 'counts': counts}
    bad_kw = [k for k, v in counts.items() if v < 1]
    chk(tag + ' · 검색 예시 키워드(placeholder+빈 결과 안내) 전부 실제 검색 ≥1건', len(bad_kw) == 0, {'kw': ph_kw, 'empty_kw': em_kw, 'counts': counts, 'zero': bad_kw})
    # 제외 업종(세무·법률·노무·대출 등)이 예시 문구에 등장하는지
    excl = ['세무', '법률', '변호사', '노무', '대출', '도박', '성인']
    hit_excl = [x for x in excl if x in ph or x in empty_txt]
    excl_counts = {x: len(sheet_search(pg, x)['cards']) for x in excl}
    META['excluded_in_examples'] = {'found': hit_excl, 'counts': excl_counts}
    chk(tag + ' · 제외 업종이 검색 예시 문구에 없음 (세무·법률·노무·대출 등)', len([x for x in hit_excl if excl_counts.get(x, 0) == 0]) == 0,
        {'in_examples': hit_excl, 'counts': excl_counts})
    # 지우기 버튼 (전체 탭 기준)
    r_clear = pg.evaluate("() => { const inp=document.getElementById('moreSearch'); inp.value='도배'; inp.dispatchEvent(new Event('input',{bubbles:true})); const n1=document.querySelectorAll('#moreGrid .mcard').length; document.getElementById('moreSearchClear').click(); return {n1, n2: document.querySelectorAll('#moreGrid .mcard').length, val: inp.value}; }")
    chk(tag + ' · 지우기 버튼 동작(검색어 비움 → 전체 96개 복원)', r_clear['n1'] < 96 and r_clear['n2'] == 96 and r_clear['val'] == '', r_clear)

def test_home_search_frac(pg, tag):
    # 홈 추천 검색어 11개 + 토스트 예시 + 인기 세부항목 12개
    chips = pg.evaluate("() => [...document.querySelectorAll('.ch-mq-set:first-child .ch-chip')].map(b => { const p = window.aiGwUx.aiSearchPick(b.dataset.chKw); return [b.dataset.chKw, p ? (p.type + ':' + (p.key || p.label)) : null]; })")
    chk(tag + ' · 홈 추천 검색어 %d개 전부 품목/카테고리 매칭' % len(chips), len(chips) == 11 and all(c[1] for c in chips), chips)
    extra = pg.evaluate("() => ['거실 인터넷', '범퍼 판금', '도배'].map(k => [k, (window.aiGwUx.aiSearchPick(k) || {}).label || null])")
    chk(tag + ' · 없는 검색어 안내 예시(거실 인터넷·범퍼 판금·도배) 전부 매칭', all(e[1] for e in extra), extra)
    pops = pg.evaluate("() => [...document.querySelectorAll('#popChips .pop-chip')].map(b => [b.dataset.other, window.aiGwUx.otherCat(b.dataset.other).name === b.dataset.other])")
    chk(tag + ' · 인기 세부항목 %d개 전부 카탈로그 1:1 매칭' % len(pops), len(pops) == 12 and all(x[1] for x in pops), [p for p in pops if not p[1]])
    # 함수 수준 96개 품목 판별
    r = pg.evaluate("""() => { const u=window.aiGwUx; const out=[]; u.OTHER_GROUPS.forEach(g => g.items.forEach(o => { const p=u.aiSearchPick(o.label); out.push({label:o.label, pick: p ? (p.type+':'+(p.label||p.key)) : null, ok: !!(p && p.type==='item' && p.label===o.label)}); }));
        return {n: out.length, bad: out.filter(x=>!x.ok)}; }""")
    chk(tag + ' · 홈 검색 판별 함수(aiSearchPick) 96개 품목 전부 자기 자신으로 매칭 (%d/96)' % (96 - len(r['bad'])), r['n'] == 96 and len(r['bad']) == 0, r['bad'][:6])

def test_hero_e2e_96(pg, tag):
    labels = pg.evaluate("() => { const a=[]; window.aiGwUx.OTHER_GROUPS.forEach(g => g.items.forEach(o => a.push({label:o.label, g:g.key}))); return a; }")
    miss = []; t0 = time.time()
    for it in labels:
        lab = it['label']
        pg.fill('#aiQuery', lab)
        pg.keyboard.press('Enter')
        st = None
        for _ in range(25):
            st = pg.evaluate("() => { const s=window.aiGwUx.state; return {step:s.c.step, name:(s.c.other && s.c.other.name)||'', gk:(s.c.other && s.c.other.groupKey)||'', cs2: !document.getElementById('cs2').hidden, cs1: !document.getElementById('cs1').hidden, myReq:(s.myRequests||[]).length, exp:s.player.exp, toast: (document.getElementById('toast').className||'')}; }")
            if st['step'] == 2: break
            pg.wait_for_timeout(25)
        ok = (st['step'] == 2 and st['name'] == lab and st['gk'] == it['g'] and st['cs2'] and not st['cs1'] and st['myReq'] == 0 and st['exp'] == 0)
        if not ok: miss.append({'label': lab, 'g': it['g'], 'st': st})
        pg.evaluate("() => { const u=window.aiGwUx; u.clearTimers(); u.state.c = u.freshCustomer(); u.goStep(1); const q=document.getElementById('aiQuery'); if(q) q.value=''; }")
        pg.wait_for_timeout(15)
    el = time.time() - t0
    chk(tag + ' · 홈 검색창(입력→Enter) 96개 품목 전부 해당 품목 설계 화면 진입 (%d/96, %.1fs)' % (96 - len(miss), el), len(labels) == 96 and len(miss) == 0, miss[:6])
    chk(tag + ' · 홈 검색 96회 중 자동 발송·보상 0 (입력만으로 업체 발송 없음)', len(miss) == 0, {'miss': len(miss)})

def test_hero_empty_miss(pg, tag):
    pg.evaluate("() => { const q=document.getElementById('aiQuery'); if(q) q.value=''; const t=document.getElementById('toast'); t.className='toast'; t.textContent=''; }")
    pg.click('#aiQuery'); pg.keyboard.press('Enter'); pg.wait_for_timeout(250)
    r = pg.evaluate("() => ({active: document.activeElement && document.activeElement.id, toast: document.getElementById('toast').innerText, shown: document.getElementById('toast').classList.contains('show'), cs1: !document.getElementById('cs1').hidden, step: window.aiGwUx.state.c.step})")
    chk(tag + ' · 홈 검색 빈 입력 → 이동 없음·입력창 포커스·토스트 없음', r['active'] == 'aiQuery' and r['cs1'] and r['step'] == 1 and not r['toast'], r)
    pg.fill('#aiQuery', '없는품목xyz'); pg.keyboard.press('Enter'); pg.wait_for_timeout(350)
    r2 = pg.evaluate("() => ({toast: document.getElementById('toast').innerText, shown: document.getElementById('toast').classList.contains('show'), cs1: !document.getElementById('cs1').hidden, step: window.aiGwUx.state.c.step})")
    chk(tag + ' · 홈 검색 없는 검색어 → 안내 토스트 표시·홈 유지', ('없는품목xyz' in r2['toast']) and ('찾지 못했어요' in r2['toast']) and r2['shown'] and r2['cs1'] and r2['step'] == 1, r2)
    pg.screenshot(path=str(OUT / ((f'{PHASE}-' if PHASE == 'before' else '') + f'{VIEW}-search-miss.png')))
    pg.fill('#aiQuery', '')

# ---------------- scenario S1: 입력/발송 분리 ----------------
def test_scenario(pg, log, tag, mobile):
    pg.goto(URL, wait_until='load', timeout=60000); pg.wait_for_timeout(1200)
    pg.evaluate("() => { try{ localStorage.clear(); }catch(e){} }")
    pg.reload(wait_until='load'); pg.wait_for_timeout(1200)
    text = '부산 해운대구 원룸 다회선 24실 인터넷 500M TV 24대'
    pg.click('#btnVoice'); pg.wait_for_timeout(350)
    v0 = pg.evaluate("() => ({modalOpen: !document.getElementById('modalSheet').hidden, vi: !!document.getElementById('voiceInput'), myReq: window.aiGwUx.state.myRequests.length, calls: window.aiGwUx.getVendorCalls().filter(c=>/^live-/.test(String(c.id))).length})")
    chk(tag + ' · 대표 시나리오: 말로 찾기 시트 열림(발송 전 상태)', v0['modalOpen'] and v0['vi'] and v0['myReq'] == 0 and v0['calls'] == 0, v0)
    pg.fill('#voiceInput', text); pg.click('#voiceAnalyze')
    st = None
    for _ in range(30):
        pg.wait_for_timeout(120)
        st = pg.evaluate("""() => { const u=window.aiGwUx, s=u.state, c=s.c; return {step:c.step, cs2: !document.getElementById('cs2').hidden, other:(c.other&&c.other.name)||'', gk:(c.other&&c.other.groupKey)||'', facts:c.facts, details:c.details,
            myReq:s.myRequests.length, exp:s.player.exp, calls:u.getVendorCalls().filter(x=>/^live-/.test(String(x.id))).length, toAuction: !!document.getElementById('toAuction'), bodyW: document.documentElement.scrollWidth - document.documentElement.clientWidth}; }""")
        if st['step'] == 2 and st['toAuction']: break
    chk(tag + ' · 대표 시나리오: 문장 분석 → 인터넷·TV 다회선(wired) 설계 1/4 진입', st['step'] == 2 and st['cs2'] and st['other'] == '인터넷·TV 다회선' and st['gk'] == 'wired', [st['step'], st['other'], st['gk']])
    chk(tag + ' · 대표 시나리오: 조건 보존 — 호실 24·TV 24대·500M·원룸 / 부산 해운대구', st['facts'] == {'kind': 'telecom', 'rooms': 24, 'lines': None, 'tvs': 24, 'speed': '500M', 'space': '원룸'} and st['details']['region'] == '부산' and st['details']['district'] == '해운대구', {'facts': st['facts'], 'details': st['details']})
    chk(tag + ' · 입력 단계: 아직 발송 0 (요청 목록 0·업체 콜 0·보상 0)', st['myReq'] == 0 and st['calls'] == 0 and st['exp'] == 0, {'myReq': st['myReq'], 'calls': st['calls'], 'exp': st['exp']})
    chk(tag + ' · 설계 화면 가로 넘침 0', st['bodyW'] <= 0, st['bodyW'])
    pg.screenshot(path=str(OUT / ((f'{PHASE}-' if f'{PHASE}' == 'before' else '') + f'{VIEW}-scenario-design.png'))) if mobile else None
    # 2/4로 이동 (초안 생성, 발송 아님)
    pg.click('#toAuction'); pg.wait_for_timeout(700)
    d = pg.evaluate("""() => { const u=window.aiGwUx, s=u.state; const e=u.findReq(s.c.requestId); const dr=u.readReqDraft();
        return {step:s.c.step, cs3: !document.getElementById('cs3').hidden, tx:e&&e.tx, status:e&&e.status, rewarded:e&&e.rewarded, exp:s.player.exp, myReq:s.myRequests.length,
                calls:u.getVendorCalls().filter(x=>/^live-/.test(String(x.id))).length, btnDispatch: !!document.getElementById('btnDispatch'),
                draftSaved: !!(dr && dr.otherLabel === '인터넷·TV 다회선'), draftLabel: '작성 중 · 아직 업체에 보내지 않았어요' === (e&&e.status), cs3txt: (document.getElementById('cs3')||{}).innerText.slice(0,160)}; }""")
    chk(tag + ' · 입력/발송 분리: 2/4에서 초안(draft)·미발송 상태 표기', d['step'] == 3 and d['cs3'] and d['tx'] == 'draft' and d['draftLabel'] and d['btnDispatch'], d)
    chk(tag + ' · 입력/발송 분리: 초안 단계에서 업체 콜 0·보상 0·요청 1건(초안)', d['myReq'] == 1 and d['calls'] == 0 and d['exp'] == 0 and d['rewarded'] is False, d)
    chk(tag + ' · 입력/발송 분리: 임시저장(로컬)에 초안 저장됨', d['draftSaved'], d['draftSaved'])
    # 발송 버튼 클릭
    pg.click('#btnDispatch'); pg.wait_for_timeout(700)
    a = pg.evaluate("""() => { const u=window.aiGwUx, s=u.state; const e=u.findReq(s.c.requestId);
        return {tx:e&&e.tx, status:e&&e.status, rewarded:e&&e.rewarded, exp:s.player.exp, myReq:s.myRequests.length, hist:e&&e.history&&e.history.length,
                calls:u.getVendorCalls().filter(x=>/^live-/.test(String(x.id))).length, callCatKey:e&&e.call&&e.call.catKey, started:s.c.started, opt:e&&e.call&&e.call.optText, regionLabel:e&&e.call&&e.call.regionLabel}; }""")
    chk(tag + ' · 발송 버튼: AI 콜 전달(delivered)·요청 1건·업체 콜 1건', a['tx'] == 'delivered' and a['myReq'] == 1 and a['calls'] == 1 and a['started'] and a['callCatKey'] == 'home', a)
    chk(tag + ' · 발송 시 보상 1회(EXP +10)만 적립', a['exp'] == 10 and a['rewarded'] is True, {'exp': a['exp'], 'rewarded': a['rewarded']})
    chk(tag + ' · 발송 요청 조건 보존(호실 24실·TV 24대·인터넷 속도 500M·권역 표시)', all(x in (a['opt'] or '') for x in ['호실 24실', 'TV 24대', '인터넷 속도 500M']) and '부산 해운대구' in (a['regionLabel'] or ''), {'opt': a['opt'], 'region': a['regionLabel']})
    # 중복 발송 방지
    dup = pg.evaluate("""() => { const u=window.aiGwUx, st=u.state; const e0=u.findReq(st.c.requestId); const h0=e0.history.length, exp0=st.player.exp;
        u.dispatch(); st.c.started=false; u.dispatch(); u.buildRequest(); st.c.started=false; u.dispatch();
        const e1=u.findReq(st.c.requestId);
        return {tx:e1.tx, histStable: e1.history.length===h0, expStable: st.player.exp===exp0, myReq: st.myRequests.length, calls:u.getVendorCalls().filter(x=>/^live-/.test(String(x.id))).length}; }""")
    chk(tag + ' · 중복 발송 방지: 재시도에도 전달 1회·이력/보상/요청 수 변화 없음', dup['tx'] == 'delivered' and dup['histStable'] and dup['expStable'] and dup['myReq'] == 1 and dup['calls'] == 1, dup)
    # 업체 매칭: 같은 분야 ok, 다른 분야 차단
    m = pg.evaluate("""() => { const u=window.aiGwUx, st=u.state; const e=u.findReq(st.c.requestId); const call=e.call; const ck=call.catKey; const reg=call.matchRegion;
        const old={c:st.v.matchCats.slice(), r:st.v.matchRegions.slice(), a:(st.v.matchAreas||[]).slice(), m:st.v.matchMinBudget, ar:st.v.autoReceive};
        st.v.matchCats=[ck]; st.v.matchRegions=[reg]; st.v.matchAreas=[]; st.v.matchMinBudget=0; st.v.autoReceive=true; const own=u.matchCall(call);
        const otherKey=u.MATCH_CATS.map(c=>c.key).filter(k=>k!==ck)[0]; st.v.matchCats=[otherKey]; const other=u.matchCall(call);
        st.v.matchCats=old.c; st.v.matchRegions=old.r; st.v.matchAreas=old.a; st.v.matchMinBudget=old.m; st.v.autoReceive=old.ar;
        return {ck, reg, own, other, otherKey}; }""")
    chk(tag + ' · 발송 후 업체 매칭: 같은 분야 업체 OK·다른 분야 차단', m['own'].get('ok') is True and m['other'].get('ok') is False, m)
    # 업체 화면(역할 전환)에서 방금 요청 확인
    v = pg.evaluate("""() => { const u=window.aiGwUx, st=u.state; st.role='vendor'; u.renderVendor(); const calls=u.getVendorCalls(); const live=calls.filter(c=>/^live-/.test(String(c.id)));
        st.role='customer'; u.renderCustomer(); return {live: live.length, title: live[0] && live[0].title, catKey: live[0] && live[0].catKey}; }""")
    chk(tag + ' · 업체 화면 콜 목록에 발송 건 반영(1건·인터넷·TV 다회선)', v['live'] == 1 and '인터넷·TV 다회선' in (v['title'] or '') and v['catKey'] == 'home', v)
    chk(tag + ' · 대표 시나리오 중 콘솔/JS/요청 에러 0', len(errs_of(log)) == 0, errs_of(log)[:4])

def test_draft_reload(pg, log, tag):
    pg.goto(URL, wait_until='load', timeout=60000); pg.wait_for_timeout(1200)
    pg.evaluate("() => { try{ localStorage.clear(); }catch(e){} }")
    pg.reload(wait_until='load'); pg.wait_for_timeout(1000)
    pg.click('#btnVoice'); pg.wait_for_timeout(300)
    pg.fill('#voiceInput', '부산 해운대구 원룸 다회선 24실 인터넷 500M TV 24대'); pg.click('#voiceAnalyze')
    for _ in range(30):
        pg.wait_for_timeout(120)
        if pg.evaluate("() => !!document.getElementById('toAuction')"): break
    pg.click('#toAuction'); pg.wait_for_timeout(600)
    d0 = pg.evaluate("() => { const u=window.aiGwUx, s=u.state; const e=u.findReq(s.c.requestId); return {tx:e&&e.tx, calls:u.getVendorCalls().filter(x=>/^live-/.test(String(x.id))).length, exp:s.player.exp}; }")
    # 새로고침 → 초안 유지, 발송 안 됨
    pg.reload(wait_until='load'); pg.wait_for_timeout(1300)
    d1 = pg.evaluate("""() => { const u=window.aiGwUx, s=u.state; const w=document.getElementById('cDraftWrap'); const d=u.readReqDraft();
        return {draftWrap: w && !w.hidden, draftTxt: (w||{}).innerText||'', txList:(s.myRequests||[]).map(x=>x.tx), calls:u.getVendorCalls().filter(x=>/^live-/.test(String(x.id))).length, exp:s.player.exp, draft: !!d, step: s.c.step}; }""")
    chk(tag + ' · 새로고침 후에도 미발송 초안 유지(홈 "작성 중이던 견적" 배너·업체 콜 0)', d0['tx'] == 'draft' and d0['calls'] == 0 and d1['draftWrap'] and '작성 중이던 견적이 있어요' in d1['draftTxt'] and '인터넷·TV 다회선' in d1['draftTxt'] and d1['calls'] == 0 and d1['exp'] == 0 and all(t == 'draft' for t in d1['txList']), {'d0': d0, 'd1': d1})
    # 이어서 작성 → 설계 화면 복원(발송 아님)
    pg.evaluate("() => { const b=document.querySelector('[data-draft-go]'); if(b) b.click(); }"); pg.wait_for_timeout(900)
    d2 = pg.evaluate("() => { const u=window.aiGwUx, s=u.state; const e=u.findReq(s.c.requestId); return {step:s.c.step, other:(s.c.other&&s.c.other.name)||'', region:s.c.details&&s.c.details.region, district:s.c.details&&s.c.details.district, facts:s.c.facts, tx:e&&e.tx, calls:u.getVendorCalls().filter(x=>/^live-/.test(String(x.id))).length}; }")
    chk(tag + ' · "이어서 작성"으로 초안 복원(조건 유지·여전히 미발송)', d2['step'] == 2 and d2['other'] == '인터넷·TV 다회선' and d2['region'] == '부산' and d2['district'] == '해운대구' and (d2['facts'] or {}).get('rooms') == 24 and (d2['facts'] or {}).get('tvs') == 24 and d2['tx'] == 'draft' and d2['calls'] == 0, d2)
    chk(tag + ' · 초안 새로고침 흐름 콘솔/JS 에러 0', len(errs_of(log)) == 0, errs_of(log)[:4])

def main():
    srv = serve()
    static_checks()
    w, h, mobile = (390, 844, True) if VIEW == 'mobile' else (1280, 800, False)
    tag = f'{"모바일 390x844" if mobile else "PC 1280x800"}'
    with sync_playwright() as pw:
        br = pw.chromium.launch()
        # A) 홈 + 시트 + 검색
        ctx, pg, log = new_page(br, w, h, mobile)
        test_home(pg, log, w, h, mobile, tag)
        test_sheet(pg, tag, mobile)
        test_sheet_search_96(pg, tag)
        test_examples(pg, tag)
        test_home_search_frac(pg, tag)
        # 시트 닫기(실제 버튼)
        pg.click('#catClose'); pg.wait_for_timeout(250)
        chk(tag + ' · 카테고리 시트 닫기 버튼 동작', pg.evaluate("() => document.getElementById('catSheet').hidden") is True)
        test_hero_e2e_96(pg, tag)
        test_hero_empty_miss(pg, tag)
        chk(tag + ' · 홈/검색 구간 콘솔/JS/요청 에러 0', len(errs_of(log)) == 0, errs_of(log)[:4])
        ctx.close()
        # B) 대표 시나리오 (입력/발송 분리)
        ctx, pg, log = new_page(br, w, h, mobile)
        test_scenario(pg, log, tag, mobile)
        ctx.close()
        # C) 초안 새로고침 유지
        ctx, pg, log = new_page(br, w, h, mobile)
        test_draft_reload(pg, log, tag)
        ctx.close()
        br.close()
    srv.shutdown()
    passed = sum(1 for r in RES if r['pass']); failed = len(RES) - passed
    out = {'view': VIEW, 'phase': PHASE, 'site': str(SITE), 'url': URL, 'meta': META, 'passed': passed, 'failed': failed, 'total': len(RES),
           'failed_items': [r for r in RES if not r['pass']], 'results': RES}
    fp = OUT / f'qa-{PHASE}-{VIEW}.json'
    fp.write_text(json.dumps(out, ensure_ascii=False, indent=1), encoding='utf-8')
    print('\n==== AG-001 QA [%s · %s]: %d PASS / %d FAIL (total %d) ====' % (VIEW, PHASE, passed, failed, len(RES)))
    for f in out['failed_items']:
        print(' FAILED:', f['name'], '|', str(f['detail'])[:300])
    return 0 if failed == 0 else 1

if __name__ == '__main__':
    sys.exit(main())
