// コピーボタン: data-copy-target="要素の id" の中身をクリップボードにコピーする
(function () {
  async function copyText(text) {
    if (navigator.clipboard && window.isSecureContext) {
      await navigator.clipboard.writeText(text);
      return;
    }
    // http（ローカル開発）ではクリップボード API が使えないため古い方法で代用する
    const ta = document.createElement("textarea");
    ta.value = text;
    ta.style.position = "fixed";
    ta.style.opacity = "0";
    document.body.appendChild(ta);
    ta.select();
    document.execCommand("copy");
    ta.remove();
  }

  // data-copy-target="要素の id" はその中身を、data-copy-url="URL" は取得した全文をコピーする
  document.addEventListener("click", async (e) => {
    const btn = e.target.closest("[data-copy-target],[data-copy-url]");
    if (!btn) return;
    const original = btn.dataset.originalLabel || btn.textContent;
    btn.dataset.originalLabel = original;
    try {
      let text;
      if (btn.dataset.copyUrl) {
        btn.textContent = "コピー中…"; // 大きいと少し時間がかかる
        const res = await fetch(btn.dataset.copyUrl);
        if (!res.ok || res.redirected) throw new Error(res.status); // ログインが切れていると、ログイン画面が返ってくる
        text = await res.text();
      } else {
        text = document.getElementById(btn.dataset.copyTarget).textContent;
      }
      await copyText(text);
      btn.textContent = "コピーしました";
    } catch (err) {
      btn.textContent = "コピーできませんでした";
    }
    setTimeout(() => { btn.textContent = original; }, 1500);
  });
})();
