// ホーム: コンテストの開始・終了までの残り時間
(function () {
  const list = document.querySelector("[data-now]");
  if (!list) return;
  const offset = Number(list.dataset.now) - Date.now(); // PC の時計がずれていても、正しい残り時間を出す
  const pad = (n) => String(n).padStart(2, "0");
  const DAY = 24 * 3600;
  let reloading = false;

  function render() {
    for (const el of list.querySelectorAll("[data-until]")) {
      const s = Math.max(0, Math.ceil((Number(el.dataset.until) - Date.now() - offset) / 1000));
      el.textContent = s >= DAY
        ? `${Math.floor(s / DAY)} 日 ${Math.floor((s % DAY) / 3600)} 時間`
        : `${Math.floor(s / 3600)}:${pad(Math.floor(s / 60) % 60)}:${pad(s % 60)}`;
      if (s === 0 && !reloading) { // 開始・終了したら、表示を新しくする
        reloading = true;
        setTimeout(() => location.reload(), 500 + Math.random() * 1500);
      }
    }
  }
  render();
  setInterval(render, 1000);
})();
