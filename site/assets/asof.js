/* 기준일 보기: 고른 날짜까지 열린 경기만으로 화면 데이터를 다시 계산한다.
 *
 * 시즌마다 이렇게 처리한다.
 *  - 경기별 자료가 있는 시즌(data/games.json): 기준일까지의 경기만 더함
 *  - 여자농구(경기별 관중 미공개): 매일 저장한 시즌 합계 기록 중 기준일 이전 마지막 값
 *  - 경기별 자료가 없는 시즌: 기준일 전에 이미 끝났으면 확정값 그대로, 시작 전이면 0, 그 사이면 '알 수 없음'
 * 연맹 공식 누적치는 지금 시점 값이라 과거 기준일에서는 비교하지 않는다.
 */
(() => {
  "use strict";

  /** 경기별 자료가 없는 시즌의 대략적인 시작·끝 범위 (이 밖이면 확실히 시작 전/끝난 뒤) */
  function seasonBounds(sid) {
    if (sid.includes("-")) {                    // 겨울 시즌 2025-2026: 9월 이후 시작, 이듬해 6월까지 끝
      const [a, b] = sid.split("-");
      return { start: `${a}-09-01`, end: `${b}-06-30` };
    }
    return { start: `${sid}-02-01`, end: `${sid}-12-31` };   // 연도 시즌: 2월 이후 시작, 연말까지 끝
  }
  const avg = (a, g) => (g ? a / g : null);
  const addDays = (d, n) => { const t = new Date(`${d}T00:00:00Z`); t.setUTCDate(t.getUTCDate() + n); return t.toISOString().slice(0, 10); };

  function emptyItems(lg) {
    const o = {};
    lg.items.forEach((it) => { o[it.key] = { attendance: 0, games: 0, average: null }; });
    return o;
  }

  /** 한 시즌을 기준일로 다시 계산 → {items, mode, last_game} (mode: same | cut | zero | unknown) */
  function seasonAt(lg, sid, s, pg, asOf) {
    if (pg) {
      const games = pg.games;
      const first = games.length ? games[0][0] : null;
      const last = games.length ? games[games.length - 1][0] : null;
      if (!first || asOf < first) return { items: emptyItems(lg), mode: "zero", last_game: null };
      if (!pg.live && asOf >= last) return { items: s.items, mode: "same", last_game: last };
      if (pg.snapshot) {                         // 여자농구: 경기 수는 일정, 관중은 연맹이 합계에 반영한 만큼
        const played = games.filter((g) => g[0] <= asOf).length;
        const h = pg.history.filter((x) => x[0] <= asOf).pop();
        const items = emptyItems(lg);
        const poBefore = games.some((g) => g[1] !== "regular" && g[0] <= asOf);
        if (!h || poBefore) {
          Object.values(items).forEach((v) => { v.attendance = null; v.games = null; });
          return { items, mode: "unknown", last_game: null, snap: { played_games: played, pending_games: null, reflected_through: null } };
        }
        items.regular = { attendance: h[2], games: h[1], average: avg(h[2], h[1]) };
        return { items, mode: "cut", last_game: h[0],
                 snap: { played_games: played, pending_games: played - h[1], reflected_through: h[0] } };
      }
      const items = emptyItems(lg);
      let lastSeen = null;
      for (const g of games) {
        if (g[0] > asOf || g[6]) continue;       // 기준일 이후 경기, 반영 대기 경기 제외
        const v = items[g[1]];
        v.games += 1; v.attendance += g[2] || 0; lastSeen = g[0];
      }
      Object.values(items).forEach((v) => { v.average = avg(v.attendance, v.games); });
      return { items, mode: "cut", last_game: lastSeen };
    }
    const b = seasonBounds(sid);
    if (asOf >= b.end) return { items: s.items, mode: "same", last_game: s.last_game };
    if (asOf < b.start) return { items: emptyItems(lg), mode: "zero", last_game: null };
    const items = emptyItems(lg);
    Object.values(items).forEach((v) => { v.attendance = null; v.games = null; });
    return { items, mode: "unknown", last_game: null };
  }

  function noteFor(code, asOf, r) {
    const d = asOf.replaceAll("-", ".");
    if (r.mode === "unknown") {
      return [code === "WKBL"
        ? `${d} 기준 관중을 알 수 없습니다. WKBL은 경기별 관중을 공개하지 않고, 이 날짜 이전의 시즌 합계 기록이 없습니다`
          + (r.snap ? ` (일정상 ${r.snap.played_games}경기 열림).` : ".")
        : `${d} 기준 값을 알 수 없습니다 (이 시즌은 경기별 관중 자료가 없음).`];
    }
    if (r.snap) {
      const t = r.snap.reflected_through.replaceAll("-", ".");
      if (!r.snap.pending_games) return [`${d} 기준 일정상 ${r.snap.played_games}경기, 모두 연맹 관중 합계에 반영됨 (${t} 경기까지).`];
      return [`${d} 기준 일정상 ${r.snap.played_games}경기가 열렸고, 그중 연맹이 관중을 반영한 ${r.snap.played_games - r.snap.pending_games}경기`
        + `(${t} 경기까지)만 합산했습니다. WKBL은 경기별 관중을 공개하지 않아 나머지 ${r.snap.pending_games}경기는 관중을 알 수 없습니다.`];
    }
    return [`${d}까지 열린 경기만 합산한 값입니다.`];
  }

  function atDay(points, day) {
    let best = null;
    for (const p of points) if (p.day <= day) best = p;
    return best;
  }

  /** RAW(summary.json) + G(games.json) → 기준일 asOf 의 화면 데이터 */
  function computeView(RAW, G, asOf) {
    if (!asOf || asOf >= RAW.as_of) return RAW;
    const V = JSON.parse(JSON.stringify(RAW));
    V.as_of = asOf; V.past = true;
    const labelOf = {};
    for (const [code, lg] of Object.entries(V.leagues)) {
      labelOf[code] = Object.fromEntries(lg.items.map((it) => [it.key, it.label]));
      for (const [sid, s] of Object.entries(lg.seasons)) {
        const r = seasonAt(lg, sid, RAW.leagues[code].seasons[sid], G[code]?.[sid], asOf);
        if (r.mode === "same") continue;
        const vals = lg.total_items.map((k) => r.items[k]);
        const unknown = vals.some((v) => v.attendance == null);
        const att = unknown ? null : vals.reduce((a, v) => a + v.attendance, 0);
        const games = unknown ? null : vals.reduce((a, v) => a + v.games, 0);
        const pg = G[code]?.[sid];
        const live = r.mode === "cut" && (pg?.live || (pg && asOf < pg.games[pg.games.length - 1][0]));
        Object.assign(s, {
          items: r.items,
          total: { attendance: att, games, average: unknown ? null : avg(att, games) },
          has_data: (games || 0) > 0,
          source: r.mode === "unknown" ? "unknown" : (r.mode === "zero" ? "collected" : (live ? "collected" : "final")),
          last_game: r.last_game,
          official: [], official_status: "past",
          notes: noteFor(code, asOf, r),
          ...(r.snap || {}),
        });
      }
    }
    // 종합 행
    const codes = Object.keys(V.leagues);
    V.rows.forEach((row, i) => {
      let a = 0, g = 0;
      const excluded = [];
      for (const c of codes) {
        const t = V.leagues[c].seasons[Object.keys(V.leagues[c].seasons)[i]].total;
        if (t.attendance == null) excluded.push(c);      // 기준일 값을 알 수 없는 종목은 합계에서 빠짐 → 화면에 표시
        a += t.attendance || 0; g += t.games || 0;
      }
      Object.assign(row, { attendance: a, games: g, average: avg(a, g), complete: !excluded.length, excluded });
    });
    // 시즌 진행 현황: 기준일까지만
    V.progress.forEach((row, i) => {
      for (const c of codes) {
        const p = row[c], s = V.leagues[c].seasons[Object.keys(V.leagues[c].seasons)[i]];
        p.cur = p.cur.filter((q) => q.date <= asOf);
        if (s.source === "unknown") { p.state = "none"; p.cur = []; p.compare = null; continue; }
        if (!s.has_data) { p.state = "pre"; p.cur = []; p.compare = null; p.notes = ["기준일에는 시즌 시작 전"]; continue; }
        p.state = s.source === "collected" ? "live" : "final";
        p.compare = null;
        const last = p.cur[p.cur.length - 1];
        if (last && p.prev.length) {
          const q = atDay(p.prev, last.day);
          if (q) {
            const ca = last.attendance / last.games, pa = q.attendance / q.games;
            p.compare = { day: last.day, date: last.date, prev_date: q.date,
              cur: { attendance: last.attendance, games: last.games, average: ca },
              prev: { attendance: q.attendance, games: q.games, average: pa },
              rate_attendance: (last.attendance - q.attendance) / q.attendance * 100,
              rate_average: (ca - pa) / pa * 100 };
          }
        }
      }
    });
    // 최근 경기: 기준일 이전 7일
    const from = addDays(asOf, -(RAW.recent_days - 1));
    V.recent = [];
    for (const [c, seasons] of Object.entries(G)) {
      for (const pg of Object.values(seasons)) {
        for (const g of pg.games) {
          if (g[0] < from || g[0] > asOf) continue;
          V.recent.push({ league: c, date: g[0], label: labelOf[c][g[1]] || g[1], home: g[3], away: g[4], venue: g[5],
                          attendance: pg.snapshot ? null : g[2], pending: false });
        }
      }
    }
    V.recent.sort((x, y) => (y.date + y.league).localeCompare(x.date + x.league));
    return V;
  }

  window.AsOf = { computeView, minDate: "2025-12-01" };
})();
