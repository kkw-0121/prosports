"""화면용 데이터 묶음 생성: baseline(엑셀 확정값) + data/games(수집) + data/official + status → site/data/summary.json

규칙은 config/leagues.yaml 에서 읽는다 (하드코딩 없음).
- collect 목록에 있는 시즌: 수집한 경기로 항목별 합계 계산 (WKBL은 stage_totals)
- 그 밖의 시즌: 엑셀 확정값
실행: python scripts/build_summary.py
"""
from __future__ import annotations

import json
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from common import (BASELINE_PATH, DATA_DIR, ROOT, average, load_config,  # noqa: E402
                    load_json, save_json, season_id)

KST = timezone(timedelta(hours=9))
OUT = ROOT / "site" / "data" / "summary.json"
STALE_HOURS = 26          # 마지막 성공이 이보다 오래되면 '지연'


def item_from_games(item: dict, games: list[dict]) -> dict:
    sel = [g for g in games if g["stage"] in item["stages"] and not g.get("pending")
           and ("division" not in item or g.get("division") == item["division"])]
    return {"attendance": sum(g["attendance"] or 0 for g in sel), "games": len(sel)}


def collected_items(lg: dict, data: dict) -> tuple[dict, list[str]]:
    games, notes = data["games"], []
    st = data.get("stage_totals")
    items = {}
    for it in lg["items"]:
        if st:   # WKBL: 관중은 시즌 합계 스냅샷 기준 (경기별 관중 미공개)
            v = st.get(it["key"], {"attendance": None, "games": 0})
            items[it["key"]] = {"attendance": v["attendance"], "games": v["games"]}
            if v["attendance"] is None:
                notes.append(f"{it['label']}: 정규/PO 관중을 나눌 수 없음 (연맹이 경기별 관중을 공개하지 않음)")
        else:
            items[it["key"]] = item_from_games(it, games)
    pending = [g for g in games if g.get("pending")]
    if pending:
        notes.append(f"관중 반영 대기 {len(pending)}경기 (연맹 집계 반영 후 포함): "
                     + ", ".join(f"{g['date']} {g['home']}-{g['away']}" for g in pending[:3]))
    return items, notes


def official_compare(lg: dict, items: dict, total: dict, official: dict | None) -> list[dict]:
    """연맹 공식 누적치 ↔ 경기별 합계 비교 목록."""
    if not official:
        return []
    labels = {it["key"]: it["label"] for it in lg["items"]}
    out = []
    for key, v in official["items"].items():
        if key == "total":
            label, mine = "시즌 전체", total["attendance"]
        elif key in items:
            label, mine = labels[key], items[key]["attendance"]
        elif key.endswith("_total"):
            stage = key[: -len("_total")]
            keys = [it["key"] for it in lg["items"] if stage in it["stages"]]
            label = {"regular": "정규리그 (남녀 합)", "postseason": "포스트시즌 (남녀 합)"}.get(stage, key)
            vals = [items[k]["attendance"] for k in keys]
            mine = None if any(x is None for x in vals) else sum(vals)
        else:
            continue
        diff = None if mine is None else v["attendance"] - mine
        out.append({"key": key, "label": label, "official": v["attendance"], "ours": mine,
                    "diff": diff, "note": v.get("note")})
    return out


def league_status(s: dict | None, now: datetime) -> dict:
    if not s:
        return {"state": "fail", "label": "실패", "message": "아직 수집 기록 없음"}
    err, ok = s.get("last_error"), s.get("last_success")
    if err and (not ok or err["at"] >= ok):
        return {"state": "fail", "label": "실패", "message": err["message"], "last_success": ok}
    if ok and now - datetime.fromisoformat(ok) > timedelta(hours=STALE_HOURS):
        return {"state": "delay", "label": "지연", "message": f"마지막 성공 {ok[:16].replace('T', ' ')}",
                "last_success": ok}
    return {"state": "ok", "label": "정상", "message": f"마지막 성공 {ok[:16].replace('T', ' ')}",
            "last_success": ok}


# ---------------------------------------------------------------- 2차 화면: 시즌 진행 현황 · 최근 경기
RECENT_DAYS = 7


def _day(d: str, first: str) -> int:
    return (datetime.fromisoformat(d) - datetime.fromisoformat(first)).days + 1


def cumulative(games: list[dict]) -> list[dict]:
    """경기별 관중 → 날짜별 누적 [{date, day(개막 후 N일째), attendance, games}]. 관중 모르는 경기는 제외."""
    known = sorted((g for g in games if g.get("attendance") is not None and not g.get("pending")),
                   key=lambda g: g["date"])
    if not known:
        return []
    first, out, a, n = known[0]["date"], [], 0, 0
    for g in known:
        a += g["attendance"]
        n += 1
        if out and out[-1]["date"] == g["date"]:
            out[-1].update(attendance=a, games=n)
        else:
            out.append({"date": g["date"], "day": _day(g["date"], first), "attendance": a, "games": n})
    return out


def wkbl_cumulative(data: dict) -> list[dict]:
    """WKBL: 경기별 관중이 없어 매 수집 때 저장한 시즌 합계 기록으로 누적 곡선을 만든다."""
    dates = sorted(g["date"] for g in data["games"])
    if not dates:
        return []
    return [{"date": h["last_game"], "day": _day(h["last_game"], dates[0]), "attendance": h["total"], "games": h["games"]}
            for h in data.get("total_history", []) if h.get("last_game")]


def at_day(points: list[dict], day: int) -> dict | None:
    """그 날짜(개막 후 N일)까지의 누적값 (그날 경기가 없으면 직전 값)."""
    best = None
    for p in points:
        if p["day"] <= day:
            best = p
    return best


def rate(cur, prev):
    return None if cur is None or not prev else (cur - prev) / prev * 100


def _per_game_file(code: str, sid: str | None) -> Path | None:
    """그 시즌의 경기별 자료: 자동 수집 파일(data/games) 우선, 없으면 비교용 자료(data/reference)."""
    if not sid:
        return None
    for folder in ("games", "reference"):
        p = DATA_DIR / folder / f"{code}_{sid}.json"
        if p.exists():
            return p
    return None


def progress_entry(code: str, lg: dict, sid: str, prev_sid: str | None, has_data: bool) -> dict:
    """한 연도(엑셀 행)·한 리그의 시즌 진행 현황."""
    entry = {"season": sid, "prev_season": prev_sid, "state": "none", "cur": [], "prev": [], "compare": None, "notes": []}
    path = _per_game_file(code, sid)
    if not has_data:
        entry["state"] = "pre"
        entry["notes"].append("시즌 시작 전 (개막 후 자동으로 표시)")
        return entry
    if path is None:
        entry["notes"].append("이 시즌은 경기별 관중 자료가 없어 진행 현황을 표시할 수 없습니다"
                              + (" (WKBL은 경기별 관중 미공개)." if code == "WKBL" else "."))
        return entry
    data = load_json(path)
    snapshot = data.get("attendance_method") == "season_total_snapshot"
    cur = wkbl_cumulative(data) if snapshot else cumulative(data["games"])
    pp = _per_game_file(code, prev_sid)
    prev = cumulative(load_json(pp)["games"]) if pp and code != "WKBL" else []
    entry.update(state="live" if sid in lg["collect"] else "final", cur=cur, prev=prev)
    if snapshot:
        started = (data.get("total_history") or [{}])[0].get("recorded_at", "")[:10]
        entry["notes"].append("WKBL은 경기별 관중을 공개하지 않아, 매일 수집한 시즌 합계로 그린 곡선입니다"
                              + (f" (기록 시작 {started})." if started else "."))
    if not prev and prev_sid:
        entry["notes"].append(f"지난 시즌({prev_sid}) 경기별 관중 자료가 없어 같은 시점 비교 불가")
    if cur and prev:
        last = cur[-1]
        p = at_day(prev, last["day"])
        if p:
            ca, pa = last["attendance"] / last["games"], p["attendance"] / p["games"]
            entry["compare"] = {
                "day": last["day"], "date": last["date"], "prev_date": p["date"],
                "cur": {"attendance": last["attendance"], "games": last["games"], "average": ca},
                "prev": {"attendance": p["attendance"], "games": p["games"], "average": pa},
                "rate_attendance": rate(last["attendance"], p["attendance"]),
                "rate_average": rate(ca, pa),
            }
    return entry


def build_progress(cfg: dict, leagues_out: dict) -> list[dict]:
    """연도(엑셀 행)마다 리그별 시즌 진행 현황. 화면에서 고른 연도의 것만 보여준다."""
    out = []
    for i, srow in enumerate(cfg["seasons"]):
        row = {}
        for code, lg in cfg["leagues"].items():
            sid = season_id(srow, lg)
            prev_sid = season_id(cfg["seasons"][i - 1], lg) if i > 0 else None
            row[code] = progress_entry(code, lg, sid, prev_sid, leagues_out[code]["seasons"][sid]["has_data"])
        out.append(row)
    return out


def build_recent(cfg: dict, as_of: str) -> list[dict]:
    """최근 7일 경기 목록 (자동 수집 시즌 기준)."""
    start = (datetime.fromisoformat(as_of) - timedelta(days=RECENT_DAYS - 1)).strftime("%Y-%m-%d")
    rows = []
    for code, lg in cfg["leagues"].items():
        for sid in lg["collect"]:
            p = DATA_DIR / "games" / f"{code}_{sid}.json"
            if not p.exists():
                continue
            for g in load_json(p)["games"]:
                if not (start <= g["date"] <= as_of):
                    continue
                item = next((it for it in lg["items"] if g["stage"] in it["stages"]
                             and ("division" not in it or it["division"] == g.get("division"))), None)
                rows.append({"league": code, "date": g["date"], "label": item["label"] if item else g["stage"],
                             "home": g.get("home"), "away": g.get("away"), "venue": g.get("venue"),
                             "attendance": g.get("attendance"), "pending": bool(g.get("pending"))})
    rows.sort(key=lambda r: (r["date"], r["league"]), reverse=True)
    return rows


GAMES_OUT = ROOT / "site" / "data" / "games.json"


def build_games_bundle(cfg: dict) -> dict:
    """기준일 보기용 경기별 자료 묶음. 화면에서 날짜를 바꿀 때만 불러온다.

    {리그: {시즌: {live, snapshot, games: [[날짜, 항목키, 관중|null, 홈, 원정, 경기장, 반영대기]], history}}}
    경기별 자료가 있는 시즌만 (자동 수집 파일 우선, 없으면 비교용 자료).
    """
    out = {}
    for code, lg in cfg["leagues"].items():
        for srow in cfg["seasons"]:
            sid = season_id(srow, lg)
            path = _per_game_file(code, sid)
            if path is None:
                continue
            data = load_json(path)
            rows = []
            for g in data["games"]:
                item = next((it for it in lg["items"] if g["stage"] in it["stages"]
                             and ("division" not in it or it["division"] == g.get("division"))), None)
                if item is None:
                    continue
                rows.append([g["date"], item["key"], g.get("attendance"), g.get("home"), g.get("away"),
                             g.get("venue"), 1 if g.get("pending") else 0])
            rows.sort(key=lambda r: r[0])
            out.setdefault(code, {})[sid] = {
                "live": sid in lg["collect"],
                "snapshot": data.get("attendance_method") == "season_total_snapshot",
                "games": rows,
                "history": [[h["last_game"], h["games"], h["total"]] for h in data.get("total_history", [])
                            if h.get("last_game")],
            }
    return out


def main() -> None:
    cfg = load_config()
    base = load_json(BASELINE_PATH)
    status_path = DATA_DIR / "status.json"
    status = load_json(status_path) if status_path.exists() else {"leagues": {}}
    now = datetime.now(KST)

    leagues_out, latest_collect = {}, None
    for code, lg in cfg["leagues"].items():
        seasons_out = {}
        for srow in cfg["seasons"]:
            sid = season_id(srow, lg)
            src = "baseline"
            notes, official, collected_at = [], None, None
            snap = {}      # 여자농구: 일정상 경기 수 · 관중 반영 경기 수 · 반영 기준일
            gpath = DATA_DIR / "games" / f"{code}_{sid}.json"
            if gpath.exists():
                # 수집 파일이 있으면 그 값을 씀. collect 목록에 있으면 '진행 중'(collected),
                # 시즌이 끝나 목록에서 뺐으면 마지막 수집값으로 고정된 확정값(final)
                data = load_json(gpath)
                items, notes = collected_items(lg, data)
                src, collected_at = ("collected" if sid in lg["collect"] else "final"), data["collected_at"]
                if src == "collected":
                    latest_collect = max(latest_collect or collected_at, collected_at)
                opath = DATA_DIR / "official" / f"{code}_{sid}.json"
                official = load_json(opath) if opath.exists() else None
                last_game = max((g["date"] for g in data["games"]), default=None)
                if data.get("attendance_method") == "season_total_snapshot":
                    hist = [h for h in data.get("total_history", []) if h.get("last_game")]
                    snap = {"played_games": len(data["games"]),
                            "pending_games": sum(1 for g in data["games"] if g.get("pending")),
                            "reflected_through": hist[-1]["last_game"] if hist else None}
            else:
                items = {k: {"attendance": v["attendance"], "games": v["games"]}
                         for k, v in base["leagues"][code][sid].items()}
                last_game = None
                if sid in lg["collect"]:
                    notes.append("아직 수집 기록 없음 → 엑셀 값 표시")
            vals = [items[k] for k in lg["total"]]
            att = None if any(v["attendance"] is None and (v["games"] or 0) > 0 for v in vals) \
                else sum(v["attendance"] or 0 for v in vals)
            games = sum(v["games"] or 0 for v in vals)
            total = {"attendance": att, "games": games,
                     "average": None if att is None else average(att, games)}
            for v in items.values():
                v["average"] = None if v["attendance"] is None else average(v["attendance"] or 0, v["games"] or 0)
            seasons_out[sid] = {
                "row": srow["row_label"], "source": src, "items": items, "total": total,
                "has_data": games > 0, "collected_at": collected_at, "last_game": last_game,
                "official": official_compare(lg, items, total, official) if official else [],
                "official_status": ("provided" if official else
                                    ("not_provided" if src in ("collected", "final") else "baseline")),
                "notes": notes,
                **snap,
            }
        leagues_out[code] = {
            "code": code, "name": lg["name"], "abbr": lg.get("abbr", code), "sheet": lg["sheet"],
            "items": [{"key": it["key"], "label": it["label"]} for it in lg["items"]],
            "total_items": lg["total"], "seasons": seasons_out,
            "status": league_status(status["leagues"].get(code), now),
        }

    # 종합 행 (연도별 전체)
    rows = []
    for srow in cfg["seasons"]:
        per = {code: leagues_out[code]["seasons"][season_id(srow, lg)]["total"]
               for code, lg in cfg["leagues"].items()}
        att = sum(v["attendance"] or 0 for v in per.values())
        games = sum(v["games"] for v in per.values())
        rows.append({"row": srow["row_label"], "year": srow["year"], "split": srow["split"],
                     "attendance": att, "games": games, "average": average(att, games),
                     "complete": all(v["attendance"] is not None for v in per.values())})

    as_of = (datetime.fromisoformat(latest_collect) if latest_collect else now)
    save_json(OUT, {
        "generated_at": now.isoformat(timespec="seconds"),
        "as_of": as_of.strftime("%Y-%m-%d"),
        "excel_as_of": base["excel_as_of"],
        "rows": rows,
        "leagues": leagues_out,
        "progress": build_progress(cfg, leagues_out),
        "recent": build_recent(cfg, as_of.strftime("%Y-%m-%d")),
        "recent_days": RECENT_DAYS,
        "excel": {   # 엑셀 다운로드 시 채울 칸 (config 그대로 전달)
            "template": "template/양식.xlsx",
            "summary_sheet": cfg["workbook"]["summary_sheet"],
            "as_of_cell": cfg["workbook"]["as_of_cell"],
            "summary_first_row": cfg["workbook"]["summary_first_row"],
            "overall_total_col": cfg["workbook"]["overall_total_col"],
            "overall_avg_col": cfg["workbook"]["overall_avg_col"],
            "official_sheet": "공식 집계 대조",
            "seasons": [s["row_label"] for s in cfg["seasons"]],
            "leagues": {code: {"sheet": lg["sheet"], "season_format": lg["season_format"],
                               "summary_cols": lg["summary_cols"], "total": lg["total"],
                               "items": [{k: it[k] for k in ("key", "label", "first_row", "attendance_col", "games_col")}
                                         for it in lg["items"]]}
                        for code, lg in cfg["leagues"].items()},
        },
    })
    GAMES_OUT.write_text(json.dumps(build_games_bundle(cfg), ensure_ascii=False, separators=(",", ":")),
                         encoding="utf-8")   # 크기를 줄이려고 줄바꿈 없이 저장
    print(f"저장: {OUT}, {GAMES_OUT}")


if __name__ == "__main__":
    main()
