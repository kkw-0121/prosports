/* 기준일 달력: 버튼을 누르면 달력이 열리고, 달력 위에서 마우스 휠을 굴리면 위쪽 '연·월'이 바뀐다.
 * 고른 날짜는 숨은 입력칸(#asOfInput)에 넣고 change 이벤트를 보낸다 (app.js 가 받아서 화면을 다시 계산).
 */
(() => {
  "use strict";
  const WEEK = ["일", "월", "화", "수", "목", "금", "토"];
  const pad = (n) => String(n).padStart(2, "0");
  const ymd = (y, m, d) => `${y}-${pad(m + 1)}-${pad(d)}`;
  const label = (v) => (v ? v.replaceAll("-", ".") : "");

  function init({ input, button, panel }) {
    let viewY, viewM, lastWheel = 0;

    const bounds = () => ({ min: input.min || "1900-01-01", max: input.max || "2999-12-31" });
    const monthKey = (y, m) => y * 12 + m;
    function clampView() {
      const { min, max } = bounds();
      const lo = monthKey(+min.slice(0, 4), +min.slice(5, 7) - 1), hi = monthKey(+max.slice(0, 4), +max.slice(5, 7) - 1);
      let k = Math.min(Math.max(monthKey(viewY, viewM), lo), hi);
      viewY = Math.floor(k / 12); viewM = k % 12;
      return { lo, hi, k };
    }
    function move(delta) {
      viewM += delta;
      while (viewM < 0) { viewM += 12; viewY -= 1; }
      while (viewM > 11) { viewM -= 12; viewY += 1; }
      render();
    }
    function render() {
      const { lo, hi, k } = clampView();
      const { min, max } = bounds();
      const first = new Date(Date.UTC(viewY, viewM, 1)).getUTCDay();
      const days = new Date(Date.UTC(viewY, viewM + 1, 0)).getUTCDate();
      let cells = "";
      for (let i = 0; i < first; i++) cells += `<span class="cal-day empty"></span>`;
      for (let d = 1; d <= days; d++) {
        const v = ymd(viewY, viewM, d);
        const off = v < min || v > max;
        const cls = ["cal-day", off ? "off" : "", v === input.value ? "sel" : "", v === max ? "latest" : ""].join(" ");
        cells += off ? `<span class="${cls}">${d}</span>` : `<button type="button" class="${cls}" data-v="${v}">${d}</button>`;
      }
      panel.innerHTML = `
        <div class="cal-head">
          <button type="button" class="cal-nav" data-d="-1" ${k <= lo ? "disabled" : ""} aria-label="이전 달">‹</button>
          <b>${viewY}년 ${viewM + 1}월</b>
          <button type="button" class="cal-nav" data-d="1" ${k >= hi ? "disabled" : ""} aria-label="다음 달">›</button>
        </div>
        <div class="cal-week">${WEEK.map((w) => `<span>${w}</span>`).join("")}</div>
        <div class="cal-grid">${cells}</div>
        <div class="cal-foot"><span>휠을 굴리면 달이 바뀝니다</span>
          <button type="button" class="cal-latest" data-v="${max}">최신 (${label(max)})</button></div>`;
    }
    function open() {
      const v = input.value || input.max;
      viewY = +v.slice(0, 4); viewM = +v.slice(5, 7) - 1;
      render(); panel.hidden = false; button.setAttribute("aria-expanded", "true");
    }
    function close() { panel.hidden = true; button.setAttribute("aria-expanded", "false"); }
    function pick(v) {
      input.value = v; close(); sync();
      input.dispatchEvent(new Event("change", { bubbles: true }));
    }
    function sync() { button.querySelector(".asof-btn-text").textContent = label(input.value); }

    button.addEventListener("click", () => (panel.hidden ? open() : close()));
    panel.addEventListener("click", (e) => {
      const nav = e.target.closest(".cal-nav"); if (nav) { move(+nav.dataset.d); return; }
      const day = e.target.closest("[data-v]"); if (day) pick(day.dataset.v);
    });
    panel.addEventListener("wheel", (e) => {          // 휠로 달 바꾸기 (너무 빨리 넘어가지 않게 0.15초 간격)
      e.preventDefault();
      const now = Date.now(); if (now - lastWheel < 150) return; lastWheel = now;
      move(e.deltaY > 0 ? 1 : -1);
    }, { passive: false });
    // 바깥 클릭이면 닫기. 달 넘기기는 달력을 다시 그려 누른 버튼이 사라지므로, 클릭 당시 경로(composedPath)로 판단
    document.addEventListener("click", (e) => {
      const path = e.composedPath();
      if (!panel.hidden && !path.includes(panel) && !path.includes(button)) close();
    });
    document.addEventListener("keydown", (e) => { if (e.key === "Escape" && !panel.hidden) close(); });
    sync();
    return { sync, open, close };
  }

  window.AsOfCalendar = { init };
})();
