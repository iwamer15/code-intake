/* ---- 反映する ---- */
async function readText(file) {
  const buf = await file.arrayBuffer();
  try { return new TextDecoder("utf-8", {fatal: true}).decode(buf); }
  catch { try { return new TextDecoder("shift_jis", {fatal: true}).decode(buf); }
    catch { throw new Error("文字コードを判別できません(UTF-8とCP932に対応しています)。"); } }
}
/* 画面からコピーすると ``` が消えることがある。書式つきの内容が残っていれば、コードの範囲を復元する */
function fromHtml(html) {
  const doc = new DOMParser().parseFromString(html, "text/html"), out = [];
  if (!doc.querySelector("pre")) return "";
  const walk = n => {
    if (n.nodeType === 3) { out.push(n.nodeValue.replace(/\s*\n\s*/g, " ")); return; }
    if (n.nodeType !== 1 || /^(script|style|button|svg)$/i.test(n.tagName)) return;
    if (n.tagName === "PRE") {
      const c = n.querySelector("code") || n, lang = (/(?:language|lang)-([\w#+]+)/.exec(c.className + " " + n.className) || [])[1] || "";
      for (const b of c.querySelectorAll("br")) b.replaceWith("\n");
      const text = c.textContent.replace(/\u00a0/g, " ").replace(/\n$/, "");
      out.push("\n```" + lang + "\n" + text + "\n```\n");
      return;
    }
    if (n.tagName === "BR") { out.push("\n"); return; }
    const block = /^(p|div|li|h[1-6]|tr|ul|ol|table|section|blockquote)$/i.test(n.tagName);
    if (block) out.push("\n");
    n.childNodes.forEach(walk);
    if (block) out.push("\n");
  };
  walk(doc.body);
  return out.join("").replace(/\n{3,}/g, "\n\n").trim();
}
function applyTab() {
  const root = h("div", {css: {height: "100%"}});
  start();
  return [root];

  function start(message, kept) {
    const out = h("div");
    let filename = "";
    const name = h("span", {cls: "sub"});
    const text = h("textarea", {cls: "paste", "aria-label": "Copilotの回答を貼り付ける欄", spellcheck: false, placeholder: "ここに Copilot の回答を貼り付けると(Ctrl+V)、すぐに読み取ります。説明文が混ざっていても、複数のファイルが入っていてもかまいません。",
      oninput: () => { filename = ""; name.textContent = ""; },
      onpaste: e => {
        if (text.value.trim() && !(text.selectionStart === 0 && text.selectionEnd === text.value.length)) return;
        const plain = e.clipboardData.getData("text/plain"), html = e.clipboardData.getData("text/html");
        const rich = html && !/^\s*(```|~~~)/m.test(plain) ? fromHtml(html) : "";
        e.preventDefault(); text.value = rich || plain; run();
      }});
    const read = async () => {
      if (!text.value.trim()) throw new Error("Copilotの回答を貼り付けてください。");
      const r = await api("intake", {project: state.project, text: text.value, filename});
      await review(r.blocks, text.value);
    };
    const go1 = act("読み取る", out, read, "primary", "読み取っています…");
    const run = () => go1.click();
    async function load(f) {
      if (!f) return;
      if (/\.zip$/i.test(f.name)) { await loadZip(f); return; }
      text.value = await readText(f); filename = f.name; name.textContent = f.name; run();
    }
    async function loadZip(f) {
      if (f.size > 50e6) throw new Error("ZIPが大きすぎます(上限50MB)。");
      const url = await new Promise((ok, ng) => { const r = new FileReader(); r.onload = () => ok(r.result); r.onerror = ng; r.readAsDataURL(f); });
      out.replaceChildren(busy("ZIPの中を調べています…"));
      const z = await api("zip_open", {project: state.project, data: url.slice(url.indexOf(",") + 1)});
      root.replaceChildren(h("div", {cls: "row"}, h("button", {cls: "quiet", onclick: () => start()}, "← 受け取りに戻る")), zipCard(z, f.name));
    }
    const take = f => load(f).catch(e => out.replaceChildren(failed(e)));
    const file = h("input", {type: "file", hidden: true, onchange: () => { take(file.files[0]); file.value = ""; }});
    const card = h("section", {cls: "card", ondragover: e => { e.preventDefault(); card.classList.add("drop"); }, ondragleave: e => { if (!card.contains(e.relatedTarget)) card.classList.remove("drop"); },
      ondrop: e => { e.preventDefault(); card.classList.remove("drop"); take(e.dataTransfer.files[0]); }},
      h("h1", {}, "Copilotの回答を受け取る"), h("p", {cls: "sub"}, "どのファイルの、どの関数を置き換えるかを自動で探します。「反映する」を押すまで、ファイルは変わりません。ファイルやZIPは、ここに落としても読み取れます。"), text, file,
      h("div", {cls: "row"}, go1, h("button", {onclick: () => file.click()}, "ファイルやZIPを選ぶ…"), state.reply ? h("button", {onclick: () => { text.value = state.reply; run(); }}, "サンプルの回答を入れる") : null, name), out);
    if (kept) text.value = kept;
    root.replaceChildren(put(h("div", {cls: "stack"}), [message, card]));
    setTimeout(() => { text.focus({preventScroll: true}); if (kept) text.select(); }, 0);
  }

  /* 回答の全ファイルをまとめて確かめる */
  async function review(blocks, source) {
    const usage = blocks.filter(b => b.usage && !b.path_hint), parts = blocks.filter(b => !usage.includes(b))
      .map(b => ({b, path: b.target, mode: "sections", skip: false}));
    const left = h("section", {cls: "pane", "aria-label": "変更の一覧"}), right = h("section", {cls: "pane", "aria-label": "変更の中身"});
    let files = [], dec = {}, current = 0, result = null, timer = 0, turn = 0, show = "flow", composing = false;
    // 置き場所を1つ変えても、ほかのファイルで決めた内容は残す
    const keyOf = (f, it) => [f.path, f.parts[0]?.mode, it.id, it.label].join("\n"), candsOf = it => it.candidates.map(c => c.label).join("\n");
    const back = () => {
      const now = [...root.childNodes];
      start(null, source);
      toast("受け取る画面に戻りました", () => root.replaceChildren(...now));
    };
    right.addEventListener("compositionstart", () => { composing = true; });
    right.addEventListener("compositionend", () => { composing = false; });
    root.replaceChildren(h("div", {cls: "panes two"}, left, right));
    await first();
    async function first() {
      left.replaceChildren(h("div", {cls: "head"}, h("button", {cls: "quiet", onclick: back}, "← 受け取りに戻る")));
      right.replaceChildren(busy("置き場所を探しています…"));
      try { await plan(); } catch (e) { right.replaceChildren(h("div", {cls: "body"}, failed(e, first))); }
    }

    async function plan(keep) {
      const bad = parts.filter(p => !p.skip && !p.path);
      const ready = parts.filter(p => !p.skip && p.path);
      const r = ready.length ? await api("plan_many", {project: state.project, parts: ready.map(p => ({path: p.path, code: p.b.code, language: p.b.language, mode: p.mode, index: p.b.index}))}) : {files: []};
      const chosen = new Map();
      files.forEach((f, i) => { if (f.plan) for (const it of f.plan.items) if (dec[i][it.id]) chosen.set(keyOf(f, it), {d: dec[i][it.id], cands: candsOf(it)}); });
      files = [...bad.map(p => ({path: "", parts: [p], error: ""})), ...r.files.map(f => ({...f, parts: ready.filter(p => f.blocks.includes(p.b.index))}))];
      dec = {};
      files.forEach((f, i) => { if (f.plan) { dec[i] = {}; for (const it of f.plan.items) if (it.status !== "same") {
        const was = chosen.get(keyOf(f, it));
        dec[i][it.id] = was && was.cands === candsOf(it) ? was.d : {decision: it.decision, candidate: it.choice, ack: false, text: null}; } } });
      if (!keep) current = Math.max(0, files.findIndex((f, i) => todo(f, i)));
      current = Math.min(current, Math.max(0, files.length - 1));
      changed();
      drawRight();
    }
    function waiting(f, i) { return f.plan ? f.plan.items.filter(it => { const d = dec[i][it.id]; return d && (!d.decision || d.decision === "accept" && (d.candidate === null || it.omissions.length && !d.ack && d.text === null)); }) : []; }
    function todo(f, i) { return !f.plan || waiting(f, i).length > 0; }
    function changed() {
      result = null; turn++; drawLeft();
      clearTimeout(timer);
      const open = files.filter(todo).length;
      if (!files.length || open) return;
      timer = setTimeout(check, 250);
    }
    const items = () => files.map((f, i) => ({plan: f.plan.plan, decisions: dec[i]}));
    async function check() {
      const mine = ++turn;
      try { const r = await api("preview_many", {items: items()}); if (mine !== turn) return; result = {...r, ok: true}; }
      catch (e) { if (mine !== turn) return; result = {ok: false, error: e.message, none: e.code === "nothing"}; }
      drawLeft();
      if (!composing) keepTyping(() => drawRight(true));
    }
    /* 入力の途中で描き直しても、カーソルの位置を保つ */
    function keepTyping(draw) {
      const t = document.activeElement, id = right.contains(t) && t.dataset.item;
      if (!id) return draw();
      const at = [t.selectionStart, t.selectionEnd], top = t.scrollTop;
      draw();
      const n = right.querySelector(`[data-item="${CSS.escape(id)}"]`);
      if (n) { n.focus({preventScroll: true}); n.setSelectionRange(...at); n.scrollTop = top; }
    }
    function pickFile(i) {
      current = i; drawLeft(); drawRight();
      if (slim.matches) { right.scrollIntoView({block: "start"}); right.querySelector("h2").focus({preventScroll: true}); }
    }
    function skipped() {
      const gone = parts.filter(p => p.skip), err = h("div");
      return gone.length ? h("details", {open: !files.length, css: {"margin-top": "var(--sp-4)"}}, h("summary", {cls: "sub"}, `反映しないことにしたもの(${gone.length}件)`),
        gone.map(p => h("div", {cls: "row"}, h("span", {cls: "mono"}, p.path || "置き場所が決まっていないもの"), act("反映に戻す", err, async () => { p.skip = false; await plan(true); }))), err) : null;
    }
    function drawLeft() {
      const held = left.contains(document.activeElement) && document.activeElement.classList.contains("pick");
      const out = h("div"), open = files.reduce((n, f, i) => n + (f.plan ? waiting(f, i).length : 1), 0);
      const list = files.map((f, i) => {
        const its = f.plan ? f.plan.items.filter(x => x.status !== "same") : [];
        const n = f.plan ? waiting(f, i).length : 1;
        return h("button", {cls: "pick" + (i === current ? " on" : ""), "aria-current": i === current ? "true" : null, onclick: () => pickFile(i)},
          h("div", {cls: "t"}, dot(f.parts[0]?.b.label), " ", f.path || "置き場所が決まっていません"),
          h("div", {cls: "sub"}, f.error ? "読み取りで止まっています" : f.plan && !its.length ? "今の内容と同じ" : its.slice(0, 4).map(x => x.label).join("、") + (its.length > 4 ? ` ほか${its.length - 4}` : "")),
          n ? h("span", {cls: "tag todo"}, f.plan ? `! 選ぶところ ${n}` : "! 確かめてください") : its.length ? h("span", {cls: "tag good"}, f.plan.exists ? "✓ 準備できました" : "✓ 新しいファイル") : h("span", {cls: "tag"}, "− 変更なし"));
      });
      const ok = result && result.ok;
      const apply = act("この内容で反映する", out, async () => {
        const r = await api("apply_many", {items: items(), sha: result.sha});
        done(r, result, source);
      }, "primary", "反映しています…");
      apply.disabled = !ok;
      left.replaceChildren(h("div", {cls: "head"}, h("div", {cls: "bar"}, h("h2", {}, `${files.length}個のファイル`), h("span", {cls: "grow"}), h("button", {cls: "quiet", onclick: back}, "← 受け取りに戻る"))),
        h("div", {cls: "body"}, list, files.length ? null : h("p", {}, parts.length ? "反映するものがありません。" : "反映できるコードが見つかりません。コードを含む回答を貼り付けてください。"),
          skipped(),
          usage.length ? h("details", {css: {"margin-top": "var(--sp-4)"}}, h("summary", {cls: "sub"}, `動かし方の説明(${usage.length}件・反映しません)`), usage.map(u => h("pre", {}, u.code))) : null,
          h("details", {css: {"margin-top": "var(--sp-4)"}}, h("summary", {cls: "sub"}, "受け取った回答の全文"), h("pre", {}, source))),
        h("div", {cls: "foot"}, out, h("p", {cls: "sub"}, open ? `残り${open}か所を決めると、反映できます。` : !result ? "仕上がりを確かめています…" : ok ? "今の内容を控えてから書き込むので、元に戻せます。" : result.none ? "「使う」にした変更がありません。" : result.error), apply));
      rove(left.querySelector(".body"), ".pick")();
      if (held) left.querySelector(".pick.on")?.focus({preventScroll: true});
    }
    function drawRight(soft) {
      const f = files[current];
      if (!f) { right.replaceChildren(h("div", {cls: "body"}, h("p", {cls: "sub"}, parts.length ? "左の一覧から、反映に戻せます。" : "回答の中にコードがありませんでした。"))); return; }
      const held = right.contains(document.activeElement);
      const top = right.querySelector(".body")?.scrollTop || 0;
      const body = h("div", {cls: "body"}), err = h("div");
      put(body, [where(f, err), err]);
      if (f.plan) {
        for (const i of f.plan.infos) body.append(box("note", i));
        const mine = result?.ok ? {functions: result.flow.functions.filter(x => x.path === f.path), notes: result.flow.notes.filter(n => n.startsWith(f.path + " ")), unread: result.flow.unread.filter(x => x === f.path)} : null;
        if (result && !result.ok && !result.none) body.append(box("error", result.error));
        const its = f.plan.items.filter(x => x.status !== "same");
        const open = waiting(f, current);
        for (const it of open.length ? its : []) body.append(itemCard(f, it, dec[current][it.id]));
        if (!open.length && mine) {
          const area = h("div"), rows = result.files.find(x => x.path === f.path)?.rows || [];
          const paint = v => { show = v; area.replaceChildren(v === "flow" ? flowChanges(mine) : v === "code" ? rows.length ? diffTable(rows) : h("p", {cls: "sub"}, "このファイルに変更はありません。") : h("div", {}, its.map(it => itemCard(f, it, dec[current][it.id])))); };
          body.append(h("div", {cls: "row"}, seg([["flow", "処理の違い"], ["code", "コードの違い"], ["pick", `1つずつ選ぶ(${its.length})`]], show, paint)), area);
          paint(show);
          const here = {imports: result.imports.filter(x => x.path === f.path), callers: result.callers.filter(c => mine.functions.some(x => x.name === c.symbol || x.name.endsWith("." + c.symbol) || c.symbol.endsWith("." + x.name)))};
          body.append(impact(here));
        } else if (!open.length && !result) body.append(busy("処理の違いを読み取っています…"));
      }
      right.replaceChildren(h("div", {cls: "head"}, h("button", {cls: "quiet uplist", onclick: () => { left.scrollIntoView({block: "start"}); left.querySelector(".pick.on")?.focus({preventScroll: true}); }}, "↑ ファイルの一覧と反映のボタンへ"), h("h2", {tabIndex: -1}, f.path || "置き場所を選ぶ"), h("div", {cls: "sub"}, f.plan ? `${f.plan.language || "その他"}・${f.plan.exists ? "今あるファイル" : "新しく作るファイル"}・${f.plan.encoding} / ${f.plan.newline}` : "")), body);
      if (soft) body.scrollTop = top;
      if (held) right.querySelector("h2").focus({preventScroll: true});
    }
    /* 置き場所のファイルと、照合のしかた */
    function where(f, err) {
      const p = f.parts[0], b = p.b, box1 = h("div");
      const path = h("input", {type: "text", cls: "wide", list: "where", placeholder: "例: src/main.py"});
      path.value = p.path;
      const mode = h("select", {}, h("option", {value: "sections"}, "関数ごとに置き換える"), h("option", {value: "file"}, "ファイル全体を置き換える"));
      mode.value = p.mode;
      const redo = act("この場所で読み取る", err, async () => { if (!path.value.trim()) throw new Error("置き場所のファイルを入れてください。"); for (const q of f.parts) { q.path = path.value.trim(); q.mode = mode.value; } await plan(true); });
      put(box1, [f.error ? box("error", f.error) : null, b.warning ? box("warn", b.warning) : null,
        b.targets.length > 1 || !p.path ? h("div", {}, p.path ? null : h("p", {}, b.targets.length ? "候補から選んでください。" : "候補が見つかりません。場所を入れてください。"), b.targets.map(t => h("div", {cls: "row"}, h("button", {cls: t.path === p.path ? "on" : "", "aria-pressed": String(t.path === p.path), onclick: () => { path.value = t.path; redo.click(); }}, t.path), h("span", {cls: "sub"}, t.basis)))) : null,
        h("div", {cls: "row end"}, field("置き場所のファイル", path), h("datalist", {id: "where"}, state.files.map(x => h("option", {value: x}))), field("反映のしかた", mode), redo,
          h("button", {cls: "quiet", onclick: () => { for (const q of f.parts) q.skip = true; plan(true).catch(e => err.replaceChildren(failed(e))); toast(`${p.path || "このコード"} を反映しないことにしました`, async () => { for (const q of f.parts) q.skip = false; await plan(true); }); }}, "このファイルは反映しない")),
        f.plan ? null : h("pre", {}, b.code)]);
      return !f.plan || b.warning ? box1 : h("details", {}, h("summary", {cls: "sub"}, "置き場所や反映のしかたを変える"), box1);
    }
    function itemCard(f, it, d) {
      const card = h("div", {cls: "item"}), diff = h("div"), tag = h("span", {cls: "tag"});
      const set = fn => { fn(); draw(); changed(); if (!waiting(f, current).length) drawRight(true); };
      const yes = h("button", {onclick: () => set(() => { d.decision = "accept"; })}, "使う"), no = h("button", {onclick: () => set(() => { d.decision = "reject"; })}, "使わない");
      const many = it.candidates.length > 1 || it.choice === null;
      const radios = many ? h("div", {role: "radiogroup", "aria-label": "置き場所"}, it.candidates.map(c => h("label", {cls: "place"},
        h("input", {type: "radio", name: `c${f.path}${it.id}`, checked: d.candidate === c.id, onchange: () => set(() => { d.candidate = c.id; d.decision = "accept"; })}),
        h("span", {}, c.label, h("div", {cls: "sub"}, `${c.basis}・確からしさ ${Math.round(c.score * 100)}%`))))) : null;
      const ack = h("input", {type: "checkbox", checked: d.ack, onchange: () => set(() => { d.ack = ack.checked; })});
      const edit = h("textarea", {"aria-label": `${it.label} の内容を編集`, "data-item": String(it.id), hidden: d.text === null, spellcheck: false, oninput: () => { d.text = edit.value; changed(); }});
      edit.value = d.text ?? it.text;
      const eb = h("button", {onclick: () => { edit.hidden = !edit.hidden; eb.textContent = edit.hidden ? "内容を編集" : "編集欄を閉じる"; if (!edit.hidden) edit.focus(); }}, d.text === null ? "内容を編集" : "編集欄を閉じる");
      function draw() {
        const c = it.candidates.find(x => x.id === d.candidate), need = !d.decision || d.decision === "accept" && !c;
        tag.textContent = need ? "! 選んでください" : d.decision === "reject" ? "− 使わない" : c.action === "insert" ? "新しく加える" : "置き換える";
        tag.className = "tag" + (need ? " todo" : "");
        card.className = "item" + (d.decision === "reject" ? " off" : "");
        for (const [x, v] of [[yes, "accept"], [no, "reject"]]) { x.className = d.decision === v ? "on" : ""; x.setAttribute("aria-pressed", String(d.decision === v)); }
        diff.replaceChildren(c ? diffTable(c.rows) : h("pre", {}, it.text));
      }
      put(card, [h("div", {cls: "bar"}, h("h3", {}, `${it.kindLabel} ${it.label}`), tag, h("span", {cls: "grow"}), yes, no, eb),
        it.warnings.map(w => box("warn", w)),
        it.omissions.length ? box("warn", "途中が省略されています。このままでは、今の処理が消えます。「内容を編集」で補うか、Copilotに「省略せずに全部書いて」と頼み直してください。",
          h("ul", {}, it.omissions.map(o => h("li", {}, h("code", {}, o.text)))), h("label", {cls: "check"}, ack, "省略ではない(このまま使う)")) : null, radios, edit, diff]);
      draw();
      return card;
    }
  }
  function done(r, result, source) {
    changedProject();
    const out = h("div");
    const first = result.flow.functions.find(f => f.change !== "なくなる");
    root.replaceChildren(h("div", {cls: "stack"}, h("section", {cls: "card"}, h("h1", {tabIndex: -1}, "✓ 反映しました"), h("ul", {}, r.paths.map(p => h("li", {cls: "mono"}, p))),
      h("div", {cls: "row"}, h("button", {cls: "primary", onclick: () => go("verify")}, "動くか確かめる"),
        first ? h("button", {onclick: () => go("flow", `${first.path}#${first.name}`)}, "変わった後の流れを見る") : null,
        undoButton(r.apply, out, () => { changedProject(); start(box("okbox", "反映する前の状態に戻しました。受け取った回答は、下に残っています。"), source); }), h("button", {onclick: () => start()}, "続けて受け取る")), out),
      h("section", {cls: "card"}, h("h2", {}, "変わった処理"), flowChanges(result.flow, {path: true}))));
    root.querySelector("h1").focus({preventScroll: true});
    $("main").scrollTop = 0;
  }
}
