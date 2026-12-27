"use strict";
document.documentElement.classList.add("js");
const all = (selector, root = document) => [...root.querySelectorAll(selector)];
const nl = n => String(Math.round(n * 100) / 100).replace(".", ",");

/* Confirmation, copy buttons and countdown */
document.addEventListener("submit", event => {
  const question = event.target.dataset.confirm || event.submitter?.dataset.confirmButton;
  if (question && !confirm(question)) event.preventDefault();
});
document.addEventListener("click", async event => {
  const button = event.target.closest("[data-copy]");
  if (!button) return;
  const label = button.textContent;
  try { await navigator.clipboard.writeText(button.dataset.copy); button.textContent = "Gekopieerd"; }
  catch { prompt("Kopieer deze tekst:", button.dataset.copy); }
  if (button.closest("#tabel")) button.blur(); // the table does not refresh while something in it has the focus
  setTimeout(() => { button.textContent = label; }, 1500);
});
function clocks() {
  for (const clock of all("[data-deadline]")) {
    const end = new Date(clock.dataset.deadline), minutes = Math.ceil((end - Date.now()) / 60000), hours = Math.floor(minutes / 60);
    const at = end.toLocaleTimeString("nl-NL", { hour: "2-digit", minute: "2-digit", timeZone: "Europe/Amsterdam" });
    clock.textContent = minutes > 2880 ? "" : minutes <= 0 ? `De tijd is om (${at})` : `Nog ${hours ? `${hours} uur en ` : ""}${minutes % 60} min tot ${at}`;
    clock.classList.toggle("late", minutes <= 30);
  }
}
clocks(); setInterval(clocks, 15000);

/* Overview: refresh the table and press k to jump to the pair number */
const table = document.getElementById("tabel");
if (table) {
  let failed = false;
  setInterval(async () => {
    if (document.hidden || table.contains(document.activeElement)) return;
    try {
      const reply = await fetch(table.dataset.refresh, { headers: { "x-partial": "1" } });
      if (reply.status === 401) { location.href = "/login"; return; }
      if (!reply.ok) throw new Error();
      const html = await reply.text();
      if (table.contains(document.activeElement)) return;
      table.innerHTML = html; failed = false;
    } catch {
      if (!failed) table.insertAdjacentHTML("afterbegin", '<p class="notice fout">Geen verbinding met Blogboek. Dit overzicht is niet actueel.</p>');
      failed = true;
    }
  }, 5000);
  document.addEventListener("keydown", event => {
    if (event.key === "k" && !event.ctrlKey && !event.metaKey && !/INPUT|TEXTAREA|SELECT/.test(event.target.tagName)) {
      event.preventDefault(); document.querySelector('[data-key="k"]').focus();
    }
  });
}

/* Small screens: switch between blog and score */
const columns = document.querySelector(".columns");
if (columns) {
  const show = view => {
    columns.classList.toggle("show-blog", view === "blog"); columns.classList.toggle("show-score", view === "score");
    all("[data-view]").forEach(b => b.setAttribute("aria-pressed", b.dataset.view === view));
  };
  all("[data-view]").forEach(b => b.addEventListener("click", () => show(b.dataset.view)));
  show("blog");

  /* Jump to a quote in the blog */
  const plain = text => text.normalize("NFKC").toLowerCase().replace(/[\u2018\u2019\u201a\u201b`\u00b4]/g, "'").replace(/[\u201c\u201d\u201e\u00ab\u00bb]/g, '"').replace(/[\u2013\u2014\u2011]/g, "-").replace(/\s+/g, " ");
  const find = quote => {
    const wanted = plain(quote.replaceAll("\u2026", "...").split("...").sort((a, b) => b.length - a.length)[0]).trim();
    for (const post of all(".blog .post:not(.old)")) {
      const walker = document.createTreeWalker(post, NodeFilter.SHOW_TEXT);
      let text = "", spots = [];
      for (let node; (node = walker.nextNode());) {
        for (let i = 0; i < node.length; i++) {
          let c = plain(node.data[i]);
          if (c === " " && (text === "" || text.endsWith(" "))) continue;
          for (const one of c) { text += one; spots.push([node, i]); }
        }
        if (text && !text.endsWith(" ") && !node.nextSibling && !/^(B|I|EM|STRONG|SPAN|A|U)$/.test(node.parentNode.tagName)) { text += " "; spots.push([node, node.length - 1]); }
      }
      const at = text.indexOf(wanted);
      if (at < 0) continue;
      const range = document.createRange();
      range.setStart(...spots[at]);
      const [last, offset] = spots[at + wanted.length - 1];
      range.setEnd(last, Math.min(last.length, offset + 1));
      return range;
    }
    return null;
  };
  columns.addEventListener("click", event => {
    const button = event.target.closest("[data-quote]");
    if (!button) return;
    const range = find(button.dataset.quote);
    if (!range) return;
    show("blog");
    const whole = range.startContainer.parentElement.closest("details.whole");
    if (whole) whole.open = true;
    if (window.Highlight) CSS.highlights.set("citaat", new Highlight(range));
    const spot = range.startContainer.parentElement;
    spot.scrollIntoView({ block: "center", behavior: "smooth" });
    getSelection().removeAllRanges(); if (!window.Highlight) getSelection().addRange(range);
  });
}

/* Judging */
const form = document.getElementById("score");
if (form) {
  let dirty = false, busy = false;
  const fields = all(".criterion", form);
  const number = field => { const v = field.querySelector("[data-value]").value; return v === "" ? null : Number(v); };
  const computed = field => {
    const max = Number(field.dataset.max), boxes = all("[data-check]", field), on = boxes.filter(b => b.checked);
    if (field.dataset.kind === "onderdelen") return on.reduce((sum, b) => sum + Number(b.closest("[data-points]").dataset.points), 0);
    if (field.dataset.kind === "per_post") return Math.min(max, Math.floor(max * on.length / boxes.length * 2 + 0.5) / 2);
    const level = field.querySelector("[data-level]:checked");
    return level ? Number(level.dataset.level) : null;
  };
  const update = () => {
    let total = 0, any = false;
    for (const field of fields) {
      const points = number(field), sum = computed(field), low = field.dataset.low, reason = field.querySelector(".reason");
      if (!("item" in field.dataset) && points !== null) { total += points; any = true; }
      const outside = low !== undefined && (points < Number(low) || points > Number(field.dataset.high));
      const need = points !== null && (outside || (sum !== null && field.dataset.kind !== "vrij" && points !== sum));
      if (reason) reason.hidden = !need && !reason.querySelector("input").value;
      all("[data-tile]", field).forEach(b => b.classList.toggle("on", Number(b.dataset.tile) === points));
      all(".strip li", field).forEach(li => {
        const boxes = all("[data-check]", li), on = boxes.filter(b => b.checked).length;
        li.classList.toggle("all", on === boxes.length); li.classList.toggle("some", on > 0 && on < boxes.length);
      });
    }
    document.getElementById("total").textContent = any ? nl(total) : "";
  };
  form.addEventListener("change", event => {
    const field = event.target.closest(".criterion");
    if (field && !event.target.matches("[data-value], [data-reason]")) field.querySelector("[data-value]").value = computed(field) ?? "";
    if (event.target.matches("[data-value]") && field.dataset.kind === "niveaus") all("[data-level]", field).forEach(r => { r.checked = Number(r.dataset.level) === number(field); });
    update();
  });
  form.addEventListener("input", () => { dirty = true; update(); });
  form.addEventListener("click", event => {
    const tile = event.target.closest("[data-tile]");
    if (tile) { tile.closest(".criterion").querySelector("[data-value]").value = tile.dataset.tile; dirty = true; update(); }
    const button = event.target.closest("[data-save]");
    if (button) save(button.dataset.save);
  });
  form.addEventListener("submit", event => event.preventDefault());
  const message = (element, text) => { if (element) { element.textContent = text || ""; element.hidden = !text; } };

  async function save(kind) {
    if (busy || !form.querySelector("[data-save]")) return;
    const top = document.getElementById("formerror"), scores = {};
    for (const field of fields) {
      const checks = {}, level = field.querySelector("[data-level]:checked");
      all("[data-check]", field).forEach(b => { checks[b.dataset.check] = b.checked; });
      if (level) checks.level = Number(level.dataset.level);
      // What the judge changed on this page. The rest is still a proposal of the AI, until somebody confirms.
      const changed = all("[data-check]", field).filter(b => b.checked !== b.defaultChecked).map(b => b.dataset.check);
      if (all("[data-level]", field).some(r => r.checked !== r.defaultChecked)) changed.push("level");
      scores[field.dataset.key] = { value: number(field), checks, changed, reason: field.querySelector("[data-reason]")?.value || "" };
      field.classList.remove("wrong"); message(field.querySelector("[data-error]"));
    }
    message(top); message(form.querySelector("[data-remark-error]"));
    busy = true; all("[data-save]", form).forEach(b => { b.disabled = true; });
    try {
      const reply = await fetch(form.dataset.url, {
        method: "POST", headers: { "content-type": "application/json", accept: "application/json", "x-csrf": form.dataset.csrf },
        body: JSON.stringify({ version: Number(form.dataset.version), snapshot: form.dataset.snapshot ? Number(form.dataset.snapshot) : null, scores,
          remark: form.querySelector("[data-remark]").value, confirm: kind !== "draft", next: kind === "next" }) });
      const answer = await reply.json().catch(() => ({ message: "Blogboek gaf een onverwacht antwoord. Probeer het opnieuw." }));
      if (reply.ok) {
        dirty = false;
        if (answer.url) { location.href = answer.url; return; }
        location.reload(); return;
      }
      message(top, answer.message);
      let first = null;
      for (const [key, text] of Object.entries(answer.fields || {})) {
        const field = fields.find(f => f.dataset.key === key);
        if (!field) { message(form.querySelector("[data-remark-error]"), text); continue; }
        field.classList.add("wrong"); message(field.querySelector("[data-error]"), text);
        if (text.includes("reden")) field.querySelector(".reason").hidden = false; first = first || field;
      }
      if (first) { first.scrollIntoView({ block: "center", behavior: "smooth" }); first.querySelector("[data-value]").focus({ preventScroll: true }); }
    } catch { message(top, "Geen verbinding. Je invoer staat nog op dit scherm, probeer het zo opnieuw."); }
    busy = false; all("[data-save]", form).forEach(b => { b.disabled = false; });
  }
  document.addEventListener("keydown", event => {
    if (!(event.ctrlKey || event.metaKey)) return;
    if (event.key === "s") { event.preventDefault(); save("draft"); }
    if (event.key === "Enter") { event.preventDefault(); save("next"); }
  });
  addEventListener("beforeunload", event => { if (dirty) event.preventDefault(); });
  update();
}
