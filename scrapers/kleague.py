"""K리그 수집기.

- K리그1·K리그2: K리그 홈페이지 기록 > 관중 현황 (kleague.com/record/audience.do)의 '경기별' 목록
  (일반 요청으로 받음, 빠르고 안정적). 공식 누적치도 같은 화면의 리그 합계(관중·경기 수)를 사용.
- 플레이오프: 홈페이지에 없어서 K리그 데이터 포털(data.kleague.com → portal.kleague.com)
  데이터센터 > 공식기록 > 관중정보 > '경기별' 표(리그 3=플레이오프)를 헤드리스 브라우저로 조회.
- 포털이 실패하면 K리그1·2는 그대로 갱신하고, 플레이오프는 직전 값을 유지한다.
  PO 기간(11~12월)이거나 이미 PO 경기가 있으면 '실패'로 알림(메일)이 가고, 그 밖의 시기엔 참고 메모만 남긴다.
- 시즌 개막 전(홈페이지에 끝난 경기가 하나도 없음)에는 플레이오프가 있을 수 없으므로 포털을 조회하지 않음.
- 리그컵은 집계 제외라 조회하지 않음.
"""
from __future__ import annotations

import re
from datetime import datetime

from scrapers.base import KST, CollectError, Http, Result, load_previous, to_int
from scrapers.browser import open_page, pause

HOME = "https://www.kleague.com"
HOME_LEAGUES = {"1": "k1", "2": "k2"}
PAGE_LIMIT = 300
ENTRY = "https://data.kleague.com/"
PORTAL = "https://portal.kleague.com"
MENU_ATTENDANCE = "0443"
PO_LEAGUES = {"3": "k_po"}
PO_MONTHS = {11, 12}                  # 이 기간의 포털 실패는 '실패'로 알림
EMPTY_TEXT = "조회된 데이터가 존재하지 않습니다"


def _guest_login_url(http: Http) -> str:
    html = http.get(ENTRY, raw_name="entry.html").text
    m = re.search(r'src="(https://portal\.kleague\.com/user/loginById\.do\?portalGuest=[^"]+)"', html)
    if not m:
        raise CollectError("data.kleague.com 에서 손님 접속 주소를 찾지 못함")
    return m.group(1)


def _read_table(page) -> list[list[str]]:
    return page.evaluate("""() => {
        const t = [...document.querySelectorAll('table')].find(t => t.innerText.includes('관중수') && t.innerText.includes('경기번호'));
        if (!t) return null;
        return [...t.querySelectorAll('tbody tr')].map(r => [...r.cells].map(c => c.innerText.trim()));
    }""")


def _wait_table(page, season: str):
    """표가 다 그려질 때까지 대기: 내용이 연속 2번 같고 모든 행이 요청한 시즌이어야 함."""
    rows, stable = None, 0
    for _ in range(30):
        pause(1.0)
        cur = _read_table(page)
        # 빈 표(그리는 중)는 완료로 보지 않음. 진짜 결과 없음은 '조회된 데이터가 존재하지 않습니다' 한 줄로 나옴
        settled = bool(cur) and all((len(r) == 1 and EMPTY_TEXT in r[0]) or (len(r) > 1 and r[1] == season)
                                    for r in cur)
        stable = stable + 1 if settled and rows is not None and cur == rows else 0
        rows = cur
        if stable >= 2:
            return rows
    raise CollectError(f"K리그 표가 안정되지 않음 ({season})")


def _wait_loading(page, timeout_ms: int = 20_000) -> None:
    """포털의 '불러오는 중' 화면(#loading_goal)이 사라질 때까지 대기.

    2026-11-30 새벽 이 화면이 사라지지 않고 조회 버튼을 가려 실패함 (빠르게 조작하면 재현됨).
    20초 기다려도 남아 있으면 화면만 치운다. 조회 결과는 _search 에서 조건·시즌·표 안정 여부를 검사하므로
    잘못된 표를 읽으면 저장되지 않고 실패 처리된다.
    """
    loading = page.locator("#loading_goal")
    try:
        loading.wait_for(state="hidden", timeout=timeout_ms)
    except Exception:  # noqa: BLE001
        page.evaluate("() => { const el = document.getElementById('loading_goal'); if (el) el.classList.add('hidden'), el.style.display = 'none'; }")


def _single_page(page) -> bool:
    """결과 아래 페이지 번호가 1개뿐인지 (여러 개면 아직 일부만 표시된 상태)."""
    nums = [t for t in page.eval_on_selector_all(".pagination a", "as => as.map(a => a.innerText.trim())") if t.isdigit()]
    return len(nums) <= 1


def _search(page, http: Http, league_id: str, season: str) -> list[list[str]]:
    want = {"#leagueId": league_id, "#meetYear": season, "#audienceType": "1", "#pageViewCount": "500"}
    dates = {"#searchDateF": f"{season}/01/01", "#searchDateT": f"{season}/12/31"}
    for attempt in range(3):
        for sel, val in want.items():           # 선택을 바꾸면 화면이 자동 조회되기도 해서 매번 확인
            if page.locator(sel).input_value() != val:
                _wait_loading(page)
                page.select_option(sel, val)
                page.wait_for_load_state("networkidle")
                pause()
        # 연도를 바꾸면 포털이 기간을 'YYYY/12/31~YYYY/12/31'로 잡는 경우가 있어 직접 1/1~12/31로 지정
        page.evaluate("""([f, t]) => {
            for (const [id, v] of [['searchDateF', f], ['searchDateT', t]]) {
                const el = document.getElementById(id); el.value = v;
                el.dispatchEvent(new Event('change', {bubbles: true}));
            }}""", [dates["#searchDateF"], dates["#searchDateT"]])
        pause(0.5)
        _wait_loading(page)
        page.get_by_role("button", name="조회").click()
        page.wait_for_load_state("networkidle")
        rows = _wait_table(page, season)
        # 조건 칸이 맞고, 결과가 한 페이지(페이지 번호 '1' 하나)여야 함.
        # 페이지 번호가 여러 개면 '500건 보기'가 적용되기 전 첫 페이지(20건)만 읽은 것 → 다시 조회
        if all(page.locator(s).input_value() == v for s, v in {**want, **dates}.items()) and _single_page(page):
            break
    else:
        raise CollectError(f"K리그 조회 조건(리그 {league_id}, {season}, 경기별, 500건·한 페이지)이 적용되지 않음")
    http.save_raw(f"attendance_{league_id}_{season}.html", page.content())
    if rows is None:
        raise CollectError("K리그 관중정보 표를 찾지 못함")
    if len(rows) >= 500:
        raise CollectError("K리그 결과가 500건 이상이라 다음 페이지가 있을 수 있음")
    if len(rows) == 1 and EMPTY_TEXT in " ".join(rows[0]):
        return []
    total = page.evaluate("() => (document.querySelector('[name=pageTotalDataCount]')||{}).value || ''")
    if total and total.isdigit() and int(total) > len(rows):
        raise CollectError(f"K리그 결과가 한 페이지에 다 나오지 않음 ({len(rows)}/{total}건)")
    return rows


def _homepage(http: Http, season: str) -> tuple[list[dict], dict]:
    """홈페이지 관중 현황: K리그1·2 경기별 목록 + 리그 합계(공식치)."""
    games, official = [], {}
    for lg, stage in HOME_LEAGUES.items():
        rows, page, total = [], 1, None
        while True:
            d = http.get(f"{HOME}/record/audienceDetailList.do", raw_name=f"home_{lg}_{season}_p{page}.json",
                         params={"leagueId": lg, "year": season, "teamId": "all", "type": "game",
                                 "page": page, "limit": PAGE_LIMIT}).json()["data"]
            got = d.get("audienceResultList") or []
            total = d.get("totalCount") if d.get("totalCount") is not None else (d.get("vo") or {}).get("totalCount")
            rows += got
            if not got or total is None or len(rows) >= total:
                break
            page += 1
        if total is not None and len(rows) != total:
            raise CollectError(f"K리그 홈페이지 {stage} 목록 개수가 맞지 않음 ({len(rows)}/{total}건)")
        for r in rows:
            if str(r.get("year")) != season:
                raise CollectError(f"K리그 홈페이지에서 다른 시즌 경기가 섞임: {r.get('year')} {r.get('meetName')}")
            games.append({
                "game_id": f"{r['meetName']}-{r['gameId']}", "date": r["gameDate"].replace("/", "-"), "stage": stage,
                "competition": r["meetName"], "home": r.get("homeTeamName"), "away": r.get("awayTeamName"),
                "venue": r.get("fieldNameFull"), "attendance": int(r["audienceQty"]),
            })
        tot = http.get(f"{HOME}/record/audienceList.do", raw_name=f"home_total_{lg}_{season}.json",
                       params={"leagueId": lg, "year": season}).json()["data"].get("audienceClubTotal") or {}
        if tot.get("allGameCnt"):
            official[stage] = {"attendance": int(tot["allTotalCnt"]), "games": int(tot["allGameCnt"]),
                               "note": "K리그 홈페이지 관중 현황 리그 누적"}
    return games, official


def _portal_po(season: str) -> list[dict]:
    """포털에서 플레이오프만 조회. 포털이 잠깐 멈추는 경우가 있어 실패하면 30초 뒤 한 번 더."""
    try:
        return _portal_once(season)
    except Exception as first:  # noqa: BLE001
        print(f"    K리그 포털 1차 시도 실패 → 30초 뒤 재시도: {str(first).splitlines()[0][:120]}")
        pause(30)
        return _portal_once(season)


def _portal_once(season: str) -> list[dict]:
    http = Http("KLEAGUE")
    games = []
    with open_page() as page:
        page.goto(_guest_login_url(http))
        page.wait_for_load_state("networkidle")
        pause()
        page.evaluate(f"moveMainFrame('{MENU_ATTENDANCE}')")
        page.wait_for_load_state("networkidle")
        page.wait_for_selector("#leagueId")
        years = [v for v in page.eval_on_selector_all("#meetYear option", "os => os.map(o => o.value)") if v.isdigit()]
        if season not in years:
            if season > max(years):
                return []                      # 시즌 시작 전
            raise CollectError(f"K리그 포털 연도 목록에 {season} 없음")
        pause()
        for league_id, stage in PO_LEAGUES.items():
            for r in _search(page, http, league_id, season):
                # 순위 시즌 대회 대회명 경기번호 일자 홈팀 상대 경기결과 경기장 관중수 원정팀 비고
                if len(r) < 11 or r[1] != season:
                    raise CollectError(f"K리그 표 형식이 예상과 다름: {r}")
                games.append({
                    "game_id": f"{r[3]}-{r[4]}", "date": r[5].replace("/", "-"), "stage": stage,
                    "competition": r[3], "home": r[6], "away": r[7], "venue": r[9],
                    "attendance": to_int(r[10]),
                })
    return games


def collect(season: str) -> Result:
    http = Http("KLEAGUE")
    games, official = _homepage(http, season)
    notes, partial_error = [], None
    try:
        po = _portal_po(season) if games else []       # 개막 전이면 PO도 없음 → 포털 조회 생략
    except Exception as e:  # noqa: BLE001 — K리그1·2는 살리고 PO만 직전 값 유지
        prev = load_previous("KLEAGUE", season) or {}
        po = [g for g in prev.get("games", []) if g["stage"] == "k_po"]
        msg = (f"플레이오프(데이터 포털) 수집 실패 → K리그1·2는 갱신, PO는 직전 값({len(po)}경기) 유지: "
               + str(e).splitlines()[0][:150])
        if po or datetime.now(KST).month in PO_MONTHS:
            partial_error = msg
        else:
            notes.append(msg)
    return Result(games=games + po, source_url=f"{HOME}/record/audience.do + {PORTAL} (플레이오프)",
                  official=official or None, notes=notes, partial_error=partial_error)
