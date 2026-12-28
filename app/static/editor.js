// 提出フォームのコードエディタ・構文チェック（赤波線）・コードテスト
(function () {
  const form = document.getElementById("submit-form");
  if (!form) return;
  const textarea = form.querySelector("[data-code-editor]");
  const languageSelect = form.querySelector("select[name=language]");
  const fileInput = form.querySelector("[data-source-file]");
  const statusEl = document.getElementById("syntax-status");
  const resultsEl = form.querySelector(".test-results");
  const customBox = form.querySelector(".custom-run");
  const customStdin = customBox.querySelector("[data-custom-stdin]");
  // 「コードテスト・提出」のページにだけある、自由入力の結果を出す欄（問題ページでは resultsEl に出す）
  const customStdout = customBox.querySelector("[data-custom-stdout]");
  const customStatus = customBox.querySelector("[data-custom-status]");
  const STORAGE_KEY = "rippro-source:" + location.pathname;
  const LANG_KEY = "rippro-language";
  const selectedOption = () => languageSelect.options[languageSelect.selectedIndex];
  const sourceKey = () => STORAGE_KEY + ":" + languageSelect.value;
  const templateOf = () => selectedOption()?.dataset.template || "";

  // 前回使った言語を選んでおく（過去の提出を編集するときは、その提出の言語のままにする）
  const fromSubmission = form.querySelector("[data-from-submission]");
  const lastLang = localStorage.getItem(LANG_KEY);
  if (!fromSubmission && lastLang && [...languageSelect.options].some((o) => o.value === lastLang)) languageSelect.value = lastLang;

  // ---------- エディタ（Monaco が読み込めなければ textarea のまま使う） ----------
  let editor = null;
  const getSource = () => (editor ? editor.getValue() : textarea.value);
  const setSource = (text) => { if (editor) editor.setValue(text); else textarea.value = text; };

  function problemId() {
    const el = form.elements["problem_id"];
    return el ? Number(el.value) : 0;
  }

  // 書きかけのコードを言語ごとにブラウザに残す（ページを移動しても消えないように）
  if (!textarea.value) {
    textarea.value = localStorage.getItem(sourceKey()) || "";
  }
  textarea.placeholder = templateOf();

  // 過去の提出のコードを読み込んだとき: 書きかけだったコードがあれば、戻せるようにしておく
  if (fromSubmission) {
    localStorage.setItem(LANG_KEY, languageSelect.value);
    history.replaceState(null, "", location.pathname + location.hash); // 再読み込みでは編集中のコードを優先する
    const draft = localStorage.getItem(sourceKey());
    const restore = fromSubmission.querySelector("[data-restore-draft]");
    if (draft && draft !== textarea.value) {
      restore.hidden = false;
      restore.addEventListener("click", () => { setSource(draft); fromSubmission.remove(); });
    }
  }

  const MONACO_BASE = "https://cdn.jsdelivr.net/npm/monaco-editor@0.52.2/min";

  // Monaco の AMD ローダーは KaTeX など他のスクリプトの読み込みを妨げるため、ページの読み込み後に読む
  function loadMonaco() {
    const s = document.createElement("script");
    s.src = MONACO_BASE + "/vs/loader.js";
    s.onload = initMonaco;
    document.head.appendChild(s);
  }

  const editorTheme = () => (document.documentElement.dataset.theme === "dark" ? "vs-dark" : "vs");

  function initMonaco() {
    if (typeof require === "undefined" || !require.config) return;
    const base = MONACO_BASE;
    require.config({ paths: { vs: base + "/vs" } });
    // CDN 上のワーカーを読むためのおまじない（同一オリジン制限の回避）
    window.MonacoEnvironment = {
      getWorkerUrl: () =>
        "data:text/javascript;charset=utf-8," +
        encodeURIComponent(`self.MonacoEnvironment={baseUrl:'${base}/'};importScripts('${base}/vs/base/worker/workerMain.js');`),
    };
    require(["vs/editor/editor.main"], () => {
      const holder = document.createElement("div");
      holder.className = "code-editor";
      textarea.insertAdjacentElement("afterend", holder);
      textarea.hidden = true;
      editor = monaco.editor.create(holder, {
        value: textarea.value || templateOf(),
        language: selectedOption()?.dataset.monaco || "cpp",
        theme: editorTheme(),
        fontSize: 14,
        minimap: { enabled: false },
        automaticLayout: true,
        scrollBeyondLastLine: false,
        tabSize: 4,
        insertSpaces: true,
        renderWhitespace: "none",
      });
      document.addEventListener("themechange", () => monaco.editor.setTheme(editorTheme()));
      editor.onDidChangeModelContent(() => {
        const value = editor.getValue();
        if (value !== templateOf()) localStorage.setItem(sourceKey(), value);
        scheduleCheck();
      });
      scheduleCheck(0);
    }, () => { /* 読み込み失敗時は textarea のまま */ });
  }
  textarea.addEventListener("input", () => localStorage.setItem(sourceKey(), textarea.value));

  // 言語を切り替えたら、その言語で書きかけのコード（無ければひな形）に切り替える
  languageSelect.addEventListener("change", () => {
    localStorage.setItem(LANG_KEY, languageSelect.value);
    const next = localStorage.getItem(sourceKey()) || templateOf();
    if (editor) {
      monaco.editor.setModelLanguage(editor.getModel(), selectedOption().dataset.monaco || "plaintext");
      monaco.editor.setModelMarkers(editor.getModel(), "gcc", []);
      editor.setValue(next);
    } else {
      textarea.value = localStorage.getItem(sourceKey()) || "";
      textarea.placeholder = templateOf();
    }
    statusEl.textContent = "";
    scheduleCheck(0);
  });

  // ---------- 構文チェック（サーバーで g++ -fsyntax-only を実行して赤波線を引く） ----------
  let checkTimer = null;
  let checkSeq = 0;
  let checkDisabled = false;

  function scheduleCheck(delay = 1200) {
    if (checkDisabled || !editor) return;
    if (!selectedOption()?.dataset.syntax) return; // この言語は構文チェックなし
    clearTimeout(checkTimer);
    checkTimer = setTimeout(runCheck, delay);
  }

  function markerRange(model, d) {
    const line = Math.min(Math.max(d.line, 1), model.getLineCount());
    const maxCol = model.getLineMaxColumn(line);
    let start = Math.min(Math.max(d.column, 1), maxCol);
    let end = start + 1;
    const word = model.getWordAtPosition({ lineNumber: line, column: start });
    if (word) { start = word.startColumn; end = word.endColumn; }
    if (start >= maxCol) { start = Math.max(1, maxCol - 1); end = maxCol; } // 行末（; の付け忘れなど）
    return { startLineNumber: line, startColumn: start, endLineNumber: line, endColumn: Math.max(end, start + 1) };
  }

  async function runCheck() {
    const source = editor.getValue();
    const model = editor.getModel();
    const seq = ++checkSeq;
    if (!source.trim()) { monaco.editor.setModelMarkers(model, "gcc", []); statusEl.textContent = ""; return; }
    statusEl.textContent = "チェック中…";
    let data;
    try {
      const res = await fetch("/api/syntax-check", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ language: languageSelect.value, source }),
      });
      data = await res.json();
    } catch (e) {
      statusEl.textContent = "";
      return;
    }
    if (seq !== checkSeq || editor.getValue() !== source) return; // 古い結果は捨てる
    if (data.status === "disabled") { checkDisabled = true; statusEl.textContent = ""; return; }
    if (data.status === "busy") { statusEl.textContent = ""; scheduleCheck(3000); return; }
    if (data.status !== "ok") { statusEl.textContent = ""; return; }
    const markers = data.diagnostics
      .filter((d) => d.severity !== "note")
      .map((d) => ({
        ...markerRange(model, d),
        severity: d.severity === "error" ? monaco.MarkerSeverity.Error : monaco.MarkerSeverity.Warning,
        message: d.message,
        source: "g++",
      }));
    monaco.editor.setModelMarkers(model, "gcc", markers);
    const errors = data.diagnostics.filter((d) => d.severity === "error").length;
    const warnings = data.diagnostics.filter((d) => d.severity === "warning").length;
    statusEl.textContent = errors ? `エラー ${errors} 件${warnings ? `・警告 ${warnings} 件` : ""}（赤波線にマウスを乗せると内容が出ます）`
      : warnings ? `警告 ${warnings} 件` : "✓ 文法エラーなし";
    statusEl.className = errors ? "small syntax-error" : "muted small";
  }

  // ---------- ファイルの読み込みと提出 ----------
  if (fileInput) {
    fileInput.addEventListener("change", async () => {
      const file = fileInput.files[0];
      if (!file) return;
      setSource(await file.text());
      fileInput.value = ""; // 読み込んだ内容はエディタから提出する
    });
  }
  form.addEventListener("submit", () => {
    if (editor) textarea.value = editor.getValue();
  });

  // ---------- コードテスト ----------
  const escapeHtml = (s) => s.replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
  const verdictTitles = { AC: "正解", WA: "不正解", RE: "実行時エラー", TLE: "実行時間超過", MLE: "メモリ超過", IE: "判定できませんでした", OK: "実行完了" };
  const busyButtons = form.querySelectorAll("[data-run-samples],[data-run-custom]");

  function verdictBadge(v) {
    return `<span class="verdict v-${v.toLowerCase()}" title="${verdictTitles[v] || v}">${v}</span>`;
  }

  async function runTest(stdin) {
    if (stdin !== null && customStdout) { customStdout.textContent = ""; customStatus.textContent = ""; } // 前の出力を残さない
    if (!getSource().trim()) { resultsEl.innerHTML = `<p class="flash flash-error">ソースコードが空です。</p>`; return; }
    busyButtons.forEach((b) => (b.disabled = true));
    resultsEl.innerHTML = `<p class="muted">実行中…（混雑時は順番待ちになります）</p>`;
    try {
      const res = await fetch("/api/test", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ problem_id: problemId(), language: languageSelect.value, source: getSource(), stdin }),
      });
      renderResults(await res.json());
    } catch (e) {
      resultsEl.innerHTML = `<p class="flash flash-error">通信に失敗しました。</p>`;
    } finally {
      busyButtons.forEach((b) => (b.disabled = false));
    }
  }

  // 実行時エラーの理由と標準エラー出力（どちらも無ければ何も出さない）
  function errorHtml(r) {
    return (r.reason ? `<p class="run-error">実行時エラー: ${escapeHtml(r.reason)}</p>` : "")
      + (r.stderr ? `<div class="test-io"><div><h4>標準エラー出力</h4><pre>${escapeHtml(r.stderr)}</pre></div></div>` : "");
  }

  function renderResults(data) {
    if (data.status !== "ok") {
      resultsEl.innerHTML = `<p class="flash flash-error">${escapeHtml(data.message || "実行できませんでした。")}</p>`;
      return;
    }
    if (!data.compile_ok) {
      resultsEl.innerHTML = `<div class="test-summary">${verdictBadge("CE")} コンパイルエラー</div>
        <pre class="compile-msg">${escapeHtml(data.compile_message)}</pre>`;
      return;
    }
    let results = data.results;
    let html = "";
    if (customStdout && results.length === 1 && results[0].expected === null && results[0].dialog === null) {
      const [r] = results;
      customStdout.textContent = r.output;
      customStatus.innerHTML = `${verdictBadge(r.verdict)} ${r.time_ms} ms · ${r.memory_kb} KB${r.output ? "" : "（出力なし）"}`;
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
    resultsEl.innerHTML = html;
  }

  form.querySelector("[data-run-samples]").addEventListener("click", () => runTest(null));
  form.querySelector("[data-toggle-custom]")?.addEventListener("click", () => {
    customBox.hidden = !customBox.hidden;
    if (!customBox.hidden) customStdin.focus();
  });
  form.querySelector("[data-run-custom]").addEventListener("click", () => runTest(customStdin.value));

  if (document.readyState === "complete") loadMonaco();
  else window.addEventListener("load", loadMonaco);
})();
