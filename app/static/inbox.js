// 管理者のメニュー（コンテストの外のページ）: まだ対応していないリクエスト・質問の件数を、開いている間も 1 分ごとに取り直す
(function () {
  const POLL_MS = 60 * 1000;
  const badge = document.querySelector("[data-inbox-badge]");
  let count = Number(badge.textContent);
  let polledAt = Date.now();

  async function poll() {
    polledAt = Date.now();
    let next;
    try {
      const res = await fetch("/admin/inbox/count", { cache: "no-store" });
      if (!res.ok) return;
      next = (await res.json()).count;
    } catch (e) {
      return; // 通信できなければ次の機会に取り直す
    }
    badge.textContent = next;
    badge.hidden = next === 0;
    if (next > count) showToast("新しいリクエスト・質問が届きました。", "/admin/inbox");
    count = next;
  }

  setInterval(() => {
    if (document.visibilityState === "visible" && Date.now() - polledAt >= POLL_MS) poll();
  }, 1000);
})();
