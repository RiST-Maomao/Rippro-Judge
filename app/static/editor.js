// 提出フォーム: 書きかけのコードの保存と切り替え、コードテスト（エディタと構文チェックは code_editor.js）
(function () {
  const form = document.getElementById("submit-form");
  if (!form) return;
  const textarea = form.querySelector("[data-code-editor]");
  const languageSelect = form.querySelector("select[name=language]");
  const problemSelect = form.querySelector("select[name=problem_id]"); // 「コードテスト・提出」のページにだけある
  const fileInput = form.querySelector("[data-source-file]");
  const resultsEl = form.querySelector(".test-results");
  const customBox = form.querySelector(".custom-run");
  const customStdin = customBox.querySelector("[data-custom-stdin]");
  // 「コードテスト・提出」のページにだけある、自由入力の結果を出す欄（問題ページでは resultsEl に出す）
  const customStdout = customBox.querySelector("[data-custom-stdout]");
  const customStatus = customBox.querySelector("[data-custom-status]");
  const STORAGE_KEY = "rippro-source:" + location.pathname;
  const LANG_KEY = "rippro-language";
  const selectedOption = () => languageSelect.selectedOptions[0];
  const sourceKey = () => [STORAGE_KEY, ...(problemSelect ? [problemSelect.value] : []), languageSelect.value].join(":");
  const templateOf = () => selectedOption().dataset.template;

  // 前回使った言語を選んでおく（過去の提出を編集するときは、その提出の言語のままにする）
  const fromSubmission = form.querySelector("[data-from-submission]");
  const lastLang = localStorage.getItem(LANG_KEY);
  if (!fromSubmission && lastLang && [...languageSelect.options].some((o) => o.value === lastLang)) languageSelect.value = lastLang;

  function problemId() {
    const el = form.elements["problem_id"];
    return el ? Number(el.value) : 0;
  }

  // 問題ごとに分ける前に保存された書きかけのコードは、最初に開いた問題のものとして引き継ぐ
  if (problemSelect) {
    for (const { value: lang } of languageSelect.options) {
      const oldKey = STORAGE_KEY + ":" + lang;
      const newKey = [STORAGE_KEY, problemSelect.value, lang].join(":");
      const old = localStorage.getItem(oldKey);
      if (old !== null && localStorage.getItem(newKey) === null) localStorage.setItem(newKey, old);
      localStorage.removeItem(oldKey);
    }
  }

  // 書きかけのコードを問題と言語ごとにブラウザに残す（ページを移動しても消えないように）
  function saveDraft() {
    const value = code.get();
    if (value === templateOf()) localStorage.removeItem(sourceKey());
    else localStorage.setItem(sourceKey(), value);
  }
  const draftOrTemplate = () => localStorage.getItem(sourceKey()) || templateOf();
  if (!textarea.value) textarea.value = draftOrTemplate();
  const code = createCodeEditor({
    textarea, status: document.getElementById("syntax-status"), language: selectedOption, onChange: saveDraft,
  });

  // 過去の提出のコードを読み込んだとき: 書きかけだったコードがあれば、戻せるようにしておく
  if (fromSubmission) {
    localStorage.setItem(LANG_KEY, languageSelect.value);
    history.replaceState(null, "", location.pathname + location.hash); // 再読み込みでは編集中のコードを優先する
    const draft = localStorage.getItem(sourceKey());
    const restore = fromSubmission.querySelector("[data-restore-draft]");
    if (draft && draft !== textarea.value) {
      restore.hidden = false;
      restore.addEventListener("click", () => { code.set(draft); fromSubmission.remove(); });
    }
  }

  // 問題や言語を切り替えたら、そこで書きかけのコード（無ければひな形）に切り替える
  function switchSource() {
    fromSubmission?.remove(); // 読み込んだ提出のコードではなくなる
    code.show(draftOrTemplate());
  }
  languageSelect.addEventListener("change", () => {
    localStorage.setItem(LANG_KEY, languageSelect.value);
    switchSource();
    Object.assign(panel, { stdout: "", status: "", results: "", run: null }); // 切り替える前のコードの結果を残さない
    paintPanel();
  });
  problemSelect?.addEventListener("change", () => {
    history.replaceState(null, "", "?problem_id=" + problemSelect.value); // 再読み込みしても同じ問題を開く
    switchSource();
    panel.stdin = customStdin.value;
    panel = currentPanel();
    customStdin.value = panel.stdin;
    paintPanel();
  });

  // ---------- ファイルの読み込み ----------
  if (fileInput) {
    fileInput.addEventListener("change", async () => {
      const file = fileInput.files[0];
      if (!file) return;
      code.set(await file.text());
      fileInput.value = ""; // 読み込んだ内容はエディタから提出する
    });
  }

  // ---------- コードテスト ----------
  const escapeHtml = (s) => s.replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
  const verdictTitles = { AC: "正解", WA: "不正解", RE: "実行時エラー", TLE: "実行時間超過", MLE: "メモリ超過", IE: "判定できませんでした", OK: "実行完了" };
  const busyButtons = form.querySelectorAll("[data-run-samples],[data-run-custom]");

  function verdictBadge(v) {
    return `<span class="verdict v-${v.toLowerCase()}" title="${verdictTitles[v] || v}">${v}</span>`;
  }

  // 標準入力・標準出力と結果は、問題ごとに持っておく（別の問題に切り替えて戻っても残る）
  const panels = new Map();
  function currentPanel() {
    const id = problemId();
    if (!panels.has(id)) panels.set(id, { stdin: "", stdout: "", status: "", results: "", run: null });
    return panels.get(id);
  }
  let panel = currentPanel();
  function paintPanel() {
    resultsEl.innerHTML = panel.results;
    if (customStdout) { customStdout.textContent = panel.stdout; customStatus.innerHTML = panel.status; }
  }

  async function runTest(stdin) {
    const target = panel; // 実行中に問題を切り替えても、結果は実行した問題のほうに出す
    const update = (values) => { Object.assign(target, values); if (target === panel) paintPanel(); };
    if (stdin !== null) update({ stdout: "", status: "" }); // 前の出力を残さない
    if (!code.get().trim()) { update({ results: `<p class="flash flash-error">ソースコードが空です。</p>` }); return; }
    const run = (target.run = {}); // 実行中に言語を切り替えると null に戻り、結果は出さない
    busyButtons.forEach((b) => (b.disabled = true));
    update({ results: `<p class="muted">実行中…（混雑時は順番待ちになります）</p>` });
    try {
      const res = await fetch("/api/test", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ problem_id: problemId(), language: languageSelect.value, source: code.get(), stdin }),
      });
      const view = resultView(await res.json());
      if (target.run === run) update(view);
    } catch (e) {
      if (target.run === run) update({ results: `<p class="flash flash-error">通信に失敗しました。</p>` });
    } finally {
      busyButtons.forEach((b) => (b.disabled = false));
    }
  }

  // 実行時エラーの理由と標準エラー出力（どちらも無ければ何も出さない）
  function errorHtml(r) {
    return (r.reason ? `<p class="run-error">実行時エラー: ${escapeHtml(r.reason)}</p>` : "")
      + (r.stderr ? `<div class="test-io"><div><h4>標準エラー出力</h4><pre>${escapeHtml(r.stderr)}</pre></div></div>` : "");
  }

  // コードテストの結果を、画面に出す内容（results: 結果の HTML、stdout と status: 標準出力の欄）にする
  function resultView(data) {
    if (data.status !== "ok") {
      return { results: `<p class="flash flash-error">${escapeHtml(data.message || "実行できませんでした。")}</p>` };
    }
    if (!data.compile_ok) {
      return { results: `<div class="test-summary">${verdictBadge("CE")} コンパイルエラー</div>
        <pre class="compile-msg">${escapeHtml(data.compile_message)}</pre>` };
    }
    const view = {};
    let results = data.results;
    let html = "";
    if (customStdout && results.length === 1 && results[0].expected === null && results[0].dialog === null) {
      const [r] = results;
      view.stdout = r.output;
      view.status = `${verdictBadge(r.verdict)} ${r.time_ms} ms · ${r.memory_kb} KB${r.output ? "" : "（出力なし）"}`;
      const error = errorHtml(r);
      if (error) html += `<div class="test-case">${error}</div>`;
      results = [];
    }
    const samples = results.filter((r) => r.expected !== null || r.dialog !== null);
    const unjudged = samples.filter((r) => r.verdict === "IE").length;
    if (unjudged) {
      html += `<p class="flash flash-warn">判定プログラムのエラーで、サンプル ${samples.length} 件中 ${unjudged} 件は正解かどうかを判定できませんでした。運営に連絡してください。</p>`;
    } else if (samples.length) {
      const ac = samples.filter((r) => r.verdict === "AC").length;
      const all = ac === samples.length;
      html += `<div class="test-summary">${verdictBadge(all ? "AC" : "WA")} サンプル ${ac} / ${samples.length} 件正解${all ? "！ 提出してみましょう。" : ""}</div>`;
    }
    for (const r of results) {
      const isOpen = r.verdict !== "AC" ? "open" : "";
      html += `<details class="test-case" ${isOpen}>
        <summary>${verdictBadge(r.verdict)} <strong>${escapeHtml(r.name)}</strong>
          <span class="muted small">${r.time_ms} ms · ${r.memory_kb} KB</span></summary>
        ${r.dialog !== null ? `<div class="test-io two">
          <div><h4>ジャッジに渡された値</h4><pre>${escapeHtml(r.input)}</pre></div>
          <div><h4>やりとり（&gt; があなたの出力、&lt; が受け取った入力）</h4><pre>${escapeHtml(r.dialog || "（何も出力されませんでした。flush を忘れていないか確認してください）")}</pre></div>
        </div>` : `<div class="test-io ${r.expected !== null ? "three" : "two"}">
          <div><h4>入力</h4><pre>${escapeHtml(r.input)}</pre></div>
          <div><h4>あなたの出力</h4><pre>${escapeHtml(r.output)}</pre></div>
          ${r.expected !== null ? `<div><h4>期待される出力</h4><pre>${escapeHtml(r.expected)}</pre></div>` : ""}
        </div>`}
        ${errorHtml(r)}
      </details>`;
    }
    if (data.compile_message) html += `<details class="test-case"><summary class="muted small">コンパイラの警告</summary><pre class="compile-msg">${escapeHtml(data.compile_message)}</pre></details>`;
    view.results = html;
    return view;
  }

  form.querySelector("[data-run-samples]").addEventListener("click", () => runTest(null));
  form.querySelector("[data-toggle-custom]")?.addEventListener("click", () => {
    customBox.hidden = !customBox.hidden;
    if (!customBox.hidden) customStdin.focus();
  });
  form.querySelector("[data-run-custom]").addEventListener("click", () => runTest(customStdin.value));
})();
