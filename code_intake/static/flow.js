/* ---- 流れを見る ---- */
const flowLast = {};   // 読み直しても、見ていた場所に戻れるようにする
// at: 開く処理の id。{run: true} なら、記録した実行が始まった所
async function flowTab(at) {
  const focus = typeof at === "string" ? at : "";
  const root = h("div", {cls: "panes three", "data-show": "story"}, h("div", {}), busy("プログラムを読んでいます。ファイルが多いと、初回だけ少し時間がかかります…"));
  // 狭い画面では区画を1つずつ見せる。どれを見せるかを切り替える帯
  const nav = h("div", {cls: "panenav", role: "group", "aria-label": "見る区画"});
  const narrow = () => matchMedia("(max-width: 1100px)").matches;
  function showPane(which) {
    root.dataset.show = which;
    drawNav();
    if (narrow()) { const p = {entry: left, story: mid, detail: right}[which]; (p.querySelector(".pick.on, .story .on") || p.querySelector("h1, h2, input"))?.focus({preventScroll: true}); }
  }
  function drawNav() {
    const s = view.story, cur = root.dataset.show;
    const b = (id, label, sub, extra) => h("button", {cls: "p-" + id + (cur === id ? " on" : ""), "aria-pressed": String(cur === id), onclick: () => showPane(cur === id && id === "entry" ? "story" : id), ...extra},
      h("span", {cls: "k"}, label), sub ? h("span", {cls: "v"}, sub) : null);
    nav.replaceChildren(b("entry", "始まり", s ? s.entry.title : "", {"aria-expanded": String(cur === "entry")}), b("story", "順番", s ? `${s.rows.length}個` : ""),
      b("detail", "中身", view.name || "未選択"));
  }
  const last = flowLast[state.project] || (flowLast[state.project] = {});
  const view = {mode: last.mode || "story", entry: "", id: "", code: false, left: "entry", data: null, story: null, run: null, show: true,
    facts: innerWidth > 1360 && innerHeight > 820};   // 概要の表を開いておくか。小さい画面では1行にたたむ
  const left = h("section", {cls: "pane", "aria-label": "始まりの一覧"}), mid = h("section", {cls: "pane", "aria-label": "処理の順番"}),
    right = h("section", {cls: "pane", "aria-label": "処理の中身"});

  let markOn = () => {};   // 選んでいる処理に印を付ける。中央を描くたびに差し替わる

  async function load() {
    [view.data, view.run] = await Promise.all([api("flow", {project: state.project}), api("flow_run", {project: state.project}).then(r => r.run)]);
    root.replaceChildren(left, mid, right);
    // 重ねて開いた「始まり」は、外を押すと閉じる(2列のとき)
    root.addEventListener("click", e => { if (root.dataset.show === "entry" && !left.contains(e.target) && !matchMedia("(max-width: 900px)").matches) showPane("story"); }, true);
    left.addEventListener("keydown", e => { if (e.key === "Escape" && root.dataset.show === "entry") showPane("story"); });
    const d = view.data;
    drawLeft();
    detailEmpty();
    if (!d.files.length) {
      mid.replaceChildren(h("div", {cls: "body"}, h("h2", {}, "読み取れるプログラムがありません"),
        h("p", {}, "対応しているのは Python、C/C++、C#、HTML、CSS、JavaScript(JSX・React・Node.js)、TypeScript、Rust です。「AIに頼む」から新しく作ることもできます。"), h("button", {cls: "primary", onclick: () => go("ask")}, "AIに頼む")));
      return;
    }
    // 起動用ファイルがあればそれを、なければ最も多くの処理が動くものを最初に開く
    // 記録へ案内されたときと、新しい記録を初めて見るときは、実際に動いた始まりを開く
    const ran = view.run && !focus && (at?.run || last.run !== view.run.at) && d.entries.find(e => e.id === view.run.entry);
    if (ran) { last.entry = ran.id; if (!view.run.funcs[last.id]) last.id = ""; }
    last.run = view.run?.at;
    const again = focus || (d.files.some(f => f.funcs.some(x => x.id === last.id)) ? last.id : "");
    const first = d.entries.find(e => e.id === last.entry) || d.entries.find(e => e.kind === "起動用ファイル" && e.size) || d.entries.filter(e => e.rank < 9).reduce((a, e) => !a || e.size > a.size ? e : a, null) || d.entries[0];
    if (first) { await openEntry(first.id, false, again, !!focus); if (ran) left.querySelector(".pick.on")?.scrollIntoView({block: "nearest"}); } else { view.left = "file"; drawLeft(); mid.replaceChildren(h("div", {cls: "body"}, h("h2", {}, "始まりの場所が見つかりません"), h("p", {}, "部品だけのプロジェクトと思われます。左のファイルから、処理を1つ選んでください。"))); if (again) await openFunc(again, !focus); }
  }

  /* 左: 始まり・ファイル・検索 */
  function drawLeft() {
    const d = view.data, list = h("div"), ready = rove(list, ".pick, summary");
    const find = h("input", {type: "search", placeholder: "名前や説明で探す", "aria-label": "処理を探す", cls: "full", oninput: () => fill()});
    const tab = seg([["entry", "始まり"], ["file", "ファイル"]], view.left, v => { view.left = v; find.value = ""; fill(); });
    function fill() {
      const q = find.value.trim().toLowerCase();
      if (view.left === "entry") {
        const shown = d.entries.filter(e => !q || (e.title + " " + e.path + " " + e.doc).toLowerCase().includes(q)), kinds = [...new Set(shown.map(e => e.kind))];
        list.replaceChildren(shown.length ? "" : h("p", {cls: "sub"}, "見つかりません。"), ...kinds.flatMap(k => [h("div", {cls: "group"}, {起動用ファイル: "ダブルクリックで始まるもの", プログラム: "プログラムとして始まるもの", 画面: "ブラウザで開くもの"}[k] || k),
          ...shown.filter(e => e.kind === k).map(e => h("button", {cls: "pick" + (e.id === view.entry ? " on" : ""), "aria-current": e.id === view.entry ? "true" : null, onclick: () => openEntry(e.id, true)},
            h("div", {cls: "t"}, e.title), e.doc ? h("div", {}, e.doc) : null, h("div", {cls: "sub"}, e.path === e.title ? "" : [h("span", {cls: "mono"}, e.path), "・"], e.size ? `動く処理 ${e.size}個` : "動く処理は見つからない")))]));
        ready();
        return;
      }
      const rows = [];
      for (const f of d.files) {
        const hit = f.funcs.filter(x => !q || (f.path + " " + x.name + " " + x.doc + " " + x.gloss).toLowerCase().includes(q));
        if (q && !hit.length && !f.path.toLowerCase().includes(q)) continue;
        rows.push(h("details", {cls: "tree", open: !!q && rows.length < 20 || f.funcs.some(x => x.id === view.id)}, h("summary", {}, dot(f.lang), " ", h("span", {cls: "mono"}, f.path),
          h("div", {cls: "sub"}, f.error ? `読み取れません: ${f.error.message}` : f.doc || `${f.lang}・処理${f.count}個`)),
          hit.map(x => h("button", {cls: "pick" + (x.id === view.id ? " on" : ""), "data-func": x.id, onclick: () => openFunc(x.id)}, h("div", {}, title({...x, path: f.path})),
            h("div", {cls: "sub mono"}, x.name, x.reached ? null : h("span", {cls: "tag"}, "呼ばれている所が見つからない")))) ));
      }
      list.replaceChildren(...(rows.length ? rows : [h("p", {cls: "sub"}, "見つかりません。")]));
      ready();
    }
    left.replaceChildren(h("div", {cls: "head tight"}, tab, find), h("div", {cls: "body"}, list, d.cut ? box("note", "ファイルが多いため、一部だけを読みました。") : null));
    fill();
  }

  /* 中央: 起動から順に */
  // func: 最初に開く処理。後から開き直すと、その間に押した処理を上書きしてしまうので、ここで1回だけ開く
  async function openEntry(id, picked, func, show) {
    const held = left.contains(document.activeElement);
    view.entry = id; view.left = "entry"; drawLeft();
    if (held) left.querySelector(".pick.on")?.focus({preventScroll: true});
    if (picked) { last.id = ""; showPane("story"); }
    last.entry = id;
    mid.replaceChildren(busy("順番をたどっています…"));
    let story;
    try { story = await api("flow_story", {project: state.project, entry: id}); }
    catch (e) { if (view.entry === id) mid.replaceChildren(h("div", {cls: "body"}, failed(e, () => openEntry(id, picked, func, show)))); return; }
    if (view.entry !== id) return;   // 待っている間に、別の始まりが選ばれた
    view.story = story;
    drawMid();
    drawNav();
    const first = func || view.story.rows[0]?.id;
    if (first) await openFunc(first, !show);
  }
  function drawMid() {
    const s = view.story, body = h("div", {cls: "body"}), ready = rove(body, "[data-id]");
    markOn = () => { for (const e of body.querySelectorAll("[data-id]")) { const on = e.dataset.id === view.id; e.classList.toggle("on", on); on ? e.setAttribute("aria-current", "true") : e.removeAttribute("aria-current"); } ready(); };
    const sw = seg([["story", "順番で見る"], ["map", "図で見る"]], view.mode, v => { view.mode = last.mode = v; if (v !== "map") root.classList.remove("wide"); fill(); });
    function fill() {
      body.replaceChildren(runBar(), stages(s), prep(s), s.rows.length ? view.mode === "map" ? mapView(s) : storyList(s) : h("p", {cls: "sub"}, "この始まりから動く処理は見つかりません。"),
        s.cut ? box("note", "長いため、最初の150個までを示しています。") : "");
      markOn();
      const map = body.querySelector(".map"), root0 = map && map.querySelector(`[data-id="${CSS.escape(s.rows[0].id)}"]`);
      if (root0) map.scrollTop = Math.max(0, root0.getBoundingClientRect().top - map.getBoundingClientRect().top - map.clientHeight / 2);
    }
    mid.replaceChildren(h("div", {cls: "head"}, h("div", {cls: "bar"}, h("h1", {tabIndex: -1}, s.entry.title), h("span", {cls: "grow"}), sw), h("p", {cls: "sub"}, s.entry.how)), body);
    fill();
  }
  function stages(s) {
    const out = h("div"), outside = s.needs.filter(n => !n.std), reads = s.io.filter(x => x.dir === "読込"), saves = s.io.filter(x => x.dir === "保存");
    const uniq = a => [...new Set(a.map(x => x.name))];
    const cell = (name, value, ...body) => h("details", {}, h("summary", {}, h("b", {}, name), value), ...body);
    const jump = x => h("button", {cls: "link", onclick: () => openFunc(x.from)}, x.name);
    const cmd = s.entry.command;
    const ext = uniq(s.external);
    const line = [s.script.length ? "起動用ファイルから" : s.entry.kind === "画面" ? "ブラウザで開く" : cmd ? "コマンドで起動" : "プログラムを起動",
      `読み込む${s.files.length}個`, outside.length ? `外の部品${outside.length}個` : "外の部品なし", `読む${uniq(reads).length}・書く${uniq(saves).length}`,
      ext.length ? `別のプログラム${ext.length}個` : ""].filter(Boolean).join("・");
    const fold = h("details", {cls: "facts", open: view.facts, ontoggle: () => { view.facts = fold.open; }}, h("summary", {}, h("b", {}, "概要 "), h("span", {cls: "sub"}, line)));
    fold.append(h("div", {cls: "stages"},
      cell("起動のしかた", s.script.length ? "起動用ファイルを開く" : s.entry.kind === "画面" ? "ブラウザで開く" : cmd ? "コマンドで起動" : "プログラムを起動",
        s.script.length ? h("ol", {}, s.script.map(x => h("li", {}, x.text, h("div", {cls: "sub mono"}, x.code)))) : null,
        cmd ? h("div", {}, h("p", {}, h("code", {cls: "mono"}, cmd)), act("「確かめる」に登録して開く", out, async () => {
          const have = (await api("commands", {project: state.project})).items;
          if (!have.some(c => c.command === cmd)) await api("save_commands", {project: state.project, items: [...have, {name: s.entry.title, command: cmd, timeout: 3600}]});
          delete views["verify" + state.project]; go("verify"); })) : h("p", {cls: "sub"}, s.entry.kind === "画面" ? "サーバを使う画面は、先にサーバを起動しておく必要があります。" : "")),
      cell("読み込むファイル", `${s.files.length}個`, h("ol", {}, s.files.map(f => h("li", {}, dot(f.lang), " ", h("span", {cls: "mono"}, f.path), f.doc ? h("div", {cls: "sub"}, f.doc) : null)))),
      cell("外から入れる部品", outside.length ? outside.map(n => n.name).slice(0, 3).join("、") + (outside.length > 3 ? ` ほか${outside.length - 3}個` : "") : "なし",
        outside.length ? h("ul", {}, outside.map(n => h("li", {}, n.name, h("span", {cls: "sub"}, ` ${n.files.join("、")}`)))) : h("p", {cls: "sub"}, "言語に最初から付いている機能だけで動きます。"), outside.length ? h("p", {cls: "sub"}, "このPCに入っているか、社内で使ってよいかを確かめてください。") : null),
      cell("読み書きするもの", uniq(reads).length || uniq(saves).length ? `読む${uniq(reads).length}・書く${uniq(saves).length}` : "名前の分かるものなし",
        reads.length ? h("p", {}, "読む: ", reads.map((x, i) => [i ? "、" : "", jump(x)])) : null, saves.length ? h("p", {}, "書く: ", saves.map((x, i) => [i ? "、" : "", jump(x)])) : null,
        h("p", {cls: "sub"}, "コードに名前が直接書かれているものだけを示します。実行時に指定するファイルは含みません。")),
      s.external.length ? cell("動かす別のプログラム", uniq(s.external).map(n => n === "(不明)" ? "実行時に決まるもの" : n).join("、"), h("ul", {}, s.external.map(x => h("li", {}, jump(x), x.target ? h("span", {cls: "sub"}, ` 元のソース: ${x.target}`) : h("span", {cls: "sub"}, " このプロジェクトの外"))))) : null));
    return h("div", {}, fold, out);
  }
  /* 読み込まれるだけのファイルは、本筋の前に畳んでおく */
  function prep(s) {
    if (!s.prep.length) return "";
    return h("details", {cls: "facts"}, h("summary", {cls: "sub"}, `先に、${s.prep.length}個のファイルを読み込んで準備する(値の用意など)`),
      s.prep.map(r => h("button", {cls: "pick" + runCls(r.id), "data-id": r.id, onclick: () => openFunc(r.id)}, dot(r.lang), " ", title(r), h("div", {cls: "sub mono"}, r.path), tags(r.tags.filter(t => STRONG.has(t))), " ", runMark(r.id))));
  }
  /* ---- 実行の記録を重ねる ---- */
  const ms = n => n >= 1000 ? `${(n / 1000).toFixed(1)}秒` : `${Math.round(n)}ミリ秒`;
  const runOf = id => view.show && view.run ? view.run.funcs[id] || null : undefined;
  const runCls = id => { const r = runOf(id); return r === undefined ? "" : r ? r.error ? " err" : " ran" : view.run.counted ? " idle" : ""; };
  function runMark(id) {
    const r = runOf(id);
    if (r === undefined) return null;
    if (!r) return view.run.counted ? h("span", {cls: "how idle"}, "− 今回は動いていない") : null;
    if (r.error) return h("span", {cls: "how err"}, "× ここで止まった");
    return h("span", {cls: "how done", title: `合計 ${ms(r.ms)}(この処理の中だけ ${ms(r.self)})`}, `✓ ${r.calls}回${r.ms >= 1 ? "・" + ms(r.ms) : ""}`);
  }
  function runBar() {
    const r = view.run;
    if (!r) return h("p", {cls: "sub"}, "「確かめる」で実行すると、動いた処理と止まった場所をここに重ねて表示します。");
    const n = Object.keys(r.funcs).length, out = h("div");
    const toggle = h("input", {type: "checkbox", checked: view.show, onchange: () => { view.show = toggle.checked; drawMid(); if (view.id) openFunc(view.id, true); mid.querySelector(".runbar input")?.focus(); }});
    const word = {ok: "✓ 成功", failed: "× 失敗", timeout: "× 時間切れ", stopped: "− 中止"}[r.status] || r.status;
    return h("div", {cls: "runbar " + (r.status === "ok" ? "ok" : "ng")}, h("div", {cls: "bar"},
      h("b", {}, `実行の記録: ${r.name}`), h("span", {}, `${word}・${r.seconds}秒・${new Date(r.at * 1000).toLocaleString("ja-JP")}`),
      h("span", {}, `動いた処理 ${n}個`), h("span", {cls: "grow"}), h("label", {cls: "sub"}, toggle, " 流れに重ねる"),
      act("記録を消す", out, async () => { const project = state.project, load = async () => { view.run = (await api("flow_run", {project})).run; drawMid(); if (view.id) openFunc(view.id, true); };
        await api("forget_run", {project}); await load();
        toast("実行の記録を消しました", async () => { await api("restore_run", {project}); await load(); }); }, "quiet")),
      r.error ? h("div", {}, "止まった原因: ", h("span", {cls: "mono"}, `${r.error.type}: ${r.error.msg}`), " ",
        r.error_at ? h("button", {cls: "link", onclick: () => openFunc(r.error_at)}, "止まった処理を見る") : null) : null,
      r.changed.length ? h("div", {cls: "sub"}, `実行したあとに変わったファイルがあります(${r.changed.slice(0, 3).join("、")}${r.changed.length > 3 ? " ほか" : ""})。もう一度実行すると、今のコードで記録し直せます。`) : null,
      !r.counted ? h("div", {cls: "sub"}, "回数を数えられなかったため、短い時間で終わった処理は記録されていないことがあります。") : null, out);
  }
  const link = r => [r.via && r.via !== "作る" ? h("span", {cls: "how"}, r.via) : null, r.later && r.via !== "操作" && r.via !== "登録" ? h("span", {cls: "how"}, "あとで動く") : null,
    r.weak ? h("span", {cls: "how weak", title: "どの処理が呼ばれるかを、名前だけで判断しています"}, "名前だけ一致") : null];
  function storyList(s) {
    return h("ol", {cls: "story"}, s.rows.map((r, i) => h("li", {}, Array.from({length: r.depth}, () => h("span", {cls: "rail"})),
      h("button", {cls: (r.again ? "again" : "") + runCls(r.id), "data-id": r.id, onclick: () => openFunc(r.id)}, dot(r.lang),
        h("span", {cls: "what"}, title(r)), h("span", {}, runMark(r.id), " ", link(r), " ", tags(r.tags.filter(t => STRONG.has(t) || t === "読込")).flatMap(t => [t, " "])),
        h("span", {cls: "who"}, `${i + 1}. `, h("span", {cls: "mono"}, r.kind === "top" || r.kind === "main" ? base(r.path) : `${r.name} — ${base(r.path)}`),
          r.loop ? " 自分自身へ戻る" : r.again ? " 前に出てきた処理" : "", guessed(r) ? " 説明は名前からの推測" : "")))));
  }
  /* 図: 左から右へ進む。前に出た処理へは線だけを引く */
  function mapView(s) {
    const W = 218, H = 48, GX = 74, GY = 14, nodes = new Map(), edges = [], trail = [];
    for (const r of s.rows) {
      trail.length = r.depth;
      const from = r.depth ? trail[r.depth - 1] : null;
      if (!nodes.has(r.id)) nodes.set(r.id, {r, depth: r.depth, kids: []});
      if (from) { edges.push({from, to: r.id, r}); if (!r.again) nodes.get(from).kids.push(r.id); }
      trail.push(r.id);
    }
    let row = 0;
    const place = id => {
      const n = nodes.get(id);
      if (n.y !== undefined) return n.y;
      n.y = -1;
      const ys = n.kids.map(place);
      n.y = ys.length ? (ys[0] + ys[ys.length - 1]) / 2 : row++;
      return n.y;
    };
    for (const r of s.rows) if (!r.depth) place(r.id);
    const X = n => 12 + n.depth * (W + GX), Y = n => 12 + n.y * (H + GY);
    const width = Math.max(...[...nodes.values()].map(X)) + W + 16, height = Math.max(...[...nodes.values()].map(Y)) + H + 16;
    const cut = (t, n) => { let w = 0, o = ""; for (const c of t) { w += c.charCodeAt(0) > 255 ? 2 : 1.1; if (w > n) return o + "…"; o += c; } return o; };
    const canvas = svg("svg", {width, height, viewBox: `0 0 ${width} ${height}`, role: "group", "aria-label": "処理のつながりの図"});
    canvas.append(svg("defs", {}, svg("marker", {id: "tip", viewBox: "0 0 8 8", refX: 7, refY: 4, markerWidth: 7, markerHeight: 7, orient: "auto"}, svg("path", {d: "M1 1 L7 4 L1 7"}))));
    const labels = [];
    for (const e of edges) {
      const a = nodes.get(e.from), b = nodes.get(e.to), back = b.depth <= a.depth;
      const x1 = X(a) + W, y1 = Y(a) + H / 2, x2 = X(b), y2 = Y(b) + H / 2;
      const cross = /通信|別のプログラム/.test(e.r.via);
      const d = back ? `M${X(a) + W / 2} ${Y(a) + H} C${X(a) + W / 2} ${Y(a) + H + 30}, ${X(b) + W / 2} ${Y(b) + H + 30}, ${X(b) + W / 2} ${Y(b) + H + 2}` : `M${x1} ${y1} C${x1 + GX / 2} ${y1}, ${x2 - GX / 2} ${y2}, ${x2 - 2} ${y2}`;
      canvas.append(svg("path", {d, cls: (e.r.weak ? "weak " : "") + (cross ? "cross" : ""), "marker-end": "url(#tip)"}));
      if (!back && e.r.via && e.r.via !== "作る") labels.push(svg("text", {cls: "via", x: x2 - 6, y: y2 - 8, "text-anchor": "end"}, cut(e.r.via.replace(/\(.*/, ""), 14)));
    }
    for (const [id, n] of nodes) {
      const open = () => openFunc(id);
      canvas.append(svg("g", {cls: "box" + runCls(id), tabindex: 0, role: "button", "data-id": id, transform: `translate(${X(n)} ${Y(n)})`, onclick: open, onkeydown: e => { if (e.key === "Enter" || e.key === " ") { e.preventDefault(); open(); } }},
        svg("title", {}, `${title(n.r)}\n${n.r.path} ${n.r.name}`), svg("rect", {cls: "bg", width: W, height: H, rx: 5}), svg("rect", {cls: "bar " + fam(n.r.lang), x: 0, y: 5, width: 4, height: H - 10, stroke: "none"}),
        svg("text", {x: 13, y: 20}, cut(title(n.r), 29)), svg("text", {cls: "s", x: 13, y: 37}, cut(n.r.kind === "top" || n.r.kind === "main" ? base(n.r.path) : `${n.r.name} — ${base(n.r.path)}`, 33))));
    }
    canvas.append(...labels);
    let zoom = 1;
    const set = z => { zoom = Math.min(2, Math.max(.3, z)); canvas.setAttribute("width", width * zoom); canvas.setAttribute("height", height * zoom); };
    const holder = h("div", {cls: "map", tabIndex: 0, role: "region", "aria-label": "処理のつながりの図。矢印キーで動かせます"}, canvas);
    const langs = [...new Set([...nodes.values()].map(n => n.r.lang))];
    return h("div", {}, h("div", {cls: "row"}, h("button", {"aria-label": "図を小さくする", title: "図を小さくする", onclick: () => set(zoom / 1.25)}, "−"), h("button", {"aria-label": "図を大きくする", title: "図を大きくする", onclick: () => set(zoom * 1.25)}, "+"),
      h("button", {onclick: () => set((holder.clientWidth - 4) / width)}, "幅に合わせる"),
      h("button", {cls: "wideonly " + (root.classList.contains("wide") ? "on" : ""), onclick: e => { const on = root.classList.toggle("wide"); e.target.className = "wideonly" + (on ? " on" : ""); e.target.textContent = on ? "元の広さに戻す" : "図を広げる"; }}, root.classList.contains("wide") ? "元の広さに戻す" : "図を広げる"), langs.map(l => h("span", {cls: "sub"}, dot(l), " ", l))),
      holder, h("p", {cls: "sub"}, "左から右へ進みます。処理を選ぶと、中身を示します(上下キーで移れます)。太い線は通信や別のプログラムの起動、点線は名前だけで推定したつながりです。"));
  }

  /* 右: 処理の中身 */
  function detailEmpty() { right.replaceChildren(h("div", {cls: "body"}, h("p", {cls: "sub"}, "処理を選ぶと、中身を日本語の手順で示します。"))); }
  async function openFunc(id, quiet) {
    view.id = last.id = id; markOn();
    for (const b of left.querySelectorAll("[data-func]")) b.classList.toggle("on", b.dataset.func === id);
    const slow = setTimeout(() => { if (view.id === id) right.replaceChildren(busy("中身を読んでいます…")); }, 400);
    if (!quiet) showPane("detail");
    let d;
    try { d = await api("flow_detail", {project: state.project, id}); }
    catch (e) { clearTimeout(slow); if (view.id === id) right.replaceChildren(h("div", {cls: "body"}, failed(e, () => openFunc(id, quiet)))); return; }
    clearTimeout(slow);
    if (view.id !== id) return;
    const body = h("div", {cls: "body"}), steps = h("div");
    const paint = () => steps.replaceChildren(stepList(d.steps, {code: view.code, go: openFunc}));
    const toggle = h("input", {type: "checkbox", checked: view.code, onchange: () => { view.code = toggle.checked; paint(); }});
    const near = (name, list, key) => list.length ? h("div", {}, h("div", {cls: "group"}, name), list.map(c => h("button", {cls: "pick", onclick: () => openFunc(c[key])}, dot(c.lang), " ", title(c),
      h("div", {cls: "sub mono"}, `${c.kind === "top" || c.kind === "main" ? "" : c.name + " — "}${c.path}:${key === "from" ? c.line : c.line}`, c.weak ? " 名前だけ一致" : "")))) : null;
    const rr = runOf(id);
    put(body, [d.entry ? box("note", d.entry) : null,
      rr ? box(rr.error ? "error" : "okbox", rr.error ? `前回の実行では、ここ(${rr.line}行目)で止まりました。\n${rr.error}` : `前回の実行で ${rr.calls}回動きました(合計 ${ms(rr.ms)}、この処理の中だけ ${ms(rr.self)})。`)
        : rr === null && view.run.counted ? box("note", "前回の実行では、この処理は動いていません。") : null,
      d.args.length ? h("p", {}, h("span", {cls: "sub"}, "受け取る値: "), h("span", {cls: "mono"}, d.args.join("、"))) : null,
      h("div", {cls: "bar"}, h("h2", {}, "処理の手順"), h("span", {cls: "grow"}), h("label", {cls: "sub"}, toggle, " コードも示す")), steps,
      d.external.length ? box("warn", "別のプログラムを動かします: " + [...new Set(d.external.map(x => x.name))].join("、")) : null,
      near("ここを呼び出している処理", d.callers, "from"), near("ここから呼び出す処理", d.calls, "to"),
      h("details", {css: {"margin-top": "var(--sp-5)"}}, h("summary", {}, `コード(${d.line}〜${d.end}行目)`), h("pre", {}, d.code))]);
    paint();
    view.name = title(d); drawNav();
    right.replaceChildren(h("div", {cls: "head"}, h("h2", {tabIndex: -1}, title(d)), h("div", {cls: "sub mono"}, dot(d.lang), ` ${d.kind === "top" || d.kind === "main" ? "" : d.qualname + " — "}${d.path}:${d.line}`),
      guessed(d) ? h("div", {cls: "sub"}, "説明は名前からの推測です。") : null), body,
      h("div", {cls: "foot row"}, h("button", {cls: "backto", onclick: () => showPane("story")}, "← 順番に戻る"), h("button", {onclick: () => { ask.add(d.path, `${d.line}-${d.end}`, d.line, d.name); go("ask"); }}, "この処理をAIに頼む")));
    if (!quiet && narrow()) right.querySelector("h2").focus({preventScroll: true});
  }
  const start = () => load().catch(e => root.replaceChildren(h("div", {}), h("div", {}, failed(e, () => { root.replaceChildren(h("div", {}), busy("もう一度読んでいます…")); start(); }))));
  start();
  return [h("div", {cls: "flowwrap"}, nav, root)];
}
