// 問題の作成・編集画面: 表示の切り替え、プレビュー、本文の入力補助、画像・サンプル・テストケースの追加、
// コピーした問題の貼り付け、保存、AC チェック
(function () {
  const form = document.getElementById("problem-form");
  if (!form) return;
  const isNew = "new" in form.dataset;
  const sendAll = "sendAll" in form.dataset;

  // ---------- 変更の検出 ----------
  const fields = () => [...form.elements].filter((el) => el.name && el.type !== "submit");
  const isChanged = (el) => {
    // 新しいケースのテスト名は自動で付くので、テスト名のほかに何も書いていないサンプルは、まだ無いものとして扱う
    const added = el.name.endsWith("-name") && el.closest("[data-new]");
    if (added) return added.matches(".case-card") || hasContent(added);
    if (el.type === "file") return el.files.length > 0;
    if (el.type === "checkbox" || el.type === "radio") return el.checked !== el.defaultChecked;
    if (el.type === "select-one") return !el.selectedOptions[0].defaultSelected;
    return el.value !== el.defaultValue;
  };
  const hasChanges = () => fields().some(isChanged);
  // 新しいケースのカードに、テスト名のほかに何か入っているか
  const hasContent = (card) => [...card.querySelectorAll("textarea, [type=file]")].some(isChanged);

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

  // 問題ページに出ない欄（コードなどは大きいことがあるので、プレビューのたびに送らない）
  const HIDDEN_FIELDS = ["images", "checker_source", "interactor_source", "solution_source", "generator_source", "editorial"];

  async function updatePreview() {
    previewRequest?.abort();
    previewRequest = new AbortController();
    const data = new FormData(form);
    // 問題ページに出ないものは送らない（テストケースは、サンプルにするものだけを送る）
    const madeSamples = new Set([...form.querySelectorAll("[name=make_sample]:checked")].map((el) => el.value));
    for (const name of new Set(data.keys())) {
      const [kind, id] = name.split("-");
      if (HIDDEN_FIELDS.includes(name) || (kind === "case" && !madeSamples.has(id))) data.delete(name);
    }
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

  // 問題ページに出るサンプルのカード（テスト名の順）
  function shownSamples() {
    const cards = form.querySelectorAll(".sample-card, .case-card:has([name=make_sample]:checked)");
    return [...cards]
      .filter((card) => !card.querySelector("[name=delete_case]:checked, [name=unmake_sample]:checked"))
      .filter((card) => !("new" in card.dataset) || isChanged(nameOf(card)))
      .sort((a, b) => compareNames(nameOf(a).value, nameOf(b).value));
  }

  // 入力欄に対応するプレビューの項目
  function sectionOf(field) {
    const card = field.closest(".sample-card, .case-card");
    const section = card ? `sample-${shownSamples().indexOf(card) + 1}` : field.dataset.section;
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
    if (!target.isConnected) target = form.elements["statement"]; // 削除したサンプルの説明欄だった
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

  // カーソルのすぐ前の文字に、添字（_）や指数（^）を付けられるか（同じものが 2 つ付くと、数式のエラーになる）
  function canAttach(before, script) {
    const scripts = before.match(/(?:[_^](?:\{[^{}]*\}|\w))*$/)[0];
    return /[\w)}\]|]$/.test(before) && !scripts.includes(script);
  }

  // 数式の部品を入れる。カーソルが数式の中に無ければ $ で囲む（続けて押せるように、カーソルは $ の内側に置く）
  function insertMath({ tex, body, base }) {
    const before = target.value.slice(0, target.selectionStart);
    const selected = target.value.slice(target.selectionStart, target.selectionEnd);
    const inMath = /\$\$[^$]*$|\$[^$\n]*$/.test(before.replace(/\$\$[^$]*\$\$|\$[^$\n]+\$/g, "")); // 閉じていない $ がある
    let [left, right = ""] = tex.split("▢");
    const attached = base && inMath && !selected && canAttach(before, tex[0]);
    if (base) left = (attached ? "" : selected || base) + left; // 添字と指数
    else if (tex.includes("▢")) body = selected || body;
    else if (selected) left = `${selected} ${left}`; // ≤ などの記号は、選択した文字の後ろに入れる
    if (inMath && !attached && /[^\s$({]$/.test(before)) left = " " + left;
    surround(inMath ? left : "$" + left, body, inMath ? right : right + "$");
  }
  form.querySelectorAll("[data-tex]").forEach((button) => button.addEventListener("click", () => insertMath(button.dataset)));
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

  async function addImages(files, { insert = false, keepBoth = false, keepNames = false } = {}) {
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
      let name = keepNames ? file.name : file.name.replace(/[\s()<>[\]\\"#?%]+/g, "_").replace(/^\.+/, "");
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
    if (e.target.matches(".case-field textarea")) { pasteLargeText(e); return; }
    const files = [...e.clipboardData.files];
    // 表計算ソフトなどは文字と画像の両方をコピーするので、文字があれば文字を貼り付ける
    if (!files.length || !e.target.matches("[data-markdown]") || e.clipboardData.types.includes("text/plain")) return;
    e.preventDefault();
    addImages(files, { insert: true, keepBoth: true });
  });

  // 落としたファイルは、入力・出力の欄の上ならその中身に、サンプルやテストケースの節ならまとめて追加し、
  // それ以外では画像にする（ファイル選択欄に落としたものはブラウザに任せる）
  const isFileDrop = (e) => e.dataTransfer.types.includes("Files") && !e.target.matches?.("input[type=file]");
  form.addEventListener("dragover", (e) => { if (isFileDrop(e)) e.preventDefault(); });
  form.addEventListener("drop", async (e) => {
    if (!isFileDrop(e)) return;
    e.preventDefault();
    const files = [...e.dataTransfer.files];
    const el = e.target.closest ? e.target : e.target.parentElement; // Firefox では文字そのものになることがある
    const onText = el.matches("[data-markdown]");
    const field = el.closest(".case-field");
    if (field && files.length === 1) {
      setFile(field, files[0]);
      onEdit(0);
    } else if (!onText && el.closest("#samples, #testcases")) {
      const entries = [...e.dataTransfer.items].map((item) => item.webkitGetAsEntry()).filter(Boolean);
      const dropped = entries.length ? await readEntries(entries) : files.map((file) => [file.name, file]);
      addCaseFiles(dropped, { asSamples: Boolean(el.closest("#samples")) });
    } else {
      if (onText) target = el;
      addImages(files, { insert: onText });
    }
  });

  // ---------- サンプル・テストケース（どちらも 1 件が 1 枚のカード） ----------
  const caseLists = {
    sample: { list: document.getElementById("sample-list"), template: document.getElementById("sample-template") },
    case: { list: document.getElementById("case-list"), template: document.getElementById("case-template") },
  };
  const FILE_HEAD_BYTES = 1000; // 選んだファイルは、先頭のこれだけを読んで表示する
  const MAX_TYPED_CHARS = 100_000; // 保存した後に欄で直せる大きさ（web.py の EDITABLE_CASE_BYTES）と同じくらい
  const PASTED_NAME = "貼り付けた内容";
  const nameOf = (card) => card.querySelector("[name$='-name']");
  const allCards = () => [...form.querySelectorAll(".sample-card, .case-card")];
  let newCards = 0;

  // サーバーの natural_key と同じ順（数字は数として比べる）
  function compareNames(a, b) {
    const [x, y] = [a, b].map((name) => name.split(/(\d+)/).map((part, i) => (i % 2 ? Number(part) : part)));
    const i = x.findIndex((part, n) => part !== y[n]);
    return i < 0 ? x.length - y.length : y[i] === undefined || x[i] > y[i] ? 1 : -1;
  }

  // 次に付けるテスト名。サンプルは sample1 から、テストケースは handmade_0 から
  function nextName(kind) {
    const [prefix, first] = kind === "sample" ? ["sample", 1] : ["handmade_", 0];
    const numbers = allCards().map((card) => nameOf(card).value)
      .filter((name) => name.startsWith(prefix) && /^\d+$/.test(name.slice(prefix.length)))
      .map((name) => Number(name.slice(prefix.length)) + 1);
    return prefix + Math.max(first, ...numbers);
  }

  function addCard(kind, name = nextName(kind)) {
    const { list, template } = caseLists[kind];
    newCards += 1;
    list.insertAdjacentHTML("beforeend", template.innerHTML.replaceAll("__N__", newCards));
    const card = list.lastElementChild;
    nameOf(card).value = name;
    describeCard(card);
    return card;
  }

  const formatSize = (n) => (n < 1024 ? `${n} B` : n < 1024 ** 2 ? `${(n / 1024).toFixed(1)} KB` : `${(n / 1024 ** 2).toFixed(1)} MB`);

  // 今の入力・出力の大きさ（何も無ければ 0）
  function contentSize(card, kind) {
    const field = card.querySelector(`[data-kind=${kind}]`);
    const file = field?.querySelector("[type=file]").files[0];
    const text = field?.querySelector("textarea");
    return file ? file.size || 1 : text ? new Blob([text.value]).size : Number(card.dataset[`${kind}Size`] ?? 0);
  }

  const isSpecial = () => form.elements["judge_mode"].value === "special";
  const isInteractive = () => form.elements["judge_mode"].value === "interactive";
  const willBeDeleted = (card) => Boolean(card.querySelector("[name=delete_case]:checked"));
  // 特別ジャッジでは、サンプル以外のケースの出力を使わない
  const ignoresOutput = (card) => isSpecial() && card.matches(".case-card:not(:has([name=make_sample]:checked))");
  // 出力が無くてもよいか（インタラクティブでは、サンプルの出力も省略できる）
  const canOmitOutput = (card) => isInteractive() || ignoresOutput(card);

  // テストケースのカードに、入力と出力の大きさを出す（閉じたままでも、出力の入れ忘れに気付けるように）
  function describeCard(card) {
    const button = card.querySelector("[data-toggle-case]");
    if (!button) return;
    const [input, output] = ["input", "output"].map((kind) => contentSize(card, kind));
    const optional = canOmitOutput(card);
    button.textContent = `入力 ${input ? formatSize(input) : "なし"}`
      + (output ? `・出力 ${formatSize(output)}${ignoresOutput(card) ? "（使用しません）" : ""}` : optional ? "" : "・出力 なし");
    button.classList.toggle("danger", !output && !optional);
  }

  // 登録済みのテストケースの中身は大きいことがあるので、使うときに読み込む。読み込めたら true
  async function loadCard(card) {
    const body = card.querySelector(".case-body");
    if (!body || body.childElementCount) return true; // サンプルと新しいケースには、最初から欄がある
    card.loading ??= (async () => {
      const res = await fetch(form.dataset.caseUrl + card.dataset.case).catch(() => null);
      card.loading = null;
      if (res?.ok && !res.redirected) body.innerHTML = await res.text();
      else showMessages([["error", `${nameOf(card).value}.txt を読み込めませんでした。`]]);
    })();
    await card.loading;
    return body.childElementCount > 0;
  }

  async function openCard(card, open = true) {
    if (open && !await loadCard(card)) return;
    card.querySelector(".case-body").hidden = !open;
    card.querySelector("[data-toggle-case]").setAttribute("aria-expanded", open);
  }

  // 入力・出力の欄に、選んだファイルを表示する（選んでいなければ、書く欄に戻す）
  async function showFile(field) {
    const file = field.querySelector("[type=file]").files[0];
    const box = field.querySelector(".case-file");
    const text = field.querySelector("textarea");
    field.querySelector(".case-content").hidden = Boolean(file);
    box.hidden = !file;
    if (text) text.disabled = Boolean(file); // ファイルと両方は送らない
    if (!file) return;
    const isLong = file.size > FILE_HEAD_BYTES;
    box.querySelector("code").textContent = file.name;
    box.querySelector(".muted").textContent = `（${formatSize(file.size)}${isLong ? "、先頭だけ表示" : ""}）`;
    const head = await file.slice(0, FILE_HEAD_BYTES).text();
    box.querySelector("pre").textContent = isLong ? head + "\n…" : head;
  }

  function setFile(field, file) {
    const transfer = new DataTransfer();
    transfer.items.add(file);
    field.querySelector("[type=file]").files = transfer.files;
    showFile(field);
    describeCard(field.closest(".sample-card, .case-card"));
  }

  // 2×10^5 個の整数などを欄に入れると、1 文字打つたびに固まる。大きい貼り付けは、ファイルを選んだときと同じ扱いにする
  function pasteLargeText(e) {
    const { value, selectionStart, selectionEnd } = e.target;
    const text = value.slice(0, selectionStart) + e.clipboardData.getData("text/plain") + value.slice(selectionEnd);
    if (text.length <= MAX_TYPED_CHARS) return;
    e.preventDefault();
    setFile(e.target.closest(".case-field"), new File([text], PASTED_NAME));
    onEdit(0);
  }

  if (!caseLists.sample.list.childElementCount) addCard("sample");
  document.getElementById("add-sample").addEventListener("click", () => addCard("sample").querySelector("textarea").focus());
  document.getElementById("add-case").addEventListener("click", async () => {
    const card = addCard("case");
    await openCard(card);
    card.querySelector("textarea").focus();
    onEdit();
  });

  const confirmRemoval = (what) => confirm(`${what} を削除します。まだ保存していないので、元に戻せません。よろしいですか？`);

  form.addEventListener("click", (e) => {
    const figure = e.target.closest("[data-image]");
    const card = e.target.closest(".sample-card, .case-card");
    if (e.target.matches("[data-insert-image]")) insertImage(figure);
    if (e.target.matches("[data-cancel-image]") && confirmRemoval(`画像 ${figure.dataset.image}`)) {
      cancelImage(figure.dataset.image);
      syncImageInput();
    }
    if (e.target.matches("[data-cancel-case]")) {
      const kind = card.matches(".sample-card") ? "サンプル" : "テストケース";
      if (hasContent(card) && !confirmRemoval(`${kind} ${nameOf(card).value}.txt`)) return;
      card.remove();
      onEdit(0);
    }
    if (e.target.matches("[data-toggle-case]")) openCard(card, e.target.getAttribute("aria-expanded") !== "true");
    if (e.target.matches("[data-cancel-file]")) {
      const field = e.target.closest(".case-field");
      const input = field.querySelector("[type=file]");
      if (input.files[0].name === PASTED_NAME && !confirmRemoval(PASTED_NAME)) return; // ファイルと違って、選び直せない
      input.value = "";
      showFile(field);
      describeCard(card);
      onEdit(0);
    }
  });

  form.addEventListener("change", (e) => {
    const el = e.target;
    if (el.closest("#delete-all-cases")) {
      caseLists.case.list.querySelectorAll("[name=delete_case]").forEach((box) => { box.checked = el.checked; });
    }
    if (el.type === "file" && el.closest(".case-field")) showFile(el.closest(".case-field"));
    if (el.name === "judge_mode") allCards().forEach(describeCard);
    else if (el.closest(".case-card")) describeCard(el.closest(".case-card"));
    onEdit(0);
  });
  form.addEventListener("input", (e) => {
    if (e.target.matches(".case-card textarea")) describeCard(e.target.closest(".case-card"));
    onEdit();
  });
  allCards().forEach(describeCard);

  // ---------- テストケースをファイルからまとめて追加 ----------
  // ファイルの名前から [input か output, テスト名] を決める。どちらか分からなければ [null, テスト名]
  function classify(path) {
    const [base, folder = ""] = path.split(/[\\/]/).reverse();
    const stem = base.replace(/(.)\.[^.]*$/, "$1");
    const found = base.match(/^(?<name>.+)\.(?<kind>in|out|ans|diff|a)$/i) // 1.in と 1.out（Rime では 1.diff、Polygon では 1.a）
      ?? stem.match(/^(?<kind>in|out)(put|[_-]?(?=\d))[_-]?(?<name>.+)$/i) // input1.txt、in_1.txt
      ?? stem.match(/^(?<name>.+)[._-](?<kind>in|out)(put)?$/i) // 1_in.txt
      ?? folder.match(/(^|[_-])(?<kind>in|out)(puts?)?$/i); // in/1.txt、test_in/1.txt
    if (!found) return [null, stem];
    return [found.groups.kind.toLowerCase() === "in" ? "input" : "output", found.groups.name ?? stem];
  }

  // 落としたファイルとフォルダの中身を [パス, ファイル] の配列にする
  async function readEntries(entries) {
    const files = await Promise.all(entries.map(async (entry) => {
      if (entry.isFile) return [[entry.fullPath, await new Promise((resolve, reject) => entry.file(resolve, reject))]];
      const reader = entry.createReader();
      const children = [];
      for (let batch; batch?.length !== 0; children.push(...batch)) { // 一度に全部は返ってこないことがある
        batch = await new Promise((resolve, reject) => reader.readEntries(resolve, reject));
      }
      return readEntries(children);
    }));
    return files.flat();
  }

  function decodePath(bytes) {
    try {
      return new TextDecoder("utf-8", { fatal: true }).decode(bytes);
    } catch { // 日本語の Windows で作った zip
      return new TextDecoder("shift_jis").decode(bytes);
    }
  }

  // zip の中のファイルを [パス, ファイル] の配列にする
  async function unzip(zip) {
    const bytes = new Uint8Array(await zip.arrayBuffer());
    const view = new DataView(bytes.buffer);
    const u16 = (at) => view.getUint16(at, true);
    const u32 = (at) => view.getUint32(at, true);
    let end = bytes.length - 22; // 末尾にある目次の情報（後ろにコメントが付くことがある）
    while (end >= 0 && u32(end) !== 0x06054b50) end -= 1;
    if (end < 0) throw new Error("zip として読めません");
    const files = [];
    for (let at = u32(end + 16), rest = u16(end + 10); rest > 0; rest -= 1) {
      const [flags, method, size, nameSize, start] = [u16(at + 8), u16(at + 10), u32(at + 20), u16(at + 28), u32(at + 42)];
      const path = decodePath(bytes.subarray(at + 46, at + 46 + nameSize));
      at += 46 + nameSize + u16(at + 30) + u16(at + 32);
      if (path.endsWith("/")) continue;
      if (flags & 1 || (method !== 0 && method !== 8)) throw new Error("暗号化や特殊な圧縮がされています");
      const dataStart = start + 30 + u16(start + 26) + u16(start + 28);
      let data = new Blob([bytes.subarray(dataStart, dataStart + size)]);
      if (method === 8) data = await new Response(data.stream().pipeThrough(new DecompressionStream("deflate-raw"))).blob();
      files.push([path, new File([data], path)]);
    }
    return files;
  }

  // メッセージに出すテスト名（多ければ途中まで）
  const listNames = (names) => names.slice(0, 5).join("、") + (names.length > 5 ? ` ほか ${names.length - 5} 件` : "");

  // 入力と出力のうち、has だけがあって lacks が無いケースのテスト名
  function halfFilled(has, lacks) {
    return allCards()
      .filter((card) => !willBeDeleted(card) && contentSize(card, has) && !contentSize(card, lacks))
      .filter((card) => lacks !== "output" || !canOmitOutput(card))
      .map((card) => `${nameOf(card).value}.txt`);
  }

  // files は [パス, ファイル] の配列。kind は、名前から入力か出力か分からないファイルをどちらにするか
  // （省くと入力。ただし、入力だけがあるケースなら出力。in フォルダの中身、out フォルダの中身、と順に落とせるように）
  async function addCaseFiles(files, { kind = "unknown", asSamples = false } = {}) {
    const messages = [];
    const repeated = [];
    const cases = new Map(); // テスト名 → { input, output, unknown }
    for (const [filePath, file] of files) {
      let entries = [[filePath, file]];
      if (/\.zip$/i.test(file.name)) {
        try {
          entries = await unzip(file);
        } catch (e) {
          messages.push(["error", `${file.name}: 読み込めませんでした（${e.message}）。`]);
          continue;
        }
      }
      for (const [path, entry] of entries) {
        if (/(^|[\\/])(\.|__MACOSX[\\/])/.test(path)) continue; // .DS_Store など
        const [found, name] = classify(path);
        const contents = cases.get(name) ?? {};
        if (contents[found ?? kind]) repeated.push(path);
        else cases.set(name, { ...contents, [found ?? kind]: entry });
      }
    }

    // 削除するケースと同じ名前なら、差し替えではなく新しいケースにする（差し替えると一緒に消えてしまう）
    const cards = new Map(allCards().filter((card) => !willBeDeleted(card)).map((card) => [nameOf(card).value, card]));
    const loaded = await Promise.all([...cases.keys()].map((name) => !cards.has(name) || loadCard(cards.get(name))));
    if (loaded.includes(false)) return; // 理由は loadCard が表示した
    const count = { added: 0, replaced: 0, input: 0, output: 0 };
    for (const name of [...cases.keys()].sort(compareNames)) {
      const card = cards.get(name) ?? addCard(asSamples || /sample/i.test(name) ? "sample" : "case", name);
      const { unknown, ...contents } = cases.get(name);
      if (unknown) {
        const has = (side) => contents[side] || contentSize(card, side);
        const side = !isSpecial() && !isInteractive() && has("input") && !has("output") ? "output" : "input";
        if (contents[side]) {
          repeated.push(unknown.name);
        } else {
          contents[side] = unknown;
          count[side] += 1;
        }
      }
      count[cards.has(name) ? "replaced" : "added"] += 1;
      for (const [side, file] of Object.entries(contents)) setFile(card.querySelector(`[data-kind=${side}]`), file);
    }

    if (repeated.length) {
      messages.push(["warn", `同じケースの同じ欄に入るファイルがほかにあるので、読み込みませんでした（${listNames(repeated)}）。`]);
    }
    if (cases.size) {
      const missing = [["出力", halfFilled("input", "output")], ["入力", halfFilled("output", "input")]];
      messages.push(["info", [
        `ファイルを読み込みました（新しいケース ${count.added} 件、すでにあるケース ${count.replaced} 件）。まだ保存していません。`,
        count.input && `名前から入力か出力か分からない ${count.input} 件は、入力にしました。`,
        count.output && `名前から入力か出力か分からない ${count.output} 件は、入力だけがあったケースの出力にしました。`,
        ...missing.map(([title, names]) => names.length
          && `${title}が無いケースが ${names.length} 件あります（${listNames(names)}）。「${title}ファイルをまとめて追加」で、同じ名前のファイルを選んでください。`),
      ].filter(Boolean).join("\n")]);
    }
    onEdit(0);
    showMessages(messages);
  }

  form.querySelectorAll("[data-case-files]").forEach((input) => input.addEventListener("change", () => {
    addCaseFiles([...input.files].map((file) => [file.name, file]), { kind: input.dataset.caseFiles });
    input.value = ""; // 同じファイルをもう一度選べるように
  }));

  // 選んだ判定方法の設定欄だけを表示する
  function updateJudgeMode() {
    const mode = form.elements["judge_mode"].value;
    form.querySelectorAll("[data-mode]").forEach((el) => { el.hidden = !el.dataset.mode.split(" ").includes(mode); });
  }
  form.querySelectorAll("[name=judge_mode]").forEach((el) => el.addEventListener("change", updateJudgeMode));
  updateJudgeMode();

  // ---------- 問題の貼り付け（「問題をコピー」で作った JSON を、作成画面の各欄に入れる。中身は app/export.py） ----------
  const isProblem = (text) => /^\s*\{\s*"format":\s*"rippro-judge-problem"/.test(text);
  const decodeBase64 = (text) => Uint8Array.from(atob(text), (c) => c.charCodeAt(0));

  function fillCase(card, { input = "", output = "", note = "" }) {
    for (const [kind, content] of [["input", input], ["output", output]]) {
      const field = card.querySelector(`[data-kind=${kind}]`);
      if (typeof content === "string" && content.length <= MAX_TYPED_CHARS) field.querySelector("textarea").value = content;
      else setFile(field, new File([content.base64 ? decodeBase64(content.base64) : content], PASTED_NAME));
    }
    if (card.matches(".sample-card")) card.querySelector("[name$='-note']").value = note;
    describeCard(card);
  }

  async function fillProblem(text) {
    let problem = null;
    try {
      problem = isProblem(text) && JSON.parse(text);
    } catch { /* 途中で切れているなど */ }
    if (!problem) {
      showMessages([["error", "問題として読み込めませんでした。編集画面の「問題をコピー」か「JSON をダウンロード」で作ったものを使ってください。"]]);
      return;
    }
    const hasInput = fields().some((el) => el.name !== "label" && isChanged(el));
    if (hasInput && !confirm("入力した内容は、読み込む問題に置き換わります。よろしいですか？")) return;

    const { images = [], testcases = [], ...values } = problem;
    for (const [name, value] of Object.entries(values)) {
      if (form.elements[name]) form.elements[name].value = value;
    }
    updateJudgeMode();
    const messages = [];
    const language = form.elements["solution_language"];
    if (language.selectedIndex < 0) { // 選択肢に無い
      const name = values.solution_language;
      language.add(new Option(`${name}（このサーバーでは使えません）`, name, false, true));
      messages.push(["warn", `模範解答の言語（${name}）は、このサーバーでは使えません。作成する前に、ほかの言語を選んでください。`]);
    }

    allCards().forEach((card) => card.remove());
    for (const testcase of testcases) fillCase(addCard(testcase.is_sample ? "sample" : "case", testcase.name), testcase);
    if (!caseLists.sample.list.childElementCount) addCard("sample");
    [...newImages.keys()].forEach(cancelImage);
    await addImages(images.map(({ name, type, base64 }) => new File([decodeBase64(base64)], name, { type })), { keepNames: true });

    const samples = testcases.filter((testcase) => testcase.is_sample).length;
    showMessages([["info", `「${values.title}」を読み込みました（サンプル ${samples} 件、テストケース ${testcases.length - samples} 件、画像 ${images.length} 枚）。`
      + "まだ保存していません。問題記号などを確かめて、「作成」を押してください。"], ...messages]);
  }

  // 作成画面では、どの欄にカーソルがあっても（無くても）Ctrl+V で貼り付けられる
  document.addEventListener("paste", (e) => {
    const text = e.clipboardData.getData("text/plain");
    if (!isProblem(text)) return;
    e.preventDefault();
    e.stopPropagation();
    if (isNew) fillProblem(text);
    else showMessages([["info", "コピーした問題は、コンテストの管理画面の「問題を追加」で開く画面に貼り付けてください。"]]);
  }, true);

  if (isNew) {
    document.getElementById("paste-problem").addEventListener("click", async () => {
      const text = await navigator.clipboard?.readText().catch(() => null) ?? null; // 許可されていないと読み取れない
      if (text !== null) fillProblem(text);
      else showMessages([["info", "ブラウザがクリップボードの読み取りを許可していません。この画面で Ctrl+V を押すと貼り付けられます。"]]);
    });
    const opened = document.getElementById("open-problem");
    opened.addEventListener("change", async () => {
      await fillProblem(await opened.files[0].text());
      opened.value = ""; // 同じファイルをもう一度選べるように
    });
  }

  // コピーとダウンロードは、サーバーに保存してあるものを使う
  document.addEventListener("click", (e) => {
    if (e.target.closest("[data-saved-only]") && hasChanges()) {
      showMessages([["warn", "保存していない変更は、コピーやダウンロードに入りません。"]]);
    }
  });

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
    const skipped = fields().filter((el) => !el.disabled && !isChanged(el) && (!sendAll || el.type === "file"));
    skipped.forEach((el) => { el.disabled = true; });
    const data = new FormData(form);
    skipped.forEach((el) => { el.disabled = false; });
    return data;
  }

  // 特別ジャッジで使わない出力があるテストケースの数。保存のたびに確認しなくて済むように、
  // 特別ジャッジに変えたときは全部、それ以外では出力を変えたものだけを数える
  function unusedOutputs() {
    const switched = !form.querySelector("[name=judge_mode][value=special]").defaultChecked;
    return [...caseLists.case.list.children].filter((card) => (
      ignoresOutput(card) && !willBeDeleted(card) && contentSize(card, "output")
      && (switched || [...card.querySelectorAll("[data-kind=output] [name]")].some(isChanged))
    )).length;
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
    const cases = form.querySelectorAll("[name=delete_case]:checked").length;
    const images = form.querySelectorAll("[name=delete_image]:checked").length;
    const deleting = [cases && `テストケース ${cases} 件`, images && `画像 ${images} 件`].filter(Boolean).join("と");
    if (deleting && !confirm(`${deleting}を削除して保存します。よろしいですか？`)) return;
    const unused = unusedOutputs();
    if (unused && !confirm(`テストケース ${unused} 件に出力ファイルがありますが、特別ジャッジでは使用されません（消えずに残ります）。このまま保存してよいですか？`)) return;

    saving = true;
    submitButtons.forEach((button) => { button.disabled = true; });
    showMessages([]);
    const compiles = (isSpecial() || isInteractive()) && !check;
    statusEl.textContent = compiles ? "保存中…（判定プログラムの確認に少し時間がかかります）" : "保存中…";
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
