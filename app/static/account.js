// アカウント設定: コードのひな形
(function () {
  const form = document.getElementById("template-form");
  const select = form.querySelector("[data-template-language]");
  const saveButton = form.querySelector("[type=submit]");
  const saveStatus = form.querySelector("[data-save-status]");
  const editors = new Map(); // 言語 → エディタ（一度でも選んだ言語だけ）

  function show() {
    const option = select.selectedOptions[0];
    for (const field of form.querySelectorAll("[data-template-field]")) {
      field.hidden = field.dataset.templateField !== option.value;
      if (field.hidden || editors.has(option.value)) continue;
      editors.set(option.value, createCodeEditor({
        textarea: field.querySelector("textarea"),
        status: field.querySelector("[data-syntax-status]"),
        language: () => option,
      }));
    }
  }

  // 提出の画面で最後に使った言語を選んでおく
  const last = localStorage.getItem("rippro-language");
  if ([...select.options].some((o) => o.value === last)) select.value = last;
  select.addEventListener("change", show);
  show();

  form.querySelector("[data-reset-template]").addEventListener("click", () => {
    editors.get(select.value).set(select.selectedOptions[0].dataset.default);
  });

  // 文法エラーのあるひな形を保存しようとしたら確かめる
  let checked = false;
  form.addEventListener("submit", async (e) => {
    if (checked) return;
    e.preventDefault();
    saveButton.disabled = true;
    saveStatus.textContent = "文法を確認しています…";
    await new Promise((r) => setTimeout(r)); // この submit イベントが終わるまでは、requestSubmit() が無視される
    const deadline = Date.now() + 8000;
    const broken = [];
    for (const [lang, editor] of editors) {
      const { label, default: original } = select.querySelector(`option[value="${lang}"]`).dataset;
      if (editor.get() === original) continue; // もとのひな形なら調べなくてよい
      const count = await editor.countErrors(deadline);
      if (count) broken.push(`${label}: ${count} 件`);
    }
    saveButton.disabled = false;
    saveStatus.textContent = "";
    if (broken.length && !confirm(`ひな形に文法エラーがあります（${broken.join("、")}）。\nこのまま保存しますか？`)) return;
    checked = true;
    form.requestSubmit();
  });
})();
