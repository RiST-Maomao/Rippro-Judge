// コンテストのページ共通: 残り時間の表示と、新しいお知らせ・回答（管理者には質問）の通知
(function () {
  const root = document.getElementById("contest-status");
  if (!root) return;
  const { url, noticesUrl } = root.dataset;
  const SEEN_KEY = "rippro-notices-seen:" + root.dataset.contestId;
  const DISMISSED_KEY = "rippro-notices-dismissed:" + root.dataset.contestId;
  const POLL_MS = (60 + Math.random() * 10) * 1000; // 全員のアクセスが重ならないように少しずらす
  const URGENT_MS = 5 * 60 * 1000;
  const TIMER_LABELS = { before: "開始まで", running: "残り" };

  const timerEl = document.querySelector("[data-timer]");
  const countdownEls = document.querySelectorAll("[data-countdown]");
  const badgeEl = document.querySelector("[data-notice-badge]");
  const reloadAtTarget = document.querySelector("[data-reload-at-target]") !== null;

  let status = JSON.parse(root.textContent);
  const initialPhase = status.phase;
  let polledAt = Date.now();
  let expired = false;
  // サーバーの時計 − ブラウザの時計。PC の時計がずれていても残り時間を正しく出すために使う
  let clockOffset = status.now - Date.now();

  // ---------- 残り時間 ----------
  function formatLeft(ms) {
    const s = Math.max(0, Math.ceil(ms / 1000));
    const pad = (n) => String(n).padStart(2, "0");
    return `${Math.floor(s / 3600)}:${pad(Math.floor(s / 60) % 60)}:${pad(s % 60)}`;
  }

  function renderTime() {
    const left = status.target === null ? null : status.target - (Date.now() + clockOffset);
    if (left !== null) countdownEls.forEach((el) => { el.textContent = formatLeft(left); });
    if (timerEl) {
      const justEnded = status.phase === "ended" && initialPhase !== "ended"; // 開いている間に終わった
      const label = justEnded ? "コンテスト終了" : left !== null ? TIMER_LABELS[status.phase] : "";
      timerEl.hidden = !label;
      timerEl.querySelector("[data-timer-label]").textContent = label || "";
      timerEl.querySelector("[data-countdown]").hidden = justEnded;
      timerEl.classList.toggle("timer-urgent", justEnded || (status.phase === "running" && left !== null && left <= URGENT_MS));
    }
    if (left !== null && left <= 0 && !expired) {
      expired = true;
      setTimeout(reloadAtTarget ? () => location.reload() : poll, 300 + Math.random() * 1200);
    }
  }

  // ---------- 通知 ----------
  const latest = () => Math.max(0, ...status.published);
  const seen = () => Number(localStorage.getItem(SEEN_KEY) || 0);

  function renderBadge() {
    if (!badgeEl) return;
    const n = status.unanswered ?? status.published.filter((t) => t > seen()).length;
    badgeEl.textContent = n;
    badgeEl.hidden = n === 0;
  }

  function showToast(message) {
    document.querySelector(".toast")?.remove();
    const toast = document.createElement("div");
    toast.className = "toast";
    toast.setAttribute("role", "status");
    const link = document.createElement("a");
    link.href = noticesUrl;
    link.textContent = "確認する";
    const close = document.createElement("button");
    close.type = "button";
    close.className = "link";
    close.textContent = "閉じる";
    close.addEventListener("click", () => {
      sessionStorage.setItem(DISMISSED_KEY, String(latest()));
      toast.remove();
    });
    toast.append(message, link, close);
    document.body.appendChild(toast);
  }

  // 参加者: まだ読んでも閉じてもいないお知らせ・回答があれば知らせる（終了後はバッジだけ）
  function notifyUnread() {
    if (status.unanswered !== null || !(status.phase in TIMER_LABELS)) return;
    const known = Math.max(seen(), Number(sessionStorage.getItem(DISMISSED_KEY) || 0));
    if (latest() > known) showToast("新しいお知らせ・回答があります。");
  }

  // ---------- 開いている間の更新 ----------
  async function poll() {
    polledAt = Date.now();
    const started = performance.now();
    let next;
    try {
      const res = await fetch(url, { cache: "no-store" });
      if (!res.ok) return;
      next = await res.json();
    } catch (e) {
      return; // 通信できなければ次の機会に取り直す
    }
    const previous = status;
    status = next;
    clockOffset = status.now + (performance.now() - started) / 2 - Date.now();
    expired = false;
    if (reloadAtTarget && status.phase !== initialPhase) { location.reload(); return; }
    renderTime();
    renderBadge();
    notifyUnread();
    if (status.unanswered > previous.unanswered) showToast("新しい質問が届きました。");
  }

  // お知らせのページを開いたら、そこに載っているものは読んだことにする
  if (document.querySelector("[data-notices-read]")) {
    localStorage.setItem(SEEN_KEY, String(Math.max(seen(), latest())));
  }
  renderTime();
  renderBadge();
  notifyUnread();

  // 「戻る」などで古いページが表示されたときは、埋め込まれた時刻も古いので取り直す
  const nav = performance.getEntriesByType("navigation")[0];
  if (nav && (nav.type === "back_forward" || nav.transferSize === 0)) {
    clockOffset = 0;
    renderTime();
    poll();
  }

  setInterval(() => {
    renderTime();
    const active = status.phase in TIMER_LABELS && document.visibilityState === "visible";
    if (active && Date.now() - polledAt >= POLL_MS) poll();
  }, 1000);
})();

// メニューの「コードテスト・提出」は、問題文を見ながら使えるように、別のタブで開く
(function () {
  const NAME = "rippro-code-test-tab";
  const link = document.querySelector("[data-code-test-tab]");
  // 「コードテスト・提出」を開いているタブの中では、ふつうのリンクとして使う
  if (!link || window.name === NAME || location.pathname === link.pathname) return;

  link.addEventListener("click", (e) => {
    if (e.ctrlKey || e.metaKey || e.shiftKey || e.altKey) return;
    // 空の URL で開くと、すでに開いているタブは中身（標準入力や結果）を保ったまま手に入る
    const tab = window.open("", NAME);
    if (!tab) return; // ブラウザに止められたら、このページで開く
    e.preventDefault();
    const url = new URL(link.href);
    const problemId = url.searchParams.get("problem_id");
    const select = tab.location.pathname === url.pathname && tab.document.querySelector("#submit-form select[name=problem_id]");
    if (!select) tab.location.href = url;
    else if (problemId && select.value !== problemId) { // 開いてあるタブの問題を、今見ている問題に合わせる
      select.value = problemId;
      select.dispatchEvent(new Event("change"));
    }
    tab.focus();
  });
})();
