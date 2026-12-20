/* ---- 計画の確認と適用(すべての入口で共通) ---- */
function planView(plan, opts) {
  const dec = {}, root = h("div"), out = h("div"), final = h("div");
  const changed = () => { final.replaceChildren(); out.replaceChildren(); };
  root.append(h("p", {}, h("strong", {}, plan.path), " ", h("span", {cls: "sub"},
    `${plan.exists ? "既存" : "新規作成"} / ${plan.encoding} / ${plan.newline}`)));
  for (const i of plan.infos) root.append(box("note", i));
  const same = plan.items.filter(i => i.status === "same");
  if (same.length) root.append(box("note", "変更なし: " + same.map(i => i.label).join("、")));
  for (const it of plan.items) {
    if (it.status === "same") continue;
    const d = dec[it.id] = {decision: it.decision, candidate: it.choice, ack: false, text: null};
    const card = h("div", {cls: "item"}), diff = h("div");
    const tag = h("span", {cls: "tag"});
    const yes = h("button", {onclick: () => { d.decision = "accept"; draw(); changed(); }}, "採用");
    const no = h("button", {onclick: () => { d.decision = "reject"; draw(); changed(); }}, "却下");
    const pick = h("select", {"aria-label": "置き場所", onchange: () => {
      d.candidate = pick.value === "" ? null : +pick.value; draw(); changed(); }},
      it.choice === null ? h("option", {value: ""}, "置き場所を選んでください") : null,
      it.candidates.map(c => h("option", {value: String(c.id)}, `${c.label} — 確度${Math.round(c.score * 100)}%`)));
    pick.value = it.choice === null ? "" : String(it.choice);
    const why = h("p", {cls: "sub"});
    const ack = h("input", {type: "checkbox", onchange: () => { d.ack = ack.checked; draw(); changed(); }});
    const edit = h("textarea", {"aria-label": "内容を編集", hidden: true, spellcheck: false,
      oninput: () => { d.text = edit.value; changed(); }});
    edit.value = it.text;
    const editBtn = h("button", {onclick: () => {
      edit.hidden = !edit.hidden; editBtn.textContent = edit.hidden ? "内容を編集" : "編集欄を閉じる"; }}, "内容を編集");
    function draw() {
      const c = it.candidates.find(x => x.id === d.candidate);
      const todo = !d.decision || (d.decision === "accept" && !c);
      tag.textContent = todo ? "要選択" : d.decision === "reject" ? "却下" : c.action === "insert" ? "追加" : "置換";
      tag.className = "tag" + (todo ? " todo" : "");
      card.className = "item" + (todo ? " todo" : "") + (d.decision === "reject" ? " off" : "");
      yes.className = d.decision === "accept" ? "on" : ""; no.className = d.decision === "reject" ? "on" : "";
      yes.setAttribute("aria-pressed", d.decision === "accept"); no.setAttribute("aria-pressed", d.decision === "reject");
      why.textContent = c ? `根拠: ${c.basis}` : "";
      diff.replaceChildren(c ? diffTable(c.rows) : h("pre", {}, it.text));
    }
    card.append(h("div", {cls: "row"}, h("h3", {}, `${it.kindLabel} ${it.label}`), tag, h("span", {cls: "grow"}), yes, no),
      h("div", {cls: "row"}, pick, editBtn), why);
    for (const w of it.warnings) card.append(box("warn", w));
    if (it.omissions.length) card.append(h("div", {cls: "warn"},
      "コードが省略されている疑いがあります。「内容を編集」で補うか、省略でないことを確認するまで適用できません。",
      h("ul", {}, it.omissions.map(o => h("li", {}, h("code", {}, o.text)))),
      h("label", {}, ack, " 省略ではない(このまま使う)")));
    card.append(edit, diff);
    draw();
    root.append(card);
  }
  const check = act("仕上がりを確認", out, async () => {
    const r = await api("preview", {plan: plan.plan, decisions: dec});
    final.replaceChildren(h("h2", {}, "仕上がり(左: 今のファイル、右: 適用後)"), diffTable(r.rows), impact(r),
      h("div", {cls: "row"}, act(opts.label || "この内容で適用", out, async () => {
        await opts.apply(dec, r.sha);
      }, "primary"), h("span", {cls: "sub"}, "復元点を保存してから書き込みます。")));
    final.scrollIntoView({block: "nearest"});
  }, "primary");
  root.append(final, h("div", {cls: "sticky"}, out, h("div", {cls: "row"}, check)));
  return root;
}
function applied(where, r, path) {
  changedProject();
  const out = h("div");
  where.replaceChildren(box("okbox", `${path || r.path} に適用しました。`),
    h("div", {cls: "row"}, undoButton(r.apply, out, () => { changedProject(); where.replaceChildren(box("okbox", "元に戻しました。")); })), out);
}
