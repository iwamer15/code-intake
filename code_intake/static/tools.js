function zipCard(z, name) {
  const out = h("div"), body = h("div", {cls: "tight"}), final = h("div", {cls: "stack"});
  const map = h("select", {onchange: async () => {
    const m = z.mappings[map.value]; out.replaceChildren(); final.replaceChildren();
    try { draw(await api("zip_classify", {zip: z.zip, strip: m.strip, dest: m.dest})); }
    catch (e) { body.replaceChildren(); out.replaceChildren(failed(e, () => map.dispatchEvent(new Event("change")))); }
  }}, z.mappings.map((m, i) => h("option", {value: String(i)}, m.label)));
  let picks = {}, removes = new Set();
  function draw(r) {
    picks = {}; removes = new Set();
    const group = (title, list, row) => list.length ? h("details", {open: list.length <= 30 && title !== "同じ内容"},
      h("summary", {}, `${title}(${list.length}件)`), h("table", {cls: "list"}, h("tbody", {}, list.map(row)))) : null;
    const file = e => {
      const review = h("div"), err = h("div"), p = picks[e.path] = {path: e.path, on: true};
      const c = h("input", {type: "checkbox", checked: true, onchange: () => { p.on = c.checked; redo(); }});
      const open = mode => act(mode !== "file" ? "関数ごとに選ぶ" : e.status === "new" ? "中身を見る" : "違いを見る", err, async () => {
        const plan = await api("zip_plan", {zip: z.zip, path: e.path, mode});
        redo();
        review.replaceChildren(planView(plan, {label: "この選択を使う", apply: async dec => {
          p.plan = plan.plan; p.decisions = JSON.parse(JSON.stringify(dec)); c.checked = p.on = true; redo();
          review.replaceChildren(box("okbox", "この選択を使います。最後に、まとめて反映します。")); }}));
      });
      return h("tr", {}, h("td", {}, h("div", {cls: "bar"}, h("label", {cls: "check grow"}, c, h("span", {cls: "mono"}, e.path)), e.binary ? null : [open("file"), e.status === "changed" && e.path.endsWith(".py") ? open("sections") : null]), e.binary ? h("span", {cls: "sub"}, "文字ではないファイル(画像など)。違いは表示できません。") : null,
        err, review));
    };
    const by = s => r.entries.filter(e => e.status === s).sort((a, b) => a.path.localeCompare(b.path, "ja", {numeric: true}));
    body.replaceChildren(...[filter(r.entries.length), group("変わるもの", by("changed"), file), group("新しいもの", by("new"), file),
      group("同じ内容", by("same"), e => h("tr", {}, h("td", {}, e.path, h("div", {cls: "sub"}, e.note)))),
      r.deletes.length ? h("details", {}, h("summary", {}, `ZIPに入っていない今のファイル(${r.deletes.length}件) — 選ばなければ何もしません`),
        h("p", {cls: "sub"}, "削除するものだけを選びます。まとめて元に戻せます。"),
        h("table", {cls: "list"}, h("tbody", {}, r.deletes.map(p => h("tr", {}, h("td", {}, h("label", {cls: "check"},
          h("input", {type: "checkbox", onchange: ev => { ev.target.checked ? removes.add(p) : removes.delete(p); redo(); }}), h("span", {}, "削除する: ", h("span", {cls: "mono"}, p))))))))) : null].filter(Boolean));
  }
  // 件数が多いときは、名前で絞り込めるようにする
  function filter(n) {
    if (n <= 20) return null;
    return h("input", {type: "search", cls: "wide", placeholder: "ファイル名で絞り込む", "aria-label": "ファイル名で絞り込む", oninput: e => {
      const q = e.target.value.trim().toLowerCase();
      for (const t of body.querySelectorAll("tbody > tr")) if (t.closest(".diffbox, td") === null) t.hidden = !!q && !t.querySelector("td").textContent.toLowerCase().includes(q);
    }});
  }
  const redo = () => { final.replaceChildren(); check.className = "primary"; };   // 選び直したら、仕上がりも確かめ直す
  const card = h("section", {cls: "card"}), check = act("仕上がりを確かめる", out, preview, "primary", "確かめています…");
  draw(z);
  return put(card, [h("h1", {}, "ZIPの置き方を確かめる"), h("p", {cls: "sub"}, `${name}: ${z.count}件`
    + (z.skipped.length ? `(取り込まないもの: ${z.skipped.slice(0, 5).join("、")}${z.skipped.length > 5 ? `ほか${z.skipped.length - 5}件` : ""})` : "")),
    field("置き方", map), body, h("div", {cls: "row"}, check, h("span", {cls: "sub"}, "ここではまだ書き込みません。")), final, out]);
  async function preview() {
      const items = Object.values(picks).filter(p => p.on).map(({path, plan, decisions}) => ({path, plan, decisions}));
      const deletes = [...removes];
      const r = await api("zip_preview", {zip: z.zip, items, deletes});
      check.className = "";
      // 件数が多くても押せるよう、反映するボタンは一覧より先に置く
      final.replaceChildren(h("h2", {}, "反映した後の仕上がり"),
        ...(deletes.length ? [box("warn", "削除するファイル:\n" + deletes.join("\n"))] : []),
        h("div", {cls: "row"}, act(deletes.length ? `${items.length}件を反映し、${deletes.length}件を削除する` : `${items.length}件を反映する`, out, async () => applied(card,
          await api("zip_apply", {zip: z.zip, items, deletes, sha: r.sha})), "primary", "反映しています…"), h("span", {cls: "sub"}, "1回の操作で、まとめて元に戻せます。")),
        ...r.files.map(f => h("details", {open: r.files.length <= 3}, h("summary", {}, f.path), f.rows.length ? diffTable(f.rows) : h("p", {cls: "sub"}, "表示できる違いはありません。"),
          f.cut ? h("p", {cls: "sub"}, "長いため、途中までを表示しています。") : null)),
        impact(r));
      final.scrollIntoView({block: "nearest"});
  }
}

/* ---- 最適化 ---- */
function optimizeTab() {
  const out = h("div"), area = h("div", {cls: "card", hidden: true}), files = state.files.filter(f => f.endsWith(".py"));
  const path = h("input", {type: "text", cls: "wide", list: "optfiles", placeholder: "例: src/main.py", onkeydown: e => { if (e.key === "Enter") run.click(); }});
  if (files.length === 1) path.value = files[0];
  const list = h("datalist", {id: "optfiles"}, files.map(f => h("option", {value: f})));
  const run = act("調べる", out, async () => {
      if (!path.value.trim()) throw new Error("調べるファイルを選んでください。");
      const r = await api("optimize", {project: state.project, path: path.value});
      const parts = [h("h2", {}, r.findings.length ? `見つかったもの(${r.findings.length}件)` : "見つかったもの")];
      parts.push(r.findings.length ? h("table", {cls: "list"}, h("tbody", {}, r.findings.map(f => h("tr", {},
        h("td", {}, h("span", {cls: "tag"}, f.kind)), h("td", {}, `${f.line}行目`), h("td", {}, h("code", {}, f.text), h("div", {cls: "sub"}, f.detail))))))
        : box("okbox", "候補は見つかりませんでした。"));
      if (r.plan) parts.push(h("h2", {}, "使っていないimportを消す"), compareBox(r.plan), planView(r.plan, {apply: async (d, sha) =>
        applied(area, await api("apply", {plan: r.plan.plan, decisions: d, sha}))}));
      area.hidden = false;
      area.replaceChildren(...parts);
    }, "primary", "調べています…");
  return [h("section", {cls: "card"}, h("h1", {}, "整理の候補を調べる"),
    h("p", {cls: "sub"}, "Pythonのファイルから、重複、使っていないもの、遅い箇所を示します。自動で直せるのは、使っていないimportを消すことだけです。"),
    files.length ? h("div", {cls: "row end"}, field("調べるファイル", path), list, run) : box("note", "このフォルダには、Pythonのファイルがありません。"), out), area];
}
function compareBox(plan) {
  const out = h("div"), res = h("div");
  const sel = h("select", {"aria-label": "比べるコマンド"}), line = h("div", {cls: "row"});
  api("commands", {project: state.project}).then(r => {
    sel.replaceChildren(...r.items.map(c => h("option", {value: c.name}, c.name)));
    line.replaceChildren(...(r.items.length ? [sel, run] : [h("span", {}, "比べるには、先にコマンドを登録します。"), h("button", {onclick: () => go("verify")}, "「確かめる」で登録する")]));
  }).catch(e => out.replaceChildren(failed(e)));
  const run = act("前後を比べる", out, async () => {
      let c = await api("compare", {plan: plan.plan, decisions: {}, name: sel.value, repeat: 3});
      const stop = act("中止", out, () => api("compare_stop", {compare: c.compare}));
      res.replaceChildren(busy("変更の前と後を動かして、比べています…"), stop);
      setJob("compare", `前後を比べています: ${sel.value}`, "optimize");
      try { while (c.status === "running") { await new Promise(r => setTimeout(r, 500)); c = await api("compare_status", {compare: c.compare}); } }
      finally { setJob("compare"); }
      if (c.status !== "done") { res.replaceChildren(box("error", c.message || "中止しました。")); return; }
      const x = c.result;
      res.replaceChildren(box(x.same ? "okbox" : "warn", `${x.verdict}\n実行時間(${x.repeat}回の中央値): 変更前 ${x.before.seconds}秒 → 変更後 ${x.after.seconds}秒`),
        h("details", {}, h("summary", {}, "出力"), h("pre", {}, "変更前:\n" + x.before.log + "\n\n変更後:\n" + x.after.log)));
    }, "", "比べています…");
  return h("details", {cls: "more2"}, h("summary", {}, "反映する前に、変更の前後で動きを比べる"),
    h("p", {cls: "sub"}, "登録したコマンドを、プロジェクトの複製で3回ずつ動かし、出力と実行時間を比べます。"), line, out, res);
}

/* ---- AI接続 ---- */
async function agentTab() {
  const out = h("div"), area = h("div"), info = await api("llm");
  const url = h("input", {type: "text", cls: "full", placeholder: "例: http://127.0.0.1:8080/v1"});
  const model = h("input", {type: "text", placeholder: "例: qwen2.5-coder"});
  const key = h("input", {type: "text", placeholder: "例: LOCAL_LLM_KEY"});
  url.value = info.url || ""; model.value = info.model || ""; key.value = info.key_env || "";
  const state2 = h("div"), set = h("details", {}), begin = h("div", {cls: "stack"});
  const paint = i => {
    state2.replaceChildren(i.connected ? i.local ? box("note", `つなぐ先: ${i.url}`) : box("warn", `つなぐ先: ${i.url}\n社外の可能性があります。頼むと、コードがこの先へ送られます。`) : box("note", "− まだつないでいません。つなぐ先を設定すると、AIに頼めます。"));
    begin.hidden = !i.connected; set.open = !i.connected; save.className = i.connected ? "" : "primary";
  };
  const task = h("textarea", {cls: "words", placeholder: "例: テストが通るように total を直して"});
  const steps = h("input", {type: "number", min: "1", max: "50", value: "10"});
  const word = {thinking: "● AIが考えています", approve: "! 承認を待っています", running: "● 実行中", done: "✓ 完了", failed: "× 失敗", stopped: "− 中止", limit: "! 回数の上限で止まりました"};
  async function follow(a) {
    let shown = "";
    try { for (;;) {
      const key = a.status + (a.pending?.id || "") + a.events.length;
      if (key !== shown) { shown = key; draw(a); }
      setJob("agent", ENDED.includes(a.status) ? "" : `社内AI: ${word[a.status].slice(2)}`, "agent");
      if (!["thinking", "running"].includes(a.status)) return;
      await new Promise(r => setTimeout(r, 700));
      a = await api("agent_status", {agent: a.agent});
    } } catch (e) { setJob("agent"); throw e; }
  }
  const ENDED = ["done", "failed", "stopped", "limit"];
  function draw(a) {
    const err = h("div"), p = a.pending;
    const pend = [], no = () => act("断る", err, async () => follow(await api("agent_reject", {agent: a.agent, pending: p.id})));
    if (a.status === "approve" && p?.type === "write") pend.push(box("warn", "AIが書き込みを提案しています。中身を確かめて、承認するか断ってください。"),
      planView(p.plan, {label: "承認して反映する", apply: async (d, sha) => follow(await api("agent_approve", {agent: a.agent, pending: p.id, decisions: d, sha}))}));
    if (a.status === "approve" && p?.type === "run") pend.push(box("warn", `AIが実行を求めています: ${p.name}(${p.command})`),
      h("div", {cls: "row"}, act("承認して実行する", err, async () => follow(await api("agent_approve", {agent: a.agent, pending: p.id, decisions: {}})), "primary"), no()));
    if (a.status === "approve" && p?.type === "write") pend.push(h("div", {cls: "row"}, no()));
    area.replaceChildren(h("section", {cls: "card"}, h("div", {cls: "bar"}, h("h2", {role: "status"}, `${word[a.status]}(${a.steps}/${a.max}回)`), h("span", {cls: "grow"}),
      ENDED.includes(a.status) ? null : act("中止", err, async () => { const s = await api("agent_stop", {agent: a.agent}); setJob("agent"); draw(s); })),
      ...pend, err,   // 承認を求める中身は、記録より先に見せる
      h("table", {cls: "list log"}, h("tbody", {}, a.events.map(e => h("tr", {}, h("td", {cls: "sub"}, e.time), h("td", {}, e.kind), h("td", {}, h("pre", {}, e.text))))))));
  }
  const save = act("保存する", out, async () => { paint(await api("save_llm", {url: url.value, model: model.value, key_env: key.value})); toast("✓ つなぐ先を保存しました"); });
  put(set, [h("summary", {}, "つなぐ先の設定"), h("div", {cls: "stack form", css: {"margin-top": "var(--sp-4)"}},
    h("p", {cls: "sub"}, "OpenAI互換のローカルAPI(llama.cpp、Ollama、LM Studioなど)につなぎます。"),
    field("つなぐ先のURL", url, "空欄にすると、つなぎません。"), field("モデル名", model), field("APIキーの環境変数名(任意)", key, "キーそのものではなく、キーを入れた環境変数の名前を書きます。"),
    h("div", {}, save))]);
  paint(info);
  put(begin, [field("頼みたいこと", task), h("div", {cls: "row end"}, field("やりとりの上限(回)", steps), act("AIに頼む", out, async () => follow(await api("agent_start", {project: state.project, task: task.value, max: +steps.value})), "primary", "頼んでいます…"))]);
  return [h("section", {cls: "card"}, h("h1", {}, "社内AIとの接続"), h("p", {cls: "sub"}, "AIはファイルを読み、書き込みや実行を提案します。書き込みと実行は、そのたびに承認が必要です。"), state2, begin, set, out), area];
}

/* ---- 履歴 ---- */
async function historyTab() {
  const out = h("div"), card = h("section", {cls: "card"}), find = h("input", {type: "search", placeholder: "ファイル名で絞り込む", "aria-label": "履歴をファイル名で絞り込む", oninput: () => fill()});
  const word = {applied: ["", "✓ 反映済み"], undone: ["", "− 元に戻した"], failed: ["bad", "× 失敗(変更なし)"], writing: ["todo", "! 途中で止まった"]};
  let items = [], body = h("tbody");
  async function load() {
    items = (await api("history", {project: state.project})).items;
    fill();
    card.replaceChildren(h("div", {cls: "bar"}, h("h1", {}, "反映の履歴"), h("span", {cls: "grow"}), items.length > 20 ? find : null), ...(items.length ? [
      h("p", {cls: "sub"}, "反映した1回分を、まとめて元に戻せます。元に戻したことも、もう一度戻せます。"), out,
      h("table", {cls: "list"}, h("thead", {}, h("tr", {}, ["内容", "状態", "日時", "操作"].map((t, n) => h("th", {cls: n === 3 ? "act" : ""}, t)))), body)]
      : [h("div", {cls: "empty"}, h("p", {}, "まだ反映したものはありません。反映すると、ここから元に戻せます。"), h("button", {cls: "primary", onclick: () => go("apply")}, "「反映する」へ"))]));
  }
  function fill() {
    const q = find.value.trim().toLowerCase();
    body.replaceChildren(...items.filter(x => !q || (x.label + " " + x.files.join(" ")).toLowerCase().includes(q)).map(x =>
      h("tr", {}, h("td", {}, x.label, h("div", {cls: "sub mono"}, x.files.join("、"))), h("td", {}, h("span", {cls: "tag " + word[x.status][0]}, word[x.status][1])), h("td", {cls: "sub"}, x.created.replace("T", " ")),
        h("td", {cls: "act"}, ["applied", "writing"].includes(x.status) ? undoButton(x.id, out, async () => { changedProject(); out.replaceChildren(); await load(); toast("✓ 元に戻しました"); card.querySelector("h1").tabIndex = -1; card.querySelector("h1").focus(); }) : null))));
  }
  await load();
  return [card];
}

/* ---- 確かめる ---- */
const verifyTrace = {on: true};
async function verifyTab() {
  const out = h("div"), syn = h("div"), runArea = h("div"), list = h("div"), offer = h("details", {cls: "more2"});
  let items = (await api("commands", {project: state.project})).items;
  const save = async next => { items = (await api("save_commands", {project: state.project, items: next})).items; await draw(); };
  const name = h("input", {type: "text", placeholder: "例: 単体テスト"});
  const cmd = h("input", {type: "text", cls: "wide", placeholder: "例: {python} -m unittest"});
  const limit = h("input", {type: "number", min: "1", max: "3600"});
  limit.value = "120";
  async function draw() {
    list.replaceChildren(items.length ? h("table", {cls: "list"}, h("tbody", {}, items.map(c => h("tr", {}, h("td", {}, c.name),
      h("td", {}, h("code", {cls: "mono"}, c.command)), h("td", {cls: "sub"}, `${c.timeout}秒まで`),
      h("td", {cls: "act"}, h("div", {cls: "row"}, act("▶ 実行", out, () => start(c.name), "", "始めています…"), act("登録を消す", out, async () => { const was = items; await save(items.filter(x => x !== c)); toast(`「${c.name}」の登録を消しました`, () => save(was)); }, "quiet")))))))
      : h("p", {cls: "sub"}, "まだ登録がありません。下の候補から選んで登録すると、実行できるようになります。"));
    const more = (await api("suggest_commands", {project: state.project})).items;
    offer.open = !items.length || offer.open;
    offer.replaceChildren(h("summary", {}, `このプロジェクトで使えそうなもの(${more.length}件)`), more.length ? h("table", {cls: "list"}, h("tbody", {}, more.map(c => h("tr", {}, h("td", {}, c.name, h("div", {cls: "sub"}, `${c.lang}・${c.why}`)), h("td", {}, h("code", {cls: "mono"}, c.command)),
      h("td", {cls: "act"}, act("登録する", out, () => add({name: c.name, command: c.command, timeout: c.timeout}))))))) : h("p", {cls: "sub"}, "ほかの候補はありません。"));
  }
  // 登録したら、続けて押せるように「実行」へ移る
  async function add(c) {
    await save([...items, c]);
    toast(`✓ 「${c.name.trim()}」を登録しました`);
    list.querySelector("tr:last-child button")?.focus();
  }
  const record = h("input", {type: "checkbox", checked: verifyTrace.on, onchange: () => { verifyTrace.on = record.checked; }});
  const word = {running: "実行中", ok: "成功", failed: "失敗", timeout: "時間切れで止めました", stopped: "中止しました"};
  // C++ / Rust を含むときは、記録用の写しで先に動かすビルドを選んでもらう
  async function start(n) {
    if (jobs.has("verify")) throw new Error("ほかのコマンドを実行中です。終わるのを待つか、中止してください。");
    if (!record.checked) return run(n, false, null);
    const plan = await api("trace_plan", {project: state.project, name: n});
    if (!plan.native.cpp && !plan.native.rust) return run(n, true, null);
    const langs = [plan.native.cpp ? "C++" : "", plan.native.rust ? "Rust" : ""].filter(Boolean).join("・");
    const picks = plan.candidates.map(c => ({c, box: h("input", {type: "checkbox", checked: plan.before.includes(c.name)})}));
    const pane = h("div");
    runArea.replaceChildren(h("section", {cls: "card"}, h("h2", {}, `${langs}の処理も記録しますか`),
      h("p", {cls: "sub"}, `${langs}は、記録用の写しに計測の1行ずつを入れて、ビルドし直してから動かします。元のプロジェクトのファイルは変わりません。`),
      plan.self_build ? h("p", {cls: "sub"}, "このコマンドはビルドから実行までを行うので、先に動かすものは選ばなくてもかまいません。") : null,
      h("h3", {}, "先に動かすコマンド(上から順に)"),
      picks.length ? h("div", {}, picks.map(p => h("label", {cls: "check"}, p.box, h("span", {css: {"min-width": "0"}}, p.c.name, " ", h("code", {cls: "mono sub"}, p.c.command), p.c.build ? h("span", {cls: "sub"}, " ビルドらしいもの") : null))))
        : h("p", {cls: "sub"}, "ほかに登録したコマンドがありません。ビルドが要るときは、先にビルドのコマンドを登録してください。"),
      box("note", `記録用の写し: ${plan.copy}\n結果のファイル(CSVなど)は、写しの中にできます。`),
      h("div", {cls: "row"}, h("button", {cls: "primary", onclick: () => run(n, true, picks.filter(p => p.box.checked).map(p => p.c.name))}, "ビルドしてから記録して実行"),
        h("button", {onclick: () => run(n, true, null)}, `${langs}は記録せずに実行`), h("button", {cls: "quiet", onclick: () => runArea.replaceChildren()}, "やめる")), pane));
    runArea.querySelector("button.primary").focus({preventScroll: true});
    runArea.scrollIntoView({block: "nearest"});
  }
  async function run(n, trace, before) {
    let j;
    try { j = await api("run", {project: state.project, name: n, trace, native: !!before, before: before || []}); }
    catch (e) { runArea.replaceChildren(h("section", {cls: "card"}, failed(e))); runArea.scrollIntoView({block: "nearest"}); return; }
    const log = h("pre", {tabIndex: 0, "aria-label": "出力"}), head = h("div", {role: "status"}), err = h("div"), msg = h("div", {cls: "stack"}), now = h("div");
    const stop = act("中止", err, async () => { await api("stop", {job: j.job}); });
    runArea.replaceChildren(h("section", {cls: "card"}, h("div", {cls: "bar"}, h("h2", {}, `実行: ${n}`), h("span", {cls: "grow"}), stop), head, now, err, msg, log));
    runArea.scrollIntoView({block: "nearest"});
    const paint = () => { const text = `${word[j.status]}${j.step && j.status === "running" ? `(${j.step})` : ""} ${j.seconds}秒${j.code === null || j.status === "stopped" ? "" : `・終了コード ${j.code}`}`;
      setJob("verify", j.status === "running" ? `実行中: ${n} ${Math.floor(j.seconds)}秒` : "", "verify");
      if (head.dataset.on !== j.status) { head.dataset.on = j.status; head.replaceChildren(box({ok: "okbox", running: "info", stopped: "note"}[j.status] || "error", "")); }
      head.querySelector(".msg > div").textContent = text;
      log.textContent = j.log || "(出力なし)";
      // いま動いている処理を、外側から順に
      now.replaceChildren(j.status === "running" && j.now && j.now.length ? box("note", "いま動いている処理: ",
        j.now.map((x, i) => [i ? " → " : "", h("b", {}, title(x))])) : ""); };
    paint();
    const copied = j.copy;
    try { while (j.status === "running") { await new Promise(r => setTimeout(r, 400)); j = await api("job", {job: j.job}); const end = log.scrollHeight - log.scrollTop - log.clientHeight < 40; paint(); if (end) log.scrollTop = log.scrollHeight; } }
    catch (e) { setJob("verify"); stop.hidden = true; now.replaceChildren(); head.replaceChildren(failed(e)); return; }
    stop.hidden = true;
    j.copy = copied;
    out.replaceChildren();
    changedProject();
    if (current !== "verify") toast(`${j.status === "ok" ? "✓" : "×"} 実行が終わりました: ${n}(${word[j.status]})`);
    if (j.recorded) msg.append(h("div", {cls: "row"}, h("button", {cls: j.status === "ok" ? "primary" : "", onclick: () => go("flow", {run: true})}, "流れの画面で、実際に動いた処理を見る"),
      h("span", {cls: "sub"}, "どの処理が何回動き、どこで止まったかを、流れに重ねて表示します。")));
    else if (j.failed_step) {}   // 本番まで進んでいない。下で、どこで失敗したかを示す
    else if (j.traced) msg.append(box("note", "この実行では、動いた処理の記録が残りませんでした。始まってすぐに止めたときや、記録できる処理が動かなかったときは残りません。"));
    else if (trace) msg.append(h("p", {cls: "sub"}, "このコマンドは、どの処理が動いたかを記録できない種類です(記録できるのは、Pythonのファイルやモジュール、Node.jsのファイル、記録用の写しでビルドした C++ と Rust)。出力だけを表示しました。"));
    if (before) msg.append(h("p", {cls: "sub"}, `この実行は記録用の写し(${j.copy ? j.copy.dest : "ツールの作業フォルダ"})の中で行いました。結果のファイルは写しの中にあります。`));
    if (j.status !== "ok" && j.status !== "stopped") msg.prepend(act("Copilotに直してもらう文を作る", err, async () => {
      const area = h("textarea", {"aria-label": "Copilotに渡す文"}); area.value = (await api("ai_message", {job: j.job})).text;
      msg.replaceChildren(box("warn", "エラーの内容と、関係するコードを含みます。社外に出してよいかを確かめてから貼ってください。"), area,
        h("div", {cls: "row"}, h("button", {cls: "primary", onclick: () => copy(area.value, area)}, "コピー"), h("button", {onclick: () => go("apply")}, "回答を受け取ったら「反映する」へ")));
    }, "primary", "作っています…"));
    if (before && j.failed_step && j.status !== "stopped") msg.prepend(box("error", `記録用の写しで「${j.failed_step}」に失敗しました。計測を入れたことで通らなくなった可能性もあります。`),
      h("div", {cls: "row"}, h("button", {onclick: () => run(n, true, null)}, "C++・Rustは記録せずに実行")));
  }
  await draw();
  return [h("section", {cls: "card"}, h("h1", {}, "書き間違いを調べる"), h("p", {cls: "sub"}, "コードは実行しません。Pythonは文法全体を、ほかの言語はかっこや文字列の閉じ忘れを調べます。"),
      act("調べる", syn, async () => {
        const r = await api("syntax", {project: state.project});
        syn.replaceChildren(r.errors.length ? box("error", `書き間違いが${r.errors.length}か所あります。\n` + r.errors.map(e => `${e.path} ${e.line}行目: ${e.message}`).join("\n"))
          : box("okbox", `${r.count}個のファイルに問題は見つかりませんでした。`));
      }, "primary", "調べています…"), syn),
    h("section", {cls: "card"}, h("h2", {}, "動かして確かめる"), h("p", {cls: "sub"}, "登録したコマンドだけを、「実行」を押したときに動かします。計算結果が正しいかは、答えの分かっているケースで確かめてください。"),
      h("label", {cls: "check"}, record, h("span", {}, "どの処理が動いたかも記録する ", h("span", {cls: "sub"}, "(Python・Node.js・C++・Rust のプログラム。記録のぶん、少し遅くなることがあります)"))),
      list, out, runArea, offer,
      h("details", {cls: "more2"}, h("summary", {}, "自分でコマンドを書く"), h("p", {cls: "sub"}, "{python} は、このツールを動かしているPythonに置き換わります。"),
        h("div", {cls: "row end"}, field("名前", name), field("コマンド", cmd), field("制限時間(秒)", limit), act("登録する", out, async () => {
          await add({name: name.value, command: cmd.value, timeout: +limit.value}); name.value = cmd.value = ""; }))))];
}
