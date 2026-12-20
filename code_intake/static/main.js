/* ---- フォルダ選択 ---- */
async function chooser(path) {
  const out = h("div"), card = h("section", {cls: "card"}), recent = (await api("recent")).items;
  async function open(p) { enter(await api("open", {project: p})); }
  function enter(r) {
    state.project = r.path; state.files = r.files; state.reply = r.reply || (/[\\/]sample[\\/]cae-demo$/.test(r.path) ? state.reply : "");
    ask.files.clear(); ask.task = "";
    $("project").textContent = r.name; $("change").title = r.path + "(押すと変更)";
    go(current);
  }
  async function browse(p) {
    const r = await api("browse", {path: p});
    const typed = h("input", {type: "text", cls: "wide", "aria-label": "フォルダの場所"});
    typed.value = r.path;
    const move = d => act(d.label, out, () => browse(d.path));
    card.replaceChildren(...put(h("div"), [h("h1", {}, "作業するフォルダを選ぶ"), h("p", {cls: "sub"}, "選んだフォルダの中だけを読み書きします。"),
      recent.length ? h("div", {}, h("h3", {}, "最近使ったもの"), recent.map(p => h("div", {}, act(p, out, () => open(p), "link")))) : null,
      h("h3", {css: {"margin-top": "14px"}}, "フォルダを探す"),
      h("div", {cls: "row"}, typed, act("移動", out, () => browse(typed.value)), act("このフォルダを使う", out, () => open(typed.value), "primary")),
      r.drives.length ? h("div", {cls: "row"}, r.drives.map(d => move({label: d, path: d}))) : null,
      h("div", {cls: "dirs"}, r.parent ? move({label: "↑ 上のフォルダ", path: r.parent}) : null,
        r.dirs.map(d => move({label: d, path: r.path.replace(/[\\/]$/, "") + r.sep + d}))), out,
      h("div", {cls: "row"}, act("サンプルで試す", out, async () => enter(await api("sample"))), h("span", {cls: "sub"}, "Python・C++・React・Node.js・Rust・C# が入った、はりの応力計算の例です。")) ]).childNodes);
  }
  await browse(path || state.project || "");
  $("main").replaceChildren(card);
}

const TABS = [["flow", "流れを見る", flowTab, 1], ["ask", "AIに頼む", askTab, 2], ["apply", "反映する", applyTab, 3], ["verify", "確かめる", verifyTab, 4], null,
  ["history", "履歴と取り消し", historyTab], ["optimize", "整理の候補", optimizeTab], ["agent", "社内AIとの接続", agentTab]];
let current = "flow";
const views = {};
async function show(id, arg) {
  current = id;
  for (const b of $("tabs").querySelectorAll("button")) b.dataset.id === id ? b.setAttribute("aria-current", "page") : b.removeAttribute("aria-current");
  $("tabs").querySelector(".more")?.classList.toggle("here", TABS.some(t => t && !t[3] && t[0] === id));
  if (!state.project) return chooser();
  const key = id + state.project;
  // 入力途中の内容は残す。流れはファイルが変わったとき、依頼文は対象が増えたときに作り直す
  const old = views[key];
  const stale = id === "history" || id === "flow" && (arg || old?.version !== state.version) || id === "ask" && ask.fresh;
  if (!old || stale) {
    if (id === "ask") ask.fresh = false;
    $("main").replaceChildren(busy("読み込んでいます…"));
    views[key] = {version: state.version, nodes: await TABS.find(t => t && t[0] === id)[2](arg)};
  }
  if (current === id) { $("main").replaceChildren(...views[key].nodes); $("main").scrollTop = 0; }
}
function go(id, arg) { Promise.resolve(show(id, arg)).catch(e => $("main").replaceChildren(box("error", e.message))); }
// 狭い画面では、番号つきの4つだけを並べ、残りは「その他」にまとめる
const tabButton = t => h("button", {"data-id": t[0], cls: t[3] ? "main" : "extra", onclick: () => go(t[0])}, t[3] ? h("span", {cls: "n", "aria-hidden": "true"}, String(t[3])) : null, h("span", {cls: "l"}, t[1]));
const more = h("details", {cls: "more"}, h("summary", {}, "その他"), h("div", {cls: "menu"}, TABS.filter(t => t && !t[3]).map(t => {
  const b = tabButton(t); b.addEventListener("click", () => more.open = false); return b; })));
for (const t of TABS) $("tabs").append(t ? tabButton(t) : h("hr"));
$("tabs").append(more);
document.addEventListener("click", e => { if (more.open && !more.contains(e.target)) more.open = false; });
$("change").addEventListener("click", () => Promise.resolve(chooser()).catch(e => $("main").replaceChildren(box("error", e.message))));
$("quit").addEventListener("click", async () => {
  try { await api("quit"); } catch {}
  document.body.replaceChildren(h("main", {}, h("p", {}, "終了しました。このタブを閉じてください。")));
});
go("flow");
