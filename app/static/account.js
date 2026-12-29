// アカウント設定: コードのひな形
(function () {
  const form = document.getElementById("template-form");
  const select = form.querySelector("[data-template-language]");
  const saveButton = form.querySelector("[type=submit]");
  const resetButton = form.querySelector("[data-reset-template]");
  const saveStatus = form.querySelector("[data-save-status]");
  const editors = new Map(); // 言語 → { editor, option, saved }（一度でも選んだ言語だけ。saved は保存してある内容）
  let submitting = false;

  // 大きすぎて保存できなかったときは、欄の内容がまだ保存されていない（data-unsaved）
  const isChanged = () => "unsaved" in form.dataset || [...editors.values()].some((e) => e.editor.get() !== e.saved);
  function updateButtons() {
    saveButton.disabled = !isChanged();
    const { editor, option } = editors.get(select.value);
    resetButton.hidden = editor.get() === option.dataset.default;
  }

  function show() {
    const option = select.selectedOptions[0];
    for (const field of form.querySelectorAll("[data-template-field]")) {
      field.hidden = field.dataset.templateField !== option.value;
      if (field.hidden || editors.has(option.value)) continue;
      const textarea = field.querySelector("textarea");
      const editor = createCodeEditor({
        textarea, status: field.querySelector("[data-syntax-status]"), language: () => option, onChange: updateButtons,
      });
      editors.set(option.value, { editor, option, saved: textarea.value });
    }
    updateButtons();
  }

  // 提出の画面で最後に使った言語を選んでおく
  const last = localStorage.getItem("rippro-language");
  if ([...select.options].some((o) => o.value === last)) select.value = last;
  select.addEventListener("change", show);
  show();

  resetButton.addEventListener("click", () => {
    const { editor, option } = editors.get(select.value);
    if (confirm(`${option.text} のひな形を、最初の状態に戻しますか？\n今の内容は消えます（「ひな形を保存」を押すまでは確定しません）。`)) editor.set(option.dataset.default);
  });

  // 文法エラーのあるひな形を保存しようとしたら確かめる
  form.addEventListener("submit", async (e) => {
    if (submitting) return;
    e.preventDefault();
    saveButton.disabled = true;
    saveStatus.textContent = "文法を確認しています…";
    await new Promise((r) => setTimeout(r)); // この submit イベントが終わるまでは、requestSubmit() が無視される
    const deadline = Date.now() + 8000;
    const broken = [];
    for (const { editor, option, saved } of editors.values()) {
      if (editor.get() === saved || editor.get() === option.dataset.default) continue; // 変えていなければ調べなくてよい
      const count = await editor.countErrors(deadline);
      if (count) broken.push(`${option.text}: ${count} 件`);
    }
    saveStatus.textContent = "";
    updateButtons();
    if (broken.length && !confirm(`ひな形に文法エラーがあります（${broken.join("、")}）。\nこのまま保存しますか？`)) return;
    submitting = true;
    form.requestSubmit();
  });
  window.addEventListener("beforeunload", (e) => {
    if (isChanged() && !submitting) e.preventDefault(); // 保存せずに離れようとしたら確かめる
  });
})();
