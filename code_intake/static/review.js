/* ---- 計画の確認と反映(すべての入口で共通) ---- */
function planView(plan, opts) {
  const dec = {}, root = h("div", {cls: "stack"}), out = h("div"), final = h("div", {cls: "stack"});
  const changed = () => { final.replaceChildren(); out.replaceChildren(); check.className = "primary"; };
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
    const yes = h("button", {onclick: () => { d.decision = "accept"; draw(); changed(); }}, "使う");
    const no = h("button", {onclick: () => { d.decision = "reject"; draw(); changed(); }}, "使わない");
    const pick = h("select", {"aria-label": "置き場所", onchange: () => {
      d.candidate = pick.value === "" ? null : +pick.value; draw(); changed(); }},
      it.choice === null ? h("option", {value: ""}, "置き場所を選んでください") : null,
      it.candidates.map(c => h("option", {value: String(c.id)}, `${c.label} — 確からしさ ${Math.round(c.score * 100)}%`)));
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
      tag.textContent = todo ? "! 選んでください" : d.decision === "reject" ? "− 使わない" : c.action === "insert" ? "新しく加える" : "置き換える";
      tag.className = "tag" + (todo ? " todo" : "");
      card.className = "item" + (todo ? " todo" : "") + (d.decision === "reject" ? " off" : "");
      yes.className = d.decision === "accept" ? "on" : ""; no.className = d.decision === "reject" ? "on" : "";
      yes.setAttribute("aria-pressed", d.decision === "accept"); no.setAttribute("aria-pressed", d.decision === "reject");
      why.textContent = c ? `根拠: ${c.basis}` : "";
      diff.replaceChildren(c ? diffTable(c.rows) : h("pre", {}, it.text));
    }
    card.append(h("div", {cls: "bar"}, h("h3", {}, `${it.kindLabel} ${it.label}`), tag, h("span", {cls: "grow"}), yes, no),
      h("div", {cls: "bar"}, pick, editBtn), why);
    for (const w of it.warnings) card.append(box("warn", w));
    if (it.omissions.length) card.append(box("warn",
      "途中が省略されているようです。「内容を編集」で補うか、省略でないことを確かめるまで、反映できません。",
      h("ul", {}, it.omissions.map(o => h("li", {}, h("code", {}, o.text)))),
      h("label", {cls: "check"}, ack, "省略ではない(このまま使う)")));
    card.append(edit, diff);
    draw();
    root.append(card);
  }
  const check = act("仕上がりを確かめる", out, async () => {
    const r = await api("preview", {plan: plan.plan, decisions: dec});
    check.className = "";
    final.replaceChildren(h("h2", {}, "反映した後の仕上がり"), diffTable(r.rows), impact(r),
      h("div", {cls: "row"}, act(opts.label || "この内容で反映する", out, async () => {
        await opts.apply(dec, r.sha);
      }, "primary"), h("span", {cls: "sub"}, "今の内容を控えてから書き込むので、元に戻せます。")));
    final.scrollIntoView({block: "nearest"});
  }, "primary");
  root.append(h("div", {cls: "row"}, check), final, out);
  return root;
}
function applied(where, r, path) {
  changedProject();
  const out = h("div");
  where.replaceChildren(box("okbox", `${path || r.path}に反映しました。`),
    h("div", {cls: "row"}, h("button", {cls: "primary", onclick: () => go("verify")}, "動くか確かめる"),
      undoButton(r.apply, out, () => { changedProject(); where.replaceChildren(box("okbox", "反映する前の状態に戻しました。")); })), out);
}
