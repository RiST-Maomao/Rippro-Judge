// コードエディタ（Monaco）と、構文チェック（赤波線）。提出フォーム（editor.js）と、ひな形の設定（account.js）で使う
(function () {
  const MONACO_BASE = "https://cdn.jsdelivr.net/npm/monaco-editor@0.52.2/min";
  const theme = () => (document.documentElement.dataset.theme === "dark" ? "vs-dark" : "vs");
  let loading = null;
  let checkDisabled = false; // サーバーの設定で構文チェックが止められている

  // Monaco の AMD ローダーは KaTeX など他のスクリプトの読み込みを妨げるため、ページの読み込み後に読む
  function loadMonaco() {
    return (loading ??= new Promise((resolve, reject) => {
      const start = () => {
        const s = document.createElement("script");
        s.src = MONACO_BASE + "/vs/loader.js";
        s.onerror = reject;
        s.onload = () => {
          require.config({ paths: { vs: MONACO_BASE + "/vs" } });
          // CDN 上のワーカーを読むためのおまじない（同一オリジン制限の回避）
          window.MonacoEnvironment = {
            getWorkerUrl: () =>
              "data:text/javascript;charset=utf-8," +
              encodeURIComponent(`self.MonacoEnvironment={baseUrl:'${MONACO_BASE}/'};importScripts('${MONACO_BASE}/vs/base/worker/workerMain.js');`),
          };
          require(["vs/editor/editor.main"], () => {
            document.addEventListener("themechange", () => monaco.editor.setTheme(theme()));
            resolve();
          }, reject);
        };
        document.head.appendChild(s);
      };
      if (document.readyState === "complete") start();
      else window.addEventListener("load", start);
    }));
  }

  // textarea をエディタに置き換える（Monaco を読み込めなければ textarea のまま使う）。
  //   language: 選んでいる言語の <option>（value と data-monaco・data-syntax を使う）を返す関数
  //   onChange: 内容が変わるたびに呼ぶ関数
  window.createCodeEditor = function ({ textarea, status, language, onChange = () => {} }) {
    let editor = null;
    const get = () => (editor ? editor.getValue({ lineEnding: "\n", preserveBOM: false }) : textarea.value);
    // 中身を入れ替える（Ctrl+Z で元に戻せる）
    function set(text) {
      if (editor) {
        editor.pushUndoStop();
        editor.executeEdits("set", [{ range: editor.getModel().getFullModelRange(), text }]);
        editor.pushUndoStop();
      } else { textarea.value = text; onChange(); }
    }
    textarea.addEventListener("input", onChange);
    textarea.form.addEventListener("submit", () => { textarea.value = get(); });

    loadMonaco().then(() => {
      const holder = document.createElement("div");
      holder.className = "code-editor";
      textarea.insertAdjacentElement("afterend", holder);
      textarea.hidden = true;
      editor = monaco.editor.create(holder, {
        value: textarea.value,
        language: language().dataset.monaco || "plaintext",
        theme: theme(),
        fontSize: 14,
        minimap: { enabled: false },
        automaticLayout: true,
        scrollBeyondLastLine: false,
        tabSize: 4,
        insertSpaces: true,
        renderWhitespace: "none",
      });
      editor.onDidChangeModelContent(() => {
        onChange();
        scheduleCheck();
      });
      scheduleCheck(0);
    }, () => { /* 読み込み失敗時は textarea のまま */ });

    // ---------- 構文チェック（サーバーで g++ -fsyntax-only などを実行して赤波線を引く） ----------
    let timer = null;
    let seq = 0;
    let errors = 0; // 今のコードの文法エラーの数。調べ終わるまでは null

    function scheduleCheck(delay = 1200) {
      clearTimeout(timer);
      timer = null;
      const checkable = editor && !checkDisabled && language().dataset.syntax; // 構文チェックの無い言語もある
      errors = checkable ? null : 0;
      if (checkable) timer = setTimeout(runCheck, delay);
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

    function finish(count, message = "") { // チェックを終える（調べられなかったときは 0 件とみなす）
      errors = count;
      status.textContent = message;
      status.className = count ? "small syntax-error" : "muted small";
    }

    async function runCheck() {
      timer = null;
      const source = editor.getValue();
      const model = editor.getModel();
      const mine = ++seq;
      if (!source.trim()) { monaco.editor.setModelMarkers(model, "gcc", []); finish(0); return; }
      status.textContent = "チェック中…";
      let data;
      try {
        const res = await fetch("/api/syntax-check", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ language: language().value, source }),
        });
        data = await res.json();
      } catch (e) {
        data = { status: "error" };
      }
      if (mine !== seq || editor.getValue() !== source) return; // 古い結果は捨てる
      if (data.status === "busy") { status.textContent = ""; scheduleCheck(3000); return; }
      if (data.status === "disabled") checkDisabled = true;
      if (data.status !== "ok") { finish(0); return; }
      const markers = data.diagnostics
        .filter((d) => d.severity !== "note")
        .map((d) => ({
          ...markerRange(model, d),
          severity: d.severity === "error" ? monaco.MarkerSeverity.Error : monaco.MarkerSeverity.Warning,
          message: d.message,
          source: "g++",
        }));
      monaco.editor.setModelMarkers(model, "gcc", markers);
      const count = data.diagnostics.filter((d) => d.severity === "error").length;
      const warnings = data.diagnostics.filter((d) => d.severity === "warning").length;
      finish(count, count ? `エラー ${count} 件${warnings ? `・警告 ${warnings} 件` : ""}（赤波線にマウスを乗せると内容が出ます）`
        : warnings ? `警告 ${warnings} 件` : "✓ 文法エラーなし");
    }

    return {
      get,
      set,
      // 別のコードに切り替える（言語が変わっていてもよい。Ctrl+Z で前のコードには戻らない）
      show(text) {
        seq++; // 切り替える前のコードのチェック結果は使わない
        if (editor) {
          monaco.editor.setModelLanguage(editor.getModel(), language().dataset.monaco || "plaintext");
          monaco.editor.setModelMarkers(editor.getModel(), "gcc", []);
          editor.setValue(text);
        } else set(text);
        status.textContent = "";
        scheduleCheck(0);
      },
      // 今のコードの文法エラーの数を返す。調べ終わっていなければ deadline（ミリ秒の時刻）まで待ち、間に合わなければ 0 とみなす
      async countErrors(deadline) {
        if (timer) scheduleCheck(0);
        while (errors === null && Date.now() < deadline) await new Promise((r) => setTimeout(r, 100));
        return errors || 0;
      },
    };
  };
})();
