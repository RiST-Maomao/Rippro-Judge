// ライトモードとダークモードの切り替え。描画の前に色が決まるよう、<head> で読み込む
(function () {
  const KEY = "rippro-theme"; // 自分で選んだとき（PC の設定と違うとき）だけ保存する
  const root = document.documentElement;
  const system = window.matchMedia("(prefers-color-scheme: dark)");
  const systemTheme = () => (system.matches ? "dark" : "light");

  function apply() {
    const theme = localStorage.getItem(KEY) || systemTheme();
    if (root.dataset.theme === theme) return;
    root.dataset.theme = theme;
    document.dispatchEvent(new Event("themechange")); // エディタの配色も変える（editor.js）
  }

  apply();
  system.addEventListener("change", apply);
  window.addEventListener("storage", apply); // 開いているほかのタブも合わせる
  document.addEventListener("click", (e) => {
    if (!e.target.closest("[data-toggle-theme]")) return;
    const next = root.dataset.theme === "dark" ? "light" : "dark";
    if (next === systemTheme()) localStorage.removeItem(KEY);
    else localStorage.setItem(KEY, next);
    apply();
  });
})();
