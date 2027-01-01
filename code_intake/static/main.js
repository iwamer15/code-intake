/* ---- フォルダ選択 ---- */
async function chooser(path) {
  const out = h("div"), card = h("section", {cls: "card"}), recent = (await api("recent")).items;
  async function open(p) {
    if (p !== state.project) idle();
    enter(await api("open", {project: p}));
  }
  // 開くのに時間がかかることがあるので、先に断る
  function idle() { if (jobs.size) throw new Error("動いている処理があります。終わるのを待つか、中止してから、フォルダを変えてください。"); }
  function enter(r) {
    if (r.path !== state.project) {
      ask.files.clear(); ask.task = "";
    }
    state.project = r.path; state.files = r.files; state.reply = r.reply || (/[\\/]sample[\\/]cae-demo$/.test(r.path) ? state.reply : "");
    $("project").textContent = r.name; $("change").title = r.path + "(押すと変更)";
    document.title = r.name + " — code-intake";
    go(current);
  }
  async function browse(p) {
    const r = await api("browse", {path: p});
    const typed = h("input", {type: "text", cls: "full", onkeydown: e => { if (e.key === "Enter") { e.preventDefault(); move.click(); } }});
    typed.value = r.path;
    const move = act("移動", out, () => browse(typed.value));
    const row = d => act(d.label, out, () => browse(d.path));
    const dirs = h("div", {cls: "dirs", role: "group", "aria-label": "中のフォルダ"}), here = r.path.replace(/[\\/]$/, "") + r.sep;
    const fill = q => { dirs.replaceChildren(...[r.parent ? row({label: "↑ 上のフォルダ", path: r.parent}) : null,
      ...r.dirs.filter(d => d.toLowerCase().includes(q)).map(d => row({label: d, path: here + d}))].filter(Boolean)); ready(); };
    const ready = rove(dirs, "button");
    fill("");
    const find = r.dirs.length > 20 ? h("input", {type: "search", placeholder: "名前で絞り込む", "aria-label": "フォルダを名前で絞り込む", oninput: () => fill(find.value.trim().toLowerCase())}) : null;
    card.replaceChildren(...put(h("div"), [
      h("div", {cls: "bar"}, h("h1", {}, "作業するフォルダを選ぶ"), h("span", {cls: "grow"}), state.project ? h("button", {onclick: () => go(current)}, "やめる") : null),
      h("p", {cls: "sub"}, "選んだフォルダの中だけを読み書きします。"), out,
      recent.length ? h("div", {}, h("h2", {}, "最近使ったフォルダ"), recent.map(p => {
        const b = h("button", {cls: "pick", onclick: async () => { out.replaceChildren(); b.disabled = true; try { await open(p); } catch (e) { out.replaceChildren(failed(e)); } b.disabled = false; }},
          h("div", {cls: "t"}, p.split(/[\\/]/).filter(Boolean).pop() || p), h("div", {cls: "sub mono"}, p));
        return b; })) : null,
      h("h2", {}, "フォルダを探す"),
      field("場所", typed),
      h("div", {cls: "bar"}, act("このフォルダを使う", out, () => open(typed.value), "primary", "開いています…"), move, r.drives.map(d => row({label: d, path: d})), h("span", {cls: "grow"}), find),
      dirs,
      h("div", {cls: "bar"}, act("サンプルで試す", out, async () => { idle(); enter(await api("sample")); }, "", "用意しています…"), h("span", {cls: "sub"}, "はりの応力計算の例です。複製を開くので、何をしても元は変わりません。")) ]).childNodes);
  }
  try { await browse(path || state.project || ""); }
  catch (e) { if (!state.project) throw e; await browse(""); }   // 前に使ったフォルダが消えていても、選び直せるようにする
  $("main").replaceChildren(card);
}

const TABS = [["flow", "流れを見る", flowTab, 1], ["ask", "AIに頼む", askTab, 2], ["apply", "反映する", applyTab, 3], ["verify", "確かめる", verifyTab, 4], null,
  ["history", "履歴", historyTab], ["optimize", "整理の候補", optimizeTab], ["agent", "社内AIとの接続", agentTab]];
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
function go(id, arg) { Promise.resolve(show(id, arg)).catch(e => $("main").replaceChildren(failed(e, () => go(id, arg)))); }
// 狭い画面では、番号つきの4つだけを並べ、残りは「その他」にまとめる
const tabButton = t => h("button", {"data-id": t[0], cls: t[3] ? "main" : "extra", onclick: () => go(t[0])}, t[3] ? h("span", {cls: "n", "aria-hidden": "true"}, String(t[3])) : null, h("span", {cls: "l"}, t[1]));
const more = h("details", {cls: "more", onkeydown: e => { if (e.key === "Escape" && more.open) { more.open = false; more.firstChild.focus(); } }}, h("summary", {}, "その他"), h("div", {cls: "menu"}, TABS.filter(t => t && !t[3]).map(t => {
  const b = tabButton(t); b.addEventListener("click", () => { more.open = false; more.firstChild.focus(); }); return b; })));
for (const t of TABS) $("tabs").append(t ? tabButton(t) : h("hr"));
$("tabs").append(more);
document.addEventListener("click", e => { if (more.open && !more.contains(e.target)) more.open = false; });
// 受け取る場所の外に落としたファイルで、画面が置き換わらないようにする
for (const n of ["dragover", "drop"]) addEventListener(n, e => e.preventDefault());
const choose = () => chooser().catch(e => $("main").replaceChildren(failed(e, choose)));
$("change").addEventListener("click", choose);
$("quit").addEventListener("click", async () => {
  if (jobs.size && !await confirmBox("動いている処理を止めて終了しますか", [...jobs.values()].map(j => "・" + j.text).join("\n") + "\n途中までの結果は残りません。", "止めて終了する")) return;
  try { await api("quit"); } catch {}
  document.body.replaceChildren(h("main", {}, h("div", {cls: "empty"}, h("h1", {}, "終了しました"), h("p", {}, "このタブを閉じてください。もう一度使うときは、起動用のファイルを開きます。"))));
});
go("flow");
