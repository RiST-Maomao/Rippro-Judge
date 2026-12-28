// 右下に出す通知。url を開くリンクと「閉じる」が付く
window.showToast = function (message, url, onClose) {
  document.querySelector(".toast")?.remove();
  const toast = document.createElement("div");
  toast.className = "toast";
  toast.setAttribute("role", "status");
  const link = document.createElement("a");
  link.href = url;
  link.textContent = "確認する";
  const close = document.createElement("button");
  close.type = "button";
  close.className = "link";
  close.textContent = "閉じる";
  close.addEventListener("click", () => { onClose?.(); toast.remove(); });
  toast.append(message, link, close);
  document.body.appendChild(toast);
};
