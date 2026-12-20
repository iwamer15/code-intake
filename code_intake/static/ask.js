/* ---- AIに頼む ---- */
const ask = {files: new Map(), kind: "fix", task: "", fresh: true,
  add(path, range, line, name) { const f = this.files.get(path) || {picks: new Set(), want: []}; f.want.push({line, name}); this.files.set(path, f); this.fresh = true; }};
async function askTab() {
  const info = await api("ask_info", {project: state.project});
  const out = h("div"), chosen = h("div"), view = h("div", {cls: "body"}), foot = h("div", {cls: "foot"}, h("p", {cls: "sub"}, "左を入れて「依頼文を作る」を押してください。"));
  const kinds = seg(info.kinds.slice(0, 4).map(k => [k.id, k.label]), ask.kind, v => { ask.kind = v; more.value = ""; });
  const more = h("select", {"aria-label": "ほかの依頼", onchange: () => { if (more.value) { ask.kind = more.value; for (const b of kinds.children) { b.className = ""; b.setAttribute("aria-pressed", "false"); } } }},
    h("option", {value: ""}, "ほかの依頼"), info.kinds.slice(4).map(k => h("option", {value: k.id}, k.label)));
  const task = h("textarea", {css: {"min-height": "110px", "font-family": "inherit", "font-size": "14px"}, "aria-label": "してほしいこと", placeholder: "例: 断面係数が0のときに止まってしまう。0のときは「計算不可」と表示したい", oninput: () => { ask.task = task.value; }});
  task.value = ask.task;
  const notes = h("textarea", {css: {"min-height": "84px", "font-family": "inherit", "font-size": "14px"}, "aria-label": "毎回伝える前提", placeholder: "例:\n単位は N, mm, MPa\n入力は Abaqus の .inp。100万行を超えることがある\n計算結果は既存の値と相対誤差 1e-6 以内で一致すること"});
  notes.value = info.notes;
  const limit = h("input", {type: "number", min: "0", max: "1000000", step: "1000", "aria-label": "1回に貼る文字数", css: {width: "110px"}});
  limit.value = info.limit;
  const path = h("input", {type: "text", list: "askfiles", placeholder: "ファイル名を入れて選ぶ", "aria-label": "見せるファイル", css: {width: "100%"}});
  const list = h("datalist", {id: "askfiles"}, state.files.map(f => h("option", {value: f})));
  path.addEventListener("change", () => { if (state.files.includes(path.value)) { if (!ask.files.has(path.value)) ask.files.set(path.value, {picks: new Set(), want: []}); path.value = ""; draw(); } });
  async function draw() {
    const cards = [];
    for (const [p, f] of ask.files) {
      let o;
      try { o = await api("ask_outline", {project: state.project, path: p}); } catch (e) { cards.push(box("error", e.message)); ask.files.delete(p); continue; }
      for (const w of f.want.splice(0)) {
        const hit = o.items.filter(i => { const [a, b] = i.id.split("-").map(Number); return a < w.line && w.line <= b; }).pop();
        if (hit) f.picks.add(hit.id);
      }
      for (const x of [...f.picks]) if (!o.items.some(i => i.id === x)) f.picks.delete(x);
      const count = h("span", {cls: "sub"});
      const say = () => { count.textContent = f.picks.size ? `選んだ${f.picks.size}か所の全文と、ほかの見出しを入れる` : `全文を入れる(${o.lines}行)`; };
      say();
      cards.push(h("div", {cls: "change"}, h("div", {cls: "bar"}, h("span", {cls: "mono"}, p), h("span", {cls: "grow"}), h("button", {cls: "quiet", onclick: () => { ask.files.delete(p); draw(); }}, "外す")), count,
        o.items.length ? h("details", {open: f.picks.size > 0}, h("summary", {}, "必要な部分だけを選ぶ"), o.items.map(i => {
          const c = h("input", {type: "checkbox", checked: f.picks.has(i.id), onchange: () => { c.checked ? f.picks.add(i.id) : f.picks.delete(i.id); say(); }});
          return h("label", {css: {display: "block", "margin-left": i.depth * 18 + "px"}}, c, " ", h("span", {cls: "mono"}, i.label), h("span", {cls: "sub"}, ` ${i.kind}・${i.lines}行`)); })) : null));
    }
    chosen.replaceChildren(...(cards.length ? cards : [h("p", {cls: "sub"}, "まだ選ばれていません。新しく作るときは、選ばなくてもかまいません。")]));
  }
  const make = act("依頼文を作る", out, async () => {
    const r = await api("ask_build", {project: state.project, kind: ask.kind, task: task.value, notes: notes.value, limit: +limit.value || 0,
      files: [...ask.files].map(([p, f]) => ({path: p, picks: [...f.picks]}))});
    const areas = r.parts.map(p => { const a = h("textarea", {"aria-label": "依頼文", css: {"min-height": r.parts.length > 1 ? "240px" : "62vh"}}); a.value = p; return a; });
    view.replaceChildren(r.risks.length ? box("warn", "社外に出してよいか、次の箇所を確かめてください。ここで直接書き換えられます。\n" + r.risks.map(x => `・${x.what}(依頼文の${x.line}行目: ${x.text})`).join("\n"))
      : box("note", "パスワードや個人名のフォルダなど、決まった形の情報は見つかりませんでした。業務上の秘密が含まれていないかは、目で確かめてください。"),
      ...areas.map((a, i) => h("div", {}, r.parts.length > 1 ? h("div", {cls: "bar"}, h("h3", {}, `${i + 1}つ目(全${r.parts.length})`), h("span", {cls: "grow"}), h("button", {onclick: () => copy(a.value, a)}, "コピー")) : null, a)));
    foot.replaceChildren(h("div", {cls: "bar"}, areas.length === 1 ? h("button", {cls: "primary", onclick: () => copy(areas[0].value, areas[0])}, "コピー") : h("span", {}, "上から順に貼ってください。"),
      h("span", {cls: "sub"}, `${r.chars.toLocaleString()}文字`), h("span", {cls: "grow"}), h("button", {onclick: () => go("apply")}, "回答を受け取ったら「反映する」へ")));
  }, "primary");
  await draw();
  return [h("div", {cls: "panes half"}, h("section", {cls: "pane"}, h("div", {cls: "head"}, h("h1", {}, "Copilotへの依頼文を作る"), h("p", {cls: "sub"}, "関係するコードと書き方の約束を添えます。送信はしません。できた文をコピーして貼ってください。")),
    h("div", {cls: "body"}, h("h3", {}, "依頼の種類"), h("div", {cls: "row"}, kinds, more), h("h3", {}, "してほしいこと"), task,
      h("h3", {css: {"margin-top": "14px"}}, "見せるコード"), path, list, chosen, h("h3", {css: {"margin-top": "14px"}}, "毎回伝える前提"), h("p", {cls: "sub"}, "単位、ソルバー、ファイル形式、精度など。このプロジェクト用に覚えておきます。"), notes),
    h("div", {cls: "foot"}, out, h("div", {cls: "bar"}, make, h("label", {cls: "sub"}, "1回に貼る長さ ", limit, " 文字(0なら分けない)")))),
    h("section", {cls: "pane"}, h("div", {cls: "head"}, h("h2", {}, "できた依頼文")), view, foot))];
}
