function zipCard(z, name) {
  const out = h("div"), body = h("div"), final = h("div");
  const map = h("select", {"aria-label": "置き方", onchange: async () => {
    const m = z.mappings[map.value]; out.replaceChildren(); final.replaceChildren();
    try { draw(await api("zip_classify", {zip: z.zip, strip: m.strip, dest: m.dest})); }
    catch (e) { body.replaceChildren(); out.replaceChildren(box("error", e.message)); }
  }}, z.mappings.map((m, i) => h("option", {value: String(i)}, m.label)));
  let picks = {}, removes = new Set();
  function draw(r) {
    picks = {}; removes = new Set();
    const group = (title, list, row) => list.length ? h("details", {open: list.length <= 30 && title !== "同一"},
      h("summary", {}, `${title}(${list.length}件)`), h("table", {cls: "list"}, h("tbody", {}, list.map(row)))) : null;
    const file = e => {
      const review = h("div"), err = h("div"), p = picks[e.path] = {path: e.path, on: true};
      const c = h("input", {type: "checkbox", checked: true, onchange: () => { p.on = c.checked; final.replaceChildren(); }});
      const open = mode => act(mode === "file" ? "全体の差分" : "関数ごとに選ぶ", err, async () => {
        const plan = await api("zip_plan", {zip: z.zip, path: e.path, mode});
        final.replaceChildren();
        review.replaceChildren(planView(plan, {label: "この選択を使う", apply: async dec => {
          p.plan = plan.plan; p.decisions = JSON.parse(JSON.stringify(dec)); c.checked = p.on = true; final.replaceChildren();
          review.replaceChildren(box("okbox", "選択を記録しました。最後にまとめて適用します。")); }}));
      });
      return h("tr", {}, h("td", {}, h("label", {}, c, " ", e.path), e.binary ? h("span", {cls: "sub"}, " バイナリ") : null,
        e.binary ? null : h("div", {cls: "row"}, open("file"), e.status === "changed" && e.path.endsWith(".py") ? open("sections") : null), err, review));
    };
    const by = s => r.entries.filter(e => e.status === s);
    body.replaceChildren(...[group("変更", by("changed"), file), group("新規", by("new"), file),
      group("同一", by("same"), e => h("tr", {}, h("td", {}, e.path, h("div", {cls: "sub"}, e.note)))),
      r.deletes.length ? h("details", {}, h("summary", {}, `削除候補(${r.deletes.length}件) — 選ばなければ何もしません`),
        h("p", {cls: "sub"}, "ZIPに入っていない既存のファイルです。"),
        h("table", {cls: "list"}, h("tbody", {}, r.deletes.map(p => h("tr", {}, h("td", {}, h("label", {},
          h("input", {type: "checkbox", onchange: ev => { ev.target.checked ? removes.add(p) : removes.delete(p); final.replaceChildren(); }}), " 削除する: ", p))))))) : null].filter(Boolean));
  }
  draw(z);
  return h("section", {cls: "card"}, h("h2", {}, "2. 置き方を確かめて選ぶ"), h("p", {cls: "sub"}, `${name}: ${z.count}件`
    + (z.skipped.length ? `(取り込まないもの: ${z.skipped.slice(0, 5).join("、")}${z.skipped.length > 5 ? `ほか${z.skipped.length - 5}件` : ""})` : "")),
    h("div", {cls: "row"}, map), body, final, out, h("div", {cls: "row"}, act("仕上がりを確認", out, async () => {
      const items = Object.values(picks).filter(p => p.on).map(({path, plan, decisions}) => ({path, plan, decisions}));
      const deletes = [...removes];
      const r = await api("zip_preview", {zip: z.zip, items, deletes});
      final.replaceChildren(h("h2", {}, "3. 仕上がりを確かめて適用する"),
        ...r.files.map(f => h("details", {open: r.files.length <= 3}, h("summary", {}, f.path), f.rows.length ? diffTable(f.rows) : h("p", {cls: "sub"}, "表示できる差分はありません。"),
          f.cut ? h("p", {cls: "sub"}, "長いため、途中までを表示しています。") : null)),
        ...(deletes.length ? [box("warn", "削除するファイル:\n" + deletes.join("\n"))] : []), impact(r),
        h("div", {cls: "row"}, act("まとめて適用", out, async () => applied(final,
          await api("zip_apply", {zip: z.zip, items, deletes, sha: r.sha})), "primary"), h("span", {cls: "sub"}, "1回の操作でまとめて取り消せます。")));
    }, "primary")));
}

/* ---- 最適化 ---- */
function optimizeTab() {
  const out = h("div"), area = h("div");
  const path = h("input", {type: "text", cls: "wide", list: "optfiles", placeholder: "例: src/main.py", "aria-label": "調べるファイル"});
  const list = h("datalist", {id: "optfiles"}, state.files.filter(f => f.endsWith(".py")).map(f => h("option", {value: f})));
  return [h("section", {cls: "card"}, h("h2", {}, "最適化の候補を調べる"),
    h("p", {cls: "sub"}, "重複、未使用、遅い箇所を示します。自動で直すのは未使用のimportの削除だけで、機能の変更とは別の差分にします。"),
    h("div", {cls: "row"}, path, list, act("調べる", out, async () => {
      const r = await api("optimize", {project: state.project, path: path.value});
      const parts = [h("h2", {}, `見つかったもの(${r.findings.length}件)`)];
      parts.push(r.findings.length ? h("table", {cls: "list"}, h("tbody", {}, r.findings.map(f => h("tr", {},
        h("td", {}, h("span", {cls: "tag"}, f.kind)), h("td", {}, `${f.line}行目`), h("td", {}, h("code", {}, f.text), h("div", {cls: "sub"}, f.detail))))))
        : box("okbox", "候補は見つかりませんでした。"));
      if (r.plan) parts.push(h("h2", {}, "未使用importの削除"), compareBox(r.plan), planView(r.plan, {apply: async (d, sha) =>
        applied(area, await api("apply", {plan: r.plan.plan, decisions: d, sha}))}));
      area.replaceChildren(...parts);
    }, "primary")), out), area];
}
function compareBox(plan) {
  const out = h("div"), res = h("div");
  const sel = h("select", {"aria-label": "比べるコマンド"});
  api("commands", {project: state.project}).then(r => sel.replaceChildren(...r.items.map(c => h("option", {value: c.name}, c.name))));
  return h("div", {cls: "note"}, "適用する前に、変更の前後で登録したコマンドを動かし、出力と実行時間を比べられます(プロジェクトの複製で動かします)。",
    h("div", {cls: "row"}, sel, act("前後を比べる", out, async () => {
      let c = await api("compare", {plan: plan.plan, decisions: {}, name: sel.value, repeat: 3});
      const stop = act("中止", out, () => api("compare_stop", {compare: c.compare}));
      res.replaceChildren(h("p", {}, "比べています…"), stop);
      while (c.status === "running") { await new Promise(r => setTimeout(r, 500)); c = await api("compare_status", {compare: c.compare}); }
      if (c.status !== "done") { res.replaceChildren(box("error", c.message || "中止しました。")); return; }
      const x = c.result;
      res.replaceChildren(box(x.same ? "okbox" : "warn", `${x.verdict}\n実行時間(${x.repeat}回の中央値): 変更前 ${x.before.seconds}秒 → 変更後 ${x.after.seconds}秒`),
        h("details", {}, h("summary", {}, "出力"), h("pre", {}, "変更前:\n" + x.before.log + "\n\n変更後:\n" + x.after.log)));
    })), out, res);
}

/* ---- AI接続 ---- */
async function agentTab() {
  const out = h("div"), area = h("div"), info = await api("llm");
  const url = h("input", {type: "text", cls: "wide", placeholder: "空欄なら接続なし(例: http://127.0.0.1:8080/v1)", "aria-label": "接続先URL"});
  const model = h("input", {type: "text", placeholder: "モデル名", "aria-label": "モデル名"});
  const key = h("input", {type: "text", placeholder: "APIキーの環境変数名(任意)", "aria-label": "APIキーの環境変数名"});
  url.value = info.url || ""; model.value = info.model || ""; key.value = info.key_env || "";
  const state2 = h("p", {cls: "sub"});
  const paint = i => { state2.textContent = i.connected ? `接続先: ${i.url}` + (i.local ? "" : "(社外の可能性があります。コードが送られます)") : "接続なし(既定)"; };
  paint(info);
  const task = h("textarea", {placeholder: "頼みたいこと(例: テストが通るように total を直して)", "aria-label": "頼みたいこと"});
  const steps = h("input", {type: "number", min: "1", max: "50", value: "10", "aria-label": "回数の上限"});
  const word = {thinking: "AIが考えています", approve: "承認待ち", running: "実行中", done: "完了", failed: "失敗", stopped: "中止", limit: "上限で停止"};
  async function follow(a) {
    let shown = "";
    for (;;) {
      const key = a.status + (a.pending?.id || "") + a.events.length;
      if (key !== shown) { shown = key; draw(a); }
      if (!["thinking", "running"].includes(a.status)) return;
      await new Promise(r => setTimeout(r, 700));
      a = await api("agent_status", {agent: a.agent});
    }
  }
  function draw(a) {
    const err = h("div"), p = a.pending;
    const pend = [];
    if (a.status === "approve" && p?.type === "write") pend.push(box("warn", "AIが書き込みを提案しています。内容を確かめ、適用するか却下してください。"),
      planView(p.plan, {label: "承認して適用", apply: async (d, sha) => follow(await api("agent_approve", {agent: a.agent, pending: p.id, decisions: d, sha}))}));
    if (a.status === "approve" && p?.type === "run") pend.push(box("warn", `AIが実行を求めています: ${p.name}(${p.command})`),
      h("div", {cls: "row"}, act("承認して実行", err, async () => follow(await api("agent_approve", {agent: a.agent, pending: p.id, decisions: {}})), "primary")));
    if (a.status === "approve") pend.push(h("div", {cls: "row"}, act("却下", err, async () => follow(await api("agent_reject", {agent: a.agent, pending: p.id})))));
    area.replaceChildren(h("section", {cls: "card"}, h("div", {cls: "row"}, h("h2", {}, `${word[a.status]}(${a.steps}/${a.max}回)`), h("span", {cls: "grow"}),
      ["done", "failed", "stopped", "limit"].includes(a.status) ? null : act("止める", err, async () => draw(await api("agent_stop", {agent: a.agent})))),
      h("table", {cls: "list"}, h("tbody", {}, a.events.map(e => h("tr", {}, h("td", {cls: "sub"}, e.time), h("td", {}, e.kind), h("td", {}, h("pre", {}, e.text)))))),
      ...pend, err));
  }
  return [h("section", {cls: "card"}, h("h2", {}, "接続先"), h("p", {cls: "sub"}, "OpenAI互換のローカルAPI(llama.cpp、Ollama、LM Studioなど)に接続します。APIキーそのものは保存しません。"),
      h("div", {cls: "row"}, url, model, key, act("保存", out, async () => paint(await api("save_llm", {url: url.value, model: model.value, key_env: key.value})))), state2, out),
    h("section", {cls: "card"}, h("h2", {}, "AIに頼む"), h("p", {cls: "sub"}, "AIはファイルを読み、書き込みや実行を提案します。書き込みと実行は、そのたびに承認が必要です。"),
      task, h("div", {cls: "row"}, h("span", {}, "回数の上限"), steps, act("始める", out, async () => follow(await api("agent_start", {project: state.project, task: task.value, max: +steps.value})), "primary"))),
    area];
}

/* ---- 履歴 ---- */
async function historyTab() {
  const out = h("div"), card = h("section", {cls: "card"});
  const word = {applied: "適用済み", undone: "取り消し済み", failed: "失敗(変更なし)", writing: "中断"};
  async function load() {
    const r = await api("history", {project: state.project});
    card.replaceChildren(h("h2", {}, "適用の履歴"), out, r.items.length ? h("table", {cls: "list"}, h("tbody", {}, r.items.map(x =>
      h("tr", {}, h("td", {}, x.created.replace("T", " ")), h("td", {}, x.label, h("div", {cls: "sub"}, x.files.join("、"))),
        h("td", {}, word[x.status]), h("td", {}, ["applied", "writing"].includes(x.status) ? undoButton(x.id, out, () => { changedProject(); return load(); }) : null)))))
      : h("p", {cls: "sub"}, "まだ適用したものはありません。"));
  }
  await load();
  return [card];
}


/* ---- 確かめる ---- */
const verifyTrace = {on: true};
async function verifyTab() {
  const out = h("div"), syn = h("div"), runArea = h("div"), list = h("div"), offer = h("div");
  let items = (await api("commands", {project: state.project})).items;
  const save = async next => { items = (await api("save_commands", {project: state.project, items: next})).items; await draw(); };
  const name = h("input", {type: "text", placeholder: "名前(例: 単体テスト)", "aria-label": "名前"});
  const cmd = h("input", {type: "text", cls: "wide", placeholder: "例: {python} -m unittest", "aria-label": "コマンド"});
  const limit = h("input", {type: "number", min: "1", max: "3600", "aria-label": "制限時間(秒)", css: {width: "90px"}});
  limit.value = "120";
  async function draw() {
    list.replaceChildren(items.length ? h("table", {cls: "list"}, h("tbody", {}, items.map(c => h("tr", {}, h("td", {}, c.name),
      h("td", {}, h("code", {cls: "mono"}, c.command)), h("td", {cls: "sub"}, `${c.timeout}秒まで`),
      h("td", {}, h("div", {cls: "row", css: {margin: "0"}}, act("実行", out, () => start(c.name), "primary"), act("登録を消す", out, () => save(items.filter(x => x !== c)), "quiet")))))))
      : h("p", {cls: "sub"}, "まだ登録がありません。下の候補から選ぶか、コマンドを入れて登録してください。"));
    const more = (await api("suggest_commands", {project: state.project})).items;
    offer.replaceChildren(more.length ? h("table", {cls: "list"}, h("tbody", {}, more.map(c => h("tr", {}, h("td", {}, c.name, h("div", {cls: "sub"}, `${c.lang}・${c.why}`)), h("td", {}, h("code", {cls: "mono"}, c.command)),
      h("td", {}, act("登録する", out, () => save([...items, {name: c.name, command: c.command, timeout: c.timeout}]))))))) : h("p", {cls: "sub"}, "ほかの候補はありません。"));
  }
  const record = h("input", {type: "checkbox", checked: verifyTrace.on, onchange: () => { verifyTrace.on = record.checked; }});
  const word = {running: "実行中", ok: "成功", failed: "失敗", timeout: "時間切れで停止", stopped: "中止"};
  // C++ / Rust を含むときは、記録用の写しで先に動かすビルドを選んでもらう
  async function start(n) {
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
      picks.length ? h("div", {}, picks.map(p => h("label", {cls: "check"}, p.box, h("span", {css: {"min-width": "0"}}, p.c.name, " ", h("code", {cls: "mono sub", css: {"overflow-wrap": "anywhere"}}, p.c.command), p.c.build ? h("span", {cls: "sub"}, " ビルドらしいもの") : null))))
        : h("p", {cls: "sub"}, "ほかに登録したコマンドがありません。ビルドが要るときは、先にビルドのコマンドを登録してください。"),
      box("note", `記録用の写し: ${plan.copy}\n結果のファイル(CSVなど)は、写しの中にできます。`),
      h("div", {cls: "row"}, h("button", {cls: "primary", onclick: () => run(n, true, picks.filter(p => p.box.checked).map(p => p.c.name))}, "ビルドしてから記録して実行"),
        h("button", {onclick: () => run(n, true, null)}, `${langs}は記録せずに実行`)), pane));
    runArea.scrollIntoView({block: "nearest"});
  }
  async function run(n, trace, before) {
    let j;
    try { j = await api("run", {project: state.project, name: n, trace, native: !!before, before: before || []}); }
    catch (e) { runArea.replaceChildren(h("section", {cls: "card"}, box("error", e.message))); return; }
    const log = h("pre", {tabIndex: 0}), head = h("div"), err = h("div"), msg = h("div"), now = h("div");
    const stop = act("中止", err, async () => { await api("stop", {job: j.job}); });
    runArea.replaceChildren(h("section", {cls: "card"}, head, now, stop, err, log, msg));
    runArea.scrollIntoView({block: "nearest"});
    const paint = () => { head.replaceChildren(h("div", {cls: j.status === "ok" ? "okbox" : j.status === "running" ? "note" : "error"}, `${n}${j.step && j.status === "running" ? `(${j.step})` : ""}: ${word[j.status]}(${j.seconds}秒${j.code === null ? "" : `、終了コード${j.code}`})`));
      log.textContent = j.log || "(出力なし)";
      // いま動いている処理を、外側から順に
      now.replaceChildren(j.status === "running" && j.now && j.now.length ? h("div", {cls: "note"}, "いま動いている処理: ",
        j.now.map((x, i) => [i ? " → " : "", h("b", {}, title(x))])) : ""); };
    paint();
    const copied = j.copy;
    while (j.status === "running") { await new Promise(r => setTimeout(r, 400)); j = await api("job", {job: j.job}); paint(); log.scrollTop = log.scrollHeight; }
    stop.hidden = true;
    j.copy = copied;
    changedProject();
    if (j.traced) msg.append(h("div", {cls: "row"}, h("button", {cls: j.status === "ok" ? "primary" : "", onclick: () => go("flow")}, "流れの画面で、実際に動いた処理を見る"),
      h("span", {cls: "sub"}, "どの処理が何回動き、どこで止まったかを、流れに重ねて表示します。")));
    else if (trace) msg.append(h("p", {cls: "sub"}, "このコマンドは、どの処理が動いたかを記録できない種類です(記録できるのは、Pythonのファイルやモジュール、Node.jsのファイル、記録用の写しでビルドした C++ と Rust)。出力だけを表示しました。"));
    if (before && j.failed_step) msg.prepend(box("error", `記録用の写しで「${j.failed_step}」に失敗しました。計測を入れたことで通らなくなった可能性もあります。`),
      h("div", {cls: "row"}, h("button", {onclick: () => run(n, true, null)}, "C++・Rustは記録せずに実行")));
    if (before) msg.append(h("p", {cls: "sub"}, `この実行は記録用の写し(${j.copy ? j.copy.dest : "ツールの作業フォルダ"})の中で行いました。結果のファイルは写しの中にあります。`));
    if (j.status !== "ok") msg.prepend(act("Copilotに直してもらう文を作る", err, async () => {
      const area = h("textarea", {"aria-label": "AIに渡す文面"}); area.value = (await api("ai_message", {job: j.job})).text;
      msg.replaceChildren(box("warn", "エラーの内容と、関係するコードを含みます。社外に出してよいかを確かめてから貼ってください。"), area,
        h("div", {cls: "row"}, h("button", {cls: "primary", onclick: () => copy(area.value, area)}, "コピー"), h("button", {onclick: () => go("apply")}, "回答を受け取ったら「反映する」へ")));
    }, "primary"));
  }
  await draw();
  return [h("section", {cls: "card"}, h("h1", {}, "書き間違いを調べる"), h("p", {cls: "sub"}, "コードは実行しません。Pythonは文法全体を、ほかの言語はかっこや文字列の閉じ忘れを調べます。"),
      act("調べる", syn, async () => {
        const r = await api("syntax", {project: state.project});
        syn.replaceChildren(r.errors.length ? box("error", r.errors.map(e => `${e.path} ${e.line}行目: ${e.message}`).join("\n"))
          : box("okbox", `${r.count}個のファイルに問題は見つかりませんでした。`));
      }, "primary"), syn),
    h("section", {cls: "card"}, h("h2", {}, "動かして確かめる"), h("p", {cls: "sub"}, "登録したコマンドだけを、「実行」を押したときに動かします。計算結果が正しいかは、答えの分かっているケースで確かめてください。"),
      h("label", {cls: "check"}, record, h("span", {}, "どの処理が動いたかも記録する ", h("span", {cls: "sub"}, "(Python・Node.js・C++・Rust のプログラム。記録のぶん、少し遅くなることがあります)"))),
      list, out, h("h3", {css: {"margin-top": "16px"}}, "このプロジェクトで使えそうなもの"), offer,
      h("details", {css: {"margin-top": "10px"}}, h("summary", {}, "自分でコマンドを書く"), h("p", {cls: "sub"}, "{python} は、このツールを動かしているPythonに置き換わります。"),
        h("div", {cls: "row"}, name, cmd, limit, h("span", {cls: "sub"}, "秒まで"), act("登録する", out, async () => {
          await save([...items, {name: name.value, command: cmd.value, timeout: +limit.value}]); name.value = cmd.value = ""; })))), runArea];
}
