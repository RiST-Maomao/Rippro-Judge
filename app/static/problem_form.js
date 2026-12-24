// 問題の作成・編集画面: 表示の切り替え、プレビュー、本文の入力補助、画像とサンプルの追加、保存、AC チェック
(function () {
  const form = document.getElementById("problem-form");
  if (!form) return;
  const isNew = "new" in form.dataset;
  const sendAll = "sendAll" in form.dataset;

  // ---------- 変更の検出 ----------
  const fields = () => [...form.elements].filter((el) => el.name && el.type !== "submit");
  const isChanged = (el) => {
    if (el.type === "file") return el.files.length > 0;
    if (el.type === "checkbox" || el.type === "radio") return el.checked !== el.defaultChecked;
    if (el.type === "select-one") return !el.selectedOptions[0].defaultSelected;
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
  const editor = document.getElementById("problem-editor"); // data-view が今の表示（editor / both / preview）
  const preview = document.getElementById("preview");
  const previewPane = preview.closest(".preview-pane");
  const previewStatus = document.getElementById("preview-status");
  const assetBase = form.dataset.assetBase;
  let previewTimer = null;
  let previewRequest = null;

  function schedulePreview(delay) {
    clearTimeout(previewTimer);
    if (editor.dataset.view === "editor") return; // 見えていない間は更新しない（表示するときに更新する）
    previewTimer = setTimeout(updatePreview, delay);
  }

  async function updatePreview() {
    previewRequest?.abort();
    previewRequest = new AbortController();
    const data = new FormData(form);
    for (const name of ["images", "testcases", "checker_source", "solution_source"]) data.delete(name);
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
    if (resizing) { schedulePreview(300); return; } // ドラッグしている画像を入れ替えない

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
        (img.closest(".resizable") ?? img).replaceWith(note);
      });
    }
    const wasOpen = [...preview.querySelectorAll("details")].map((d) => d.open);
    template.content.querySelectorAll("details").forEach((d, i) => { d.open = wasOpen[i] ?? false; });
    const next = document.createElement("div");
    next.append(template.content);
    next.querySelectorAll(".statement").forEach((el) => renderMath(el));
    preview.replaceChildren(...next.childNodes);
    addResizeHandles();
    if (document.activeElement.matches("#problem-form textarea")) showInPreview(document.activeElement);
  }

  // 入力欄に対応するプレビューの項目
  function sectionOf(field) {
    const card = field.closest(".sample-card");
    const cards = [...form.querySelectorAll(".sample-card:not(:has([name=delete_case]:checked, [name=unmake_sample]:checked))")];
    const section = card ? `sample-${cards.indexOf(card) + 1}` : field.dataset.section;
    return section && preview.querySelector(`[data-section="${section}"]`);
  }

  // 入力中の欄に対応する場所が見えるように、並べて表示しているプレビューをスクロールする
  function showInPreview(field) {
    const el = sectionOf(field);
    if (!el) return;
    // 欄の中のカーソルの位置から、項目のどのあたりを書いているかを見積もる
    // （サンプルは上から入力・出力・説明の順に並んでいる）
    const part = ["input", "output", "note"].indexOf(field.name.split("-")[2]);
    const ratio = part >= 0 ? part / 2 : field.selectionStart / (field.value.length || 1);
    const pane = previewPane.getBoundingClientRect();
    const box = el.getBoundingClientRect();
    const y = box.top + box.height * ratio;
    if (y < pane.top + 48 || y > pane.bottom - 24) {
      previewPane.scrollBy({ top: y - (pane.top + pane.bottom) / 2, behavior: "smooth" });
    }
  }

  // ---------- 画像の大きさ（プレビューの画像の右端をドラッグすると、本文の「=400x」を書き換える） ----------
  const IMAGE_SYNTAX = /!\[([^[\]]*)\]\(([^\s()]+)(?: +=(\d{1,4})x)?\)/g; // 説明、ファイル名、幅（px）
  let resizing = false;

  function addResizeHandles() {
    for (const field of form.querySelectorAll("[data-markdown]")) {
      const images = [...sectionOf(field)?.querySelectorAll("img") ?? []];
      // 数が合わないとき（コードの中に画像の書き方があるなど）は、どれを書き換えればよいか分からないので付けない
      if (images.length !== [...field.value.matchAll(IMAGE_SYNTAX)].length) continue;
      images.forEach((img, index) => addResizeHandle(img, (width) => setImageWidth(field, index, width)));
    }
  }

  function addResizeHandle(img, onResize) {
    const box = document.createElement("span");
    const handle = document.createElement("span");
    box.className = "resizable";
    handle.className = "resize-handle";
    handle.title = "ドラッグして大きさを変える";
    img.draggable = false; // 端をつかみ損ねたときに、画像そのもののドラッグが始まらないように
    img.replaceWith(box);
    box.append(img, handle);

    handle.addEventListener("pointerdown", (down) => {
      if (down.button !== 0) return;
      down.preventDefault();
      handle.setPointerCapture(down.pointerId);
      resizing = true;
      const startWidth = img.width;
      let width = null;
      const onMove = (e) => {
        // 画像は中央にあって左右に広がるので、動かした距離の 2 倍だけ幅を変える
        img.width = Math.max(40, Math.round((startWidth + 2 * (e.clientX - down.clientX)) / 10) * 10);
        width = img.width; // 実際に表示された幅（本文の幅より大きくはならない）
        box.dataset.width = `${width} px`;
      };
      handle.addEventListener("pointermove", onMove);
      handle.addEventListener("lostpointercapture", () => {
        handle.removeEventListener("pointermove", onMove);
        delete box.dataset.width;
        if (width && width !== startWidth) onResize(width);
        resizing = false;
      }, { once: true });
    });
  }

  function setImageWidth(field, index, width) {
    const image = [...field.value.matchAll(IMAGE_SYNTAX)][index];
    if (!image) return;
    const scroll = scrollY;
    field.setSelectionRange(image.index, image.index + image[0].length);
    insertText(field, `![${image[1]}](${image[2]} =${width}x)`);
    field.blur();
    scrollTo(0, scroll); // 書き換えた欄へスクロールした分を戻す
  }

  // ---------- 表示の切り替え（編集・両方・プレビュー） ----------
  const viewButtons = [...document.querySelectorAll("#view-switch button")];
  const narrow = matchMedia("(max-width: 1100px)"); // 横に並べられないので、「両方」の代わりに編集だけを表示する
  let chosenView = editor.dataset.view;
  let lastField = null; // 最後に使っていた入力欄
  let editorScroll = 0; // プレビューだけの表示に切り替えたときの、編集画面のスクロール位置

  async function showView(name) {
    chosenView = name;
    const before = editor.dataset.view;
    const after = name === "both" && narrow.matches ? "editor" : name;
    // 切り替えても見ている場所がずれないよう、画面の上の方に見えている入力欄を覚えておく
    const pane = form.getBoundingClientRect();
    const seen = document.elementFromPoint(pane.left + 40, 120);
    const top = seen?.getBoundingClientRect().top;
    if (before !== "preview") editorScroll = scrollY;

    editor.dataset.view = after;
    viewButtons.forEach((button) => button.setAttribute("aria-pressed", button.value === after));
    if (before === "preview") scrollTo(0, editorScroll);
    else if (after !== "preview" && seen) scrollBy(0, seen.getBoundingClientRect().top - top);
    if (after === "editor" || after === before) return;
    await updatePreview();
    if (after === "preview") (lastField && sectionOf(lastField) || editor).scrollIntoView();
  }

  viewButtons.forEach((button) => button.addEventListener("click", () => {
    showView(button.value);
    localStorage.setItem("rippro-editor-view", button.value);
  }));
  narrow.addEventListener("change", () => showView(chosenView));
  // プレビューだけを表示しているときに、編集画面の項目へのリンクを押した
  editor.addEventListener("click", (e) => {
    if (editor.dataset.view === "preview" && e.target.closest("a[href^='#']")) showView("both");
  });

  // ---------- 本文の入力補助 ----------
  let target = form.elements["statement"]; // 最後に使っていた本文の欄
  form.addEventListener("focusin", (e) => {
    lastField = e.target;
    if (e.target.matches("[data-markdown]")) target = e.target;
    if (e.target.matches("textarea") && !resizing) showInPreview(e.target);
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
  const INSERT_WIDTH = 400; // 大きい画像は、まずこの幅（px）で本文に入れる

  // 選んだファイルを input に入れ直す（選び直しても前に選んだ画像が消えないように）
  function syncImageInput() {
    const transfer = new DataTransfer();
    for (const { file } of newImages.values()) transfer.items.add(file);
    imageInput.files = transfer.files;
    onEdit(0);
  }

  async function addImages(files, { insert = false, keepBoth = false } = {}) {
    const errors = [];
    const added = [];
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
      added.push(figure);
    }
    showMessages(errors);
    syncImageInput();
    if (insert) for (const figure of added) await insertImage(figure);
  }

  function cancelImage(name) {
    const image = newImages.get(name);
    if (!image) return;
    URL.revokeObjectURL(image.url);
    image.figure.remove();
    newImages.delete(name);
  }

  async function insertImage(figure) {
    const name = figure.dataset.image;
    const img = figure.querySelector("img");
    await img.decode().catch(() => {}); // 大きさが分かるまで待つ
    const size = img.naturalWidth > INSERT_WIDTH ? ` =${INSERT_WIDTH}x` : "";
    surround(`![${name.replace(/\.[^.]*$/, "")}](${name}${size})`, "", "", true);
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
    const figure = e.target.closest("[data-image]");
    if (e.target.matches("[data-insert-image]")) insertImage(figure);
    if (e.target.matches("[data-cancel-image]")) { cancelImage(figure.dataset.image); syncImageInput(); }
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
  const submitButtons = [...form.elements].filter((el) => el.type === "submit"); // 保存、保存してACチェック
  const SAVED_KEY = "rippro-problem-saved"; // 保存後に開き直した画面で使う { messages, scroll }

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

  async function save(check) {
    const body = changedData();
    if (check) body.append("check", "1");
    const res = await fetch(form.action, { method: "POST", body, headers: { Accept: "application/json" } });
    if (res.redirected) throw new Error("ログインが切れています。別のタブで管理者としてログインしてから、もう一度押してください。");
    const result = await res.json().catch(() => ({}));
    if (!res.ok) throw new Error(result.messages?.[0][1] ?? `保存できませんでした（${result.detail ?? res.status}）。`);
    return result;
  }

  form.addEventListener("submit", async (e) => {
    e.preventDefault();
    if (saving) return;
    const check = e.submitter?.name === "check";
    if (!sendAll && !check && !hasChanges()) { showMessages([["info", "変更はありません。"]]); return; }
    const cases = new Set([...form.querySelectorAll("[name=delete_case]:checked")].map((el) => el.value)).size;
    const images = form.querySelectorAll("[name=delete_image]:checked").length;
    const deleting = [cases && `テストケース ${cases} 件`, images && `画像 ${images} 件`].filter(Boolean).join("と");
    if (deleting && !confirm(`${deleting}を削除して保存します。よろしいですか？`)) return;

    saving = true;
    submitButtons.forEach((button) => { button.disabled = true; });
    showMessages([]);
    statusEl.textContent = form.elements["judge_mode"].value === "special" ? "保存中…（判定プログラムの確認に少し時間がかかります）" : "保存中…";
    try {
      const result = await save(check);
      sessionStorage.setItem(SAVED_KEY, JSON.stringify({ messages: result.messages, scroll: isNew ? 0 : scrollY }));
      if (isNew) location.replace(result.url); // 「戻る」で作成画面に戻って二重に作らないように
      else location.reload();
    } catch (err) {
      saving = false;
      submitButtons.forEach((button) => { button.disabled = false; });
      onEdit();
      showMessages([["error", err instanceof TypeError ? "通信に失敗しました。入力した内容は残っているので、もう一度押してください。" : err.message]]);
    }
  });

  // AC チェックには模範解答が要る（空なら、ブラウザがその欄に移動して知らせる）
  submitButtons.forEach((button) => button.addEventListener("click", () => {
    form.elements["solution_source"].required = button.name === "check";
  }));

  // 隠れている欄の値が不正だと、ブラウザは理由を表示できず、何も起きないように見える。見えるようにしておく
  form.addEventListener("invalid", (e) => {
    if (editor.dataset.view === "preview") showView("both");
    const box = e.target.closest("[data-mode]");
    if (box) box.hidden = false;
  }, true);

  document.addEventListener("keydown", (e) => {
    if ((e.ctrlKey || e.metaKey) && e.key === "s") { e.preventDefault(); submitButtons[0].click(); }
  });
  // 書きかけのときに、1 行の欄の Enter で保存されないようにする
  form.addEventListener("keydown", (e) => {
    if (e.key === "Enter" && e.target.matches("input:not([type=file])")) e.preventDefault();
  });
  window.addEventListener("beforeunload", (e) => { if (!saving && hasChanges()) e.preventDefault(); });

  // ---------- AC チェック（サーバーで実行している間、結果が出るまで読み直す） ----------
  async function waitForCheck(delay = 700) {
    const current = document.getElementById("check-result");
    if (!("pending" in current.dataset)) return;
    await new Promise((resolve) => setTimeout(resolve, delay));
    const res = await fetch(form.dataset.checkUrl).catch(() => null); // 通信に失敗したら、また後で読み直す
    if (res?.redirected) return; // ログインが切れた
    if (res?.ok) {
      const template = document.createElement("template");
      template.innerHTML = await res.text();
      const next = template.content.getElementById("check-result");
      document.getElementById("check-badge").replaceChildren(next.querySelector(".badge").cloneNode(true));
      current.replaceWith(next);
    }
    waitForCheck(Math.min(delay * 1.5, 3000));
  }

  const saved = JSON.parse(sessionStorage.getItem(SAVED_KEY));
  sessionStorage.removeItem(SAVED_KEY);
  if (saved) showMessages(saved.messages);
  // 編集画面の項目へのリンク（#solution など）で開かれたら、その項目が見える表示にする
  const linked = saved ? null : document.getElementById(location.hash.slice(1));
  showView(linked && chosenView === "preview" ? "both" : chosenView);
  linked?.scrollIntoView();
  if (editor.dataset.view !== "editor") {
    updatePreview().then(() => {
      // 編集画面のスクロール位置はブラウザが保つが、プレビューだけの表示では、ここまで高さが無くて戻せない
      if (saved && editor.dataset.view === "preview") scrollTo(0, saved.scroll);
    });
  }
  waitForCheck();
})();
