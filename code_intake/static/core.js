"use strict";
const token = new URLSearchParams(location.search).get("token") || "";
const $ = id => document.getElementById(id);
const state = {project: "", files: [], version: 0, reply: ""};

function h(tag, attrs, ...kids) {
  const e = document.createElement(tag);
  for (const [k, v] of Object.entries(attrs || {})) {
    if (k.startsWith("on")) e.addEventListener(k.slice(2), v);
    else if (k === "css") for (const [p, x] of Object.entries(v)) e.style.setProperty(p, x);
    else if (k in e && k !== "list" && typeof v !== "string") e[k] = v;
    else if (v !== null && v !== undefined) e.setAttribute(k === "cls" ? "class" : k, v);
  }
  put(e, kids);
  return e;
}
function put(e, kids) { for (const k of kids.flat(Infinity)) if (k !== null && k !== undefined && k !== false && k !== "") e.append(k); return e; }
function svg(tag, attrs, ...kids) {
  const e = document.createElementNS("http://www.w3.org/2000/svg", tag);
  for (const [k, v] of Object.entries(attrs || {})) k.startsWith("on") ? e.addEventListener(k.slice(2), v) : e.setAttribute(k === "cls" ? "class" : k, v);
  return put(e, kids);
}
async function api(name, body) {
  let r;
  try {
    r = await fetch("/api/" + name, {method: "POST", body: JSON.stringify(body || {}),
      headers: {"Content-Type": "application/json", "X-Intake-Token": token}});
  } catch { throw Object.assign(new Error("ツールに接続できません。起動し直してください。"), {code: "offline"}); }
  const d = await r.json();
  if (!r.ok) throw Object.assign(new Error(d.error), {code: d.code, detail: d.detail});
  return d;
}
const box = (cls, ...text) => h("div", {cls, role: cls === "error" ? "alert" : null}, ...text);
const busy = text => h("p", {cls: "busy", role: "status"}, text);
/* ボタンを押している間は二重に送らない。失敗は out に出す */
function act(label, out, fn, cls) {
  const b = h("button", {cls: cls || "", onclick: async () => {
    b.disabled = true; out.replaceChildren();
    try { await fn(); } catch (e) { out.replaceChildren(box("error", e.message)); }
    b.disabled = false;
  }}, label);
  return b;
}
function toast(text) { const t = $("toast"); t.textContent = text; t.className = "show"; clearTimeout(toast.t); toast.t = setTimeout(() => { t.className = ""; }, 2400); }
async function copy(text, area) {
  try { await navigator.clipboard.writeText(text); toast("コピーしました"); }
  catch { if (area) { area.focus(); area.select(); } toast("Ctrl+C でコピーしてください"); }
}
const FAMILY = {Python: "python", "C/C++": "cpp", "C#": "cs", Rust: "rust", CSS: "css", SCSS: "css", HTML: "html"};
const fam = label => FAMILY[label] || (/Script/.test(label || "") ? "js" : "");
const dot = label => h("span", {cls: "dot " + fam(label), title: label || ""});
const base = p => p.split("/").pop();
const STRONG = new Set(["保存", "削除", "外部", "通信"]);
const TAG = {外部: "別のプログラム", 読込: "読み込み"};
const tags = list => (list || []).map(t => h("span", {cls: "tag" + (STRONG.has(t) ? " strong" : "")}, TAG[t] || t));
/* 一目で分かる説明。コードに書かれた説明があれば優先し、なければ名前から推測する */
function title(f) {
  if (f.route) return `「${f.route}」への要求に答える`;
  if (f.doc) return f.doc.replace(/。$/, "");
  if (f.kind === "top") return `${base(f.path)} を読み込んだときに動く部分`;
  return f.gloss || f.name;
}
const guessed = f => !f.doc && !f.route && f.kind !== "top" && f.kind !== "main" && !!f.gloss;
function seg(items, value, on) {
  const el = h("div", {cls: "seg", role: "group"});
  const draw = v => el.replaceChildren(...items.map(([id, label]) => h("button", {cls: id === v ? "on" : "", "aria-pressed": String(id === v),
    onclick: () => { draw(id); on(id); }}, label)));
  draw(value);
  return el;
}

/* ---- 日本語の手順 ---- */
const KIND = {do: "", def: "用意", if: "分岐", elif: "分岐", else: "分岐", loop: "繰返し", try: "試す", catch: "失敗時", finally: "最後に", return: "終わり", stop: "エラー"};
function stepList(rows, opts) {
  opts = opts || {};
  if (!rows.length) return h("p", {cls: "sub"}, opts.empty || "読み取れる手順はありません。");
  return h("ol", {cls: "steps"}, rows.map(r => h("li", {cls: `step ${r.type} ${r.mark || ""}`, css: {"margin-left": r.depth * 20 + "px"}},
    opts.diff ? h("span", {cls: "sign"}, r.mark === "add" ? "+ 追加" : r.mark === "del" ? "− 削除" : "") : null,
    KIND[r.type] ? h("span", {cls: "kind"}, KIND[r.type]) : null, h("span", {cls: "text"}, r.text), " ", tags(r.tag ? [r.tag] : []),
    (r.links || []).map(l => h("button", {cls: "link go", title: `${l.path} の ${l.qualname} を見る`, onclick: () => opts.go(l.to)}, (l.weak ? "候補: " : "→ ") + l.name)),
    opts.code && r.code ? h("span", {cls: "src"}, `${r.line}行目  ${r.code}`) : null)));
}

/* ---- コードの違い ---- */
/* 変わった文字だけに下線を付ける */
function marked(a, b, side) {
  let i = 0, j = 0;
  while (i < a.length && i < b.length && a[i] === b[i]) i++;
  while (j < a.length - i && j < b.length - i && a[a.length - 1 - j] === b[b.length - 1 - j]) j++;
  const s = side === "old" ? a : b, mid = s.slice(i, s.length - j);
  return mid && i + j > s.length * .3 ? [s.slice(0, i), h("mark", {}, mid), s.slice(s.length - j)] : [s];
}
function diffTable(rows) {
  // 幅が狭いときは左右に並べず、今の行(−)と反映後の行(+)を上下に並べる
  if (matchMedia("(max-width: 900px)").matches) {
    const line = (cls, a, b, sign, text) => h("tr", {cls}, h("td", {cls: "no"}, a ?? ""), h("td", {cls: "no"}, b ?? ""), h("td", {cls: "sg"}, sign), h("td", {}, text));
    const body = rows.flatMap(([t, a, old, b, now]) => t === "skip" ? [h("tr", {cls: "skip"}, h("td", {colSpan: 4}, old))]
      : t === "equal" ? [line("", a, b, "", old)]
      : [a !== null ? line("o x", a, null, "−", t === "replace" ? marked(old, now, "old") : old) : null, b !== null ? line("n x", null, b, "+", t === "replace" ? marked(old, now, "new") : now) : null].filter(Boolean));
    return h("div", {cls: "diffwrap", tabIndex: 0, role: "region", "aria-label": "コードの違い。−が今、+が反映後"}, h("table", {cls: "diff one"},
      h("colgroup", {}, h("col", {cls: "no"}), h("col", {cls: "no"}), h("col", {cls: "sg"}), h("col")), h("tbody", {}, body)));
  }
  const body = rows.map(([t, a, old, b, now]) => t === "skip"
    ? h("tr", {cls: "skip"}, h("td", {colSpan: 4}, old))
    : h("tr", {}, h("td", {cls: "no"}, a ?? ""), h("td", {cls: "old" + (t === "equal" || a === null ? "" : " x")}, t === "replace" ? marked(old, now, "old") : old),
        h("td", {cls: "no"}, b ?? ""), h("td", {cls: "new" + (t === "equal" || b === null ? "" : " x")}, t === "replace" ? marked(old, now, "new") : now)));
  return h("div", {cls: "diffwrap", tabIndex: 0, role: "region", "aria-label": "コードの違い。左が今、右が反映後"}, h("table", {cls: "diff"},
    h("colgroup", {}, h("col", {cls: "no"}), h("col"), h("col", {cls: "no"}), h("col")), h("tbody", {}, body)));
}
function impact(r) {
  const out = h("div");
  if (r.imports.length) out.append(box("warn", "プロジェクトの中にも標準の機能にもない部品を使っています。社内の審査が必要な可能性があります。\n"
    + r.imports.map(i => `・${i.name}(${i.path} ${i.line}行目)`).join("\n")));
  if (r.callers.length) out.append(h("details", {}, h("summary", {}, `変更した関数を使っている場所(${r.callers.length}件)`),
    h("table", {cls: "list"}, h("tbody", {}, r.callers.map(c => h("tr", {}, h("td", {}, c.symbol, h("div", {cls: "sub"}, c.change)),
      h("td", {}, `${c.path}:${c.line}`, h("div", {cls: "sub"}, c.scope)), h("td", {}, h("code", {cls: "mono"}, c.text)),
      h("td", {cls: "sub"}, `${c.how}・${c.sure}`)))))));
  return out;
}
/* 関数ごとの、処理の違い */
function flowChange(f, opts) {
  const more = f.steps.length > 60;
  return h("div", {cls: "change"}, h("div", {cls: "row", css: {margin: "0"}}, h("h3", {}, f.doc || f.gloss || f.name), h("span", {cls: "tag" + (f.change === "変更" ? "" : f.change === "新しく追加" ? " good" : " strong")}, f.change)),
    h("div", {cls: "sub mono"}, opts && opts.path ? `${f.path} の ${f.name}` : f.name),
    f.say.length ? h("p", {}, f.say.join(" ")) : null,
    more ? h("details", {}, h("summary", {}, `手順を見る(${f.steps.length}個)`), stepList(f.steps, {diff: true})) : stepList(f.steps, {diff: true, empty: "処理の手順を持たない部分です。"}));
}
function flowChanges(flow, opts) {
  const list = flow.functions;
  return h("div", {}, flow.notes.length ? box("warn", "とくに確かめたい変化\n" + flow.notes.map(n => "・" + n).join("\n")) : null,
    flow.unread.length ? box("note", `手順を読み取れなかったファイル: ${flow.unread.join("、")}。「コードの違い」で確かめてください。`) : null,
    list.length ? list.map(f => flowChange(f, opts)) : h("p", {cls: "sub"}, "処理の順番に関わる変更はありません(見た目の指定、設定値、説明など)。"));
}
function undoButton(id, out, done) {
  return act("取り消す", out, async () => {
    try { await api("undo", {apply: id}); }
    catch (e) {
      if (e.code !== "edited") throw e;
      out.replaceChildren(box("warn", e.message), act("それでも取り消す", out, async () => {
        await api("undo", {apply: id, force: true}); done(); }),
        h("span", {cls: "sub"}, " 今の内容も復元点に残ります。"));
      return;
    }
    done();
  });
}
function changedProject() { state.version++; }
