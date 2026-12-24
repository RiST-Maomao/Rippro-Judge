// 問題の作成・編集画面: プレビュー、本文の入力補助、画像とサンプルの追加、保存
(function () {
  const form = document.getElementById("problem-form");
  if (!form) return;
  const isNew = "new" in form.dataset;
  const sendAll = "sendAll" in form.dataset;

  // ---------- 変更の検出 ----------
  const fields = () => [...form.elements].filter((el) => el.name);
  const isChanged = (el) => {
    if (el.type === "file") return el.files.length > 0;
    if (el.type === "checkbox" || el.type === "radio") return el.checked !== el.defaultChecked;
    return el.value !== el.defaultValue;
  };
  const hasChanges = () => fields().some(isChanged);

  const statusEl = document.getElementById("save-status");
  let saving = false;

  // 入力欄や一覧が変わったら呼ぶ
  function onEdit(previewDelay = 300) {
    if (!saving) statusEl.textContent = hasChanges() ? "未保存の変更があります" : "";
    schedulePreview(previewDelay);
  }

  // ---------- プレビュー（サーバーで問題ページと同じように描画する） ----------
  const preview = document.getElementById("preview");
  const previewPane = preview.closest(".preview-pane");
  const previewStatus = document.getElementById("preview-status");
  const assetBase = form.dataset.assetBase;
  let previewTimer = null;
  let previewRequest = null;

  function schedulePreview(delay) {
    clearTimeout(previewTimer);
    previewTimer = setTimeout(updatePreview, delay);
  }

  async function updatePreview() {
    previewRequest?.abort();
    previewRequest = new AbortController();
    const data = new FormData(form);
    for (const name of ["images", "testcases", "checker_source"]) data.delete(name);
    let html;
    try {
      const res = await fetch(form.dataset.previewUrl, { method: "POST", body: data, signal: previewRequest.signal });
      if (!res.ok || res.redirected) throw new Error(res.status);
      html = await res.text();
    } catch (e) {
      if (e.name !== "AbortError") previewStatus.textContent = "更新できませんでした";
      return;
    }
    previewStatus.textContent = "";

    const template = document.createElement("template"); // この中の画像はまだ読み込まれない
    template.innerHTML = html;
    for (const img of template.content.querySelectorAll("img")) {
      const src = img.getAttribute("src");
      const name = src.startsWith(assetBase) ? decodeURIComponent(src.slice(assetBase.length)) : null;
      if (newImages.has(name)) img.src = newImages.get(name).url; // 保存前の画像は手元のファイルを出す
      img.loading = "eager";
      img.addEventListener("error", () => {
        const note = document.createElement("span");
        note.className = "flash flash-warn";
        note.textContent = `画像「${name ?? src}」が見つかりません`;
        img.replaceWith(note);
      });
    }
    const wasOpen = [...preview.querySelectorAll("details")].map((d) => d.open);
    template.content.querySelectorAll("details").forEach((d, i) => { d.open = wasOpen[i] ?? false; });
    const next = document.createElement("div");
    next.append(template.content);
    next.querySelectorAll(".statement").forEach((el) => renderMath(el));
    preview.replaceChildren(...next.childNodes);
    if (document.activeElement.matches("#problem-form textarea")) showInPreview(document.activeElement);
  }

  // 入力中の欄に対応する場所が見えるように、プレビューをスクロールする
  function showInPreview(field) {
    const card = field.closest(".sample-card");
    const cards = [...form.querySelectorAll(".sample-card:not(:has([name=delete_case]:checked, [name=unmake_sample]:checked))")];
    const section = card ? `sample-${cards.indexOf(card) + 1}` : field.dataset.section;
    const el = section && preview.querySelector(`[data-section="${section}"]`);
    if (!el) return;
    // 欄の中のカーソルの位置から、項目のどのあたりを書いているかを見積もる（サンプルの説明は一番下にある）
    const ratio = card ? Number(field.name.endsWith("-note")) : field.selectionStart / (field.value.length || 1);
    const pane = previewPane.getBoundingClientRect();
    const box = el.getBoundingClientRect();
    const y = box.top + box.height * ratio;
    if (y < pane.top + 48 || y > pane.bottom - 24) {
      previewPane.scrollBy({ top: y - (pane.top + pane.bottom) / 2, behavior: "smooth" });
    }
  }

  // 画面が狭いときは、編集とプレビューを切り替えて表示する
  const editor = document.getElementById("problem-editor");
  const tabs = [...editor.querySelectorAll("[data-show]")];
  function showTab(name) {
    editor.classList.toggle("show-preview", name === "preview");
    tabs.forEach((tab) => tab.classList.toggle("btn-ghost", tab.dataset.show !== name));
  }
  tabs.forEach((tab) => tab.addEventListener("click", () => showTab(tab.dataset.show)));

  // ---------- 本文の入力補助 ----------
  let target = form.elements["statement"]; // 最後に使っていた本文の欄
  form.addEventListener("focusin", (e) => {
    if (e.target.matches("[data-markdown]")) target = e.target;
    if (e.target.matches("textarea")) showInPreview(e.target);
  });

  // execCommand で入れると、Ctrl+Z で元に戻せる
  function insertText(el, text) {
    el.focus();
    if (document.execCommand("insertText", false, text)) return;
    el.setRangeText(text, el.selectionStart, el.selectionEnd, "end");
    el.dispatchEvent(new Event("input", { bubbles: true }));
  }

  // 選択範囲（無ければ仮の文字）を before と after で挟み、挟んだ部分を選択しておく
  function surround(before, body, after, ownLine = false) {
    if (!target.isConnected) target = form.elements["statement"]; // 取り消したサンプルの説明欄だった
    const el = target;
    const start = el.selectionStart;
    if (ownLine) { // 前後の文とは別の行にして、上に空行を入れる（箇条書きの続きなら入れない）
      const above = el.value.slice(0, start);
      const gap = before === "- " && /(^|\n)- .*\n?$/.test(above) ? "\n" : "\n\n";
      if (above && !above.endsWith(gap)) before = (above.endsWith("\n") ? "\n" : gap) + before;
      if (!el.value.slice(el.selectionEnd).startsWith("\n")) after += "\n";
    }
    insertText(el, before + body + after);
    el.setSelectionRange(start + before.length, start + before.length + body.length);
  }

  const TOOLS = {
    bold: (text) => surround("**", text || "太字", "**"),
    code: (text) => surround("`", text || "abc", "`"),
    math: (text) => surround("$", text || "N", "$"),
    list: (text) => surround("- ", (text || "項目").replaceAll("\n", "\n- "), "", true),
    block: (text) => surround("```\n", text || "$N$", "\n```", true),
    details: (text) => surround(":::details ", "タイトル", `\n${text || "ここに説明を書きます。"}\n:::`, true),
    image: () => { insertPicked = true; imageInput.click(); },
  };
  form.querySelectorAll("[data-tool]").forEach((button) => button.addEventListener("click", () => {
    TOOLS[button.dataset.tool](target.value.slice(target.selectionStart, target.selectionEnd));
  }));
  form.querySelectorAll("[data-use-example]").forEach((button) => button.addEventListener("click", () => {
    const el = document.getElementById(button.dataset.useExample);
    insertText(el, el.placeholder);
  }));

  // ---------- 画像 ----------
  const imageInput = form.elements["images"];
  const imageList = document.getElementById("image-list");
  const imageTemplate = document.getElementById("image-template");
  const newImages = new Map(); // まだ保存していない画像: ファイル名 → { file, url, figure }
  const savedImages = new Set([...imageList.querySelectorAll("[data-image]")].map((el) => el.dataset.image));
  let insertPicked = false; // 「画像」ボタンから選んだときは本文にも入れる

  // 選んだファイルを input に入れ直す（選び直しても前に選んだ画像が消えないように）
  function syncImageInput() {
    const transfer = new DataTransfer();
    for (const { file } of newImages.values()) transfer.items.add(file);
    imageInput.files = transfer.files;
    onEdit(0);
  }

  function addImages(files, { insert = false, keepBoth = false } = {}) {
    const errors = [];
    for (const file of files) {
      if (!imageInput.accept.split(",").includes(file.type)) {
        errors.push(["error", `${file.name}: PNG / JPEG / GIF / WebP の画像のみ追加できます。`]);
        continue;
      }
      if (file.size > Number(form.dataset.maxImageBytes)) {
        errors.push(["error", `${file.name}: 2MB を超えるため追加できません。`]);
        continue;
      }
      // Markdown や URL で特別な意味を持つ文字を除く
      let name = file.name.replace(/[\s()<>[\]\\"#?%]+/g, "_").replace(/^\.+/, "");
      if (keepBoth) { // 貼り付けた画像は毎回 image.png になるので、番号を付けて区別する
        const [, base, ext] = name.match(/^(.*?)(\.[^.]*)?$/);
        for (let n = 2; newImages.has(name) || savedImages.has(name); n++) name = `${base}-${n}${ext ?? ""}`;
      }
      cancelImage(name);
      const url = URL.createObjectURL(file);
      const figure = imageTemplate.content.firstElementChild.cloneNode(true);
      figure.dataset.image = name;
      figure.querySelector("img").src = url;
      figure.querySelector("code").textContent = name;
      imageList.append(figure);
      newImages.set(name, { file: new File([file], name, { type: file.type }), url, figure });
      if (insert) insertImage(name);
    }
    showMessages(errors);
    syncImageInput();
  }

  function cancelImage(name) {
    const image = newImages.get(name);
    if (!image) return;
    URL.revokeObjectURL(image.url);
    image.figure.remove();
    newImages.delete(name);
  }

  function insertImage(name) {
    surround(`![${name.replace(/\.[^.]*$/, "")}](${name})`, "", "", true);
  }

  imageInput.addEventListener("change", () => {
    addImages([...imageInput.files], { insert: insertPicked });
    insertPicked = false;
  });
  imageInput.addEventListener("cancel", () => { insertPicked = false; });

  form.addEventListener("paste", (e) => {
    const files = [...e.clipboardData.files];
    // 表計算ソフトなどは文字と画像の両方をコピーするので、文字があれば文字を貼り付ける
    if (!files.length || !e.target.matches("[data-markdown]") || e.clipboardData.types.includes("text/plain")) return;
    e.preventDefault();
    addImages(files, { insert: true, keepBoth: true });
  });

  // 画像は画面のどこに落としても追加する（ファイル選択欄に落としたものはブラウザに任せる）
  const isFileDrop = (e) => e.dataTransfer.types.includes("Files") && !e.target.matches?.("input[type=file]");
  form.addEventListener("dragover", (e) => { if (isFileDrop(e)) e.preventDefault(); });
  form.addEventListener("drop", (e) => {
    if (!isFileDrop(e)) return;
    e.preventDefault();
    const onText = Boolean(e.target.matches?.("[data-markdown]"));
    if (onText) target = e.target;
    addImages([...e.dataTransfer.files], { insert: onText });
  });

  // ---------- サンプル・テストケース ----------
  const sampleList = document.getElementById("sample-list");
  const sampleTemplate = document.getElementById("sample-template");
  let sampleCount = 0;

  function addSample() {
    sampleCount += 1;
    sampleList.insertAdjacentHTML("beforeend", sampleTemplate.innerHTML.replaceAll("__N__", sampleCount));
    return sampleList.lastElementChild;
  }
  if (!sampleList.childElementCount) addSample();
  document.getElementById("add-sample").addEventListener("click", () => addSample().querySelector("textarea").focus());

  form.addEventListener("click", (e) => {
    const image = e.target.closest("[data-image]")?.dataset.image;
    if (e.target.matches("[data-insert-image]")) insertImage(image);
    if (e.target.matches("[data-cancel-image]")) { cancelImage(image); syncImageInput(); }
    if (e.target.matches("[data-cancel-sample]")) { e.target.closest(".sample-card").remove(); onEdit(0); }
  });

  form.addEventListener("change", (e) => {
    const el = e.target;
    if (el.dataset.checkAll) {
      form.querySelectorAll(`[name="${el.dataset.checkAll}"]`).forEach((box) => { box.checked = el.checked; });
    } else if (el.name === "delete_case") { // サンプルの「削除」はテストケースの表にもあるので揃える
      form.querySelectorAll(`[name=delete_case][value="${el.value}"]`).forEach((box) => { box.checked = el.checked; });
    }
    onEdit(0);
  });
  form.addEventListener("input", () => onEdit());

  // 選んだ判定方法の設定欄だけを表示する
  function updateJudgeMode() {
    const mode = form.elements["judge_mode"].value;
    form.querySelectorAll("[data-mode]").forEach((el) => { el.hidden = el.dataset.mode !== mode; });
  }
  form.querySelectorAll("[name=judge_mode]").forEach((el) => el.addEventListener("change", updateJudgeMode));
  updateJudgeMode();

  // ---------- 保存 ----------
  const messagesEl = document.getElementById("messages");
  const submitButton = form.querySelector("[type=submit]");
  const MESSAGES_KEY = "rippro-problem-messages"; // 保存後に開き直した画面で表示するメッセージ

  // 成功は保存ボタンの横に短く、それ以外（エラーや警告）はボタンの上に閉じるまで表示する
  function showMessages(messages) {
    const done = messages.filter(([category]) => category === "success").map(([, text]) => text);
    if (done.length) statusEl.textContent = "✓ " + done.join(" ");
    messagesEl.replaceChildren(...messages.filter(([category]) => category !== "success").map(([category, text]) => {
      const el = document.createElement("div");
      el.className = `flash flash-${category}`;
      const body = document.createElement("span");
      body.textContent = text;
      const close = document.createElement("button");
      close.type = "button";
      close.className = "link";
      close.textContent = "×";
      close.setAttribute("aria-label", "閉じる");
      close.addEventListener("click", () => el.remove());
      el.append(body, close);
      return el;
    }));
  }

  // 編集では変更した欄だけを送る（その間に他の人が直した欄を、古い内容で上書きしないように）
  function changedData() {
    const skipped = sendAll ? [] : fields().filter((el) => !isChanged(el));
    skipped.forEach((el) => { el.disabled = true; });
    const data = new FormData(form);
    skipped.forEach((el) => { el.disabled = false; });
    return data;
  }

  async function save() {
    const res = await fetch(form.action, {
      method: "POST", body: changedData(), headers: { Accept: "application/json" },
    });
    if (res.redirected) throw new Error("ログインが切れています。別のタブで管理者としてログインしてから、もう一度押してください。");
    const result = await res.json().catch(() => ({}));
    if (!res.ok) throw new Error(result.messages?.[0][1] ?? `保存できませんでした（${result.detail ?? res.status}）。`);
    return result;
  }

  form.addEventListener("submit", async (e) => {
    e.preventDefault();
    if (saving) return;
    if (!sendAll && !hasChanges()) { showMessages([["info", "変更はありません。"]]); return; }
    const cases = new Set([...form.querySelectorAll("[name=delete_case]:checked")].map((el) => el.value)).size;
    const images = form.querySelectorAll("[name=delete_image]:checked").length;
    const deleting = [cases && `テストケース ${cases} 件`, images && `画像 ${images} 件`].filter(Boolean).join("と");
    if (deleting && !confirm(`${deleting}を削除して保存します。よろしいですか？`)) return;

    saving = true;
    submitButton.disabled = true;
    showMessages([]);
    statusEl.textContent = form.elements["judge_mode"].value === "special" ? "保存中…（判定プログラムの確認に少し時間がかかります）" : "保存中…";
    try {
      const result = await save();
      sessionStorage.setItem(MESSAGES_KEY, JSON.stringify(result.messages));
      if (isNew) location.replace(result.url); // 「戻る」で作成画面に戻って二重に作らないように
      else location.reload(); // スクロール位置はブラウザが保つ
    } catch (err) {
      saving = false;
      submitButton.disabled = false;
      onEdit();
      showMessages([["error", err instanceof TypeError ? "通信に失敗しました。入力した内容は残っているので、もう一度押してください。" : err.message]]);
    }
  });

  // 隠れている欄の値が不正だと、ブラウザは理由を表示できず、何も起きないように見える。見えるようにしておく
  form.addEventListener("invalid", (e) => {
    showTab("editor");
    const box = e.target.closest("[data-mode]");
    if (box) box.hidden = false;
  }, true);

  document.addEventListener("keydown", (e) => {
    if ((e.ctrlKey || e.metaKey) && e.key === "s") { e.preventDefault(); form.requestSubmit(); }
  });
  // 書きかけのときに、1 行の欄の Enter で保存されないようにする
  form.addEventListener("keydown", (e) => {
    if (e.key === "Enter" && e.target.matches("input:not([type=file])")) e.preventDefault();
  });
  window.addEventListener("beforeunload", (e) => { if (!saving && hasChanges()) e.preventDefault(); });

  const messages = sessionStorage.getItem(MESSAGES_KEY);
  if (messages) {
    sessionStorage.removeItem(MESSAGES_KEY);
    showMessages(JSON.parse(messages));
  }
  schedulePreview(0);
})();
