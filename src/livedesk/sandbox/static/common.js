// Test hook: simulate a cookie modal appearing over the page (stale-click scenario).
window.__openModal = function (label) {
  const m = document.createElement("div");
  m.id = "modal"; m.setAttribute("role", "dialog"); m.setAttribute("aria-label", "Cookie notice");
  m.innerHTML = "<p style='padding:20px'>Cookie notice</p>";
  const b = document.createElement("button");
  b.id = "modal-accept"; b.textContent = label || "Accept cookies";
  b.onclick = () => m.remove();
  m.appendChild(b);
  document.body.appendChild(m);
};
