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

  document.addEventListener("click", async (e) => {
    const btn = e.target.closest("[data-copy-target]");
    if (!btn) return;
    const target = document.getElementById(btn.dataset.copyTarget);
    if (!target) return;
    const original = btn.dataset.originalLabel || btn.textContent;
    btn.dataset.originalLabel = original;
    try {
      await copyText(target.textContent);
      btn.textContent = "コピーしました";
    } catch (err) {
      btn.textContent = "コピーできませんでした";
    }
    setTimeout(() => { btn.textContent = original; }, 1500);
  });
})();
