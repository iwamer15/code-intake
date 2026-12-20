"""コードの言葉を日本語にするための辞書。外部のAIは使わない。"""

from __future__ import annotations

import re
from functools import lru_cache

# (関数名の形, 説明, 目印)。説明の {0} は最初の引数
KNOWN = [(re.compile(rx), text, tag) for rx, text, tag in (
    (r"(\.exists|\.is_file|\.is_dir|\.isfile|\.isdir|existsSync|File\.Exists|Directory\.Exists|fs::exists|filesystem::exists)$", "ファイルやフォルダがあるか確かめる", "確認"),
    (r"(os\.path\.\w+|^(Path|pathlib\.Path|PathBuf::from|Path::new|path\.join|path\.resolve|Path\.Combine)|fs::path)$", "ファイルの場所を組み立てる", "変換"),
    (r"^(torch|joblib|np|numpy|pickle|dill|keras\.models)\.(load|load_model)$", "{0} からデータを読み込む", "読込"),
    (r"(^|\.)(\w*([Tt]hread|[Pp]roc(ess)?|[Ww]orker)\w*|t|p|th)\.join$", "同時に進めていた処理が終わるまで待つ", "待機"),
    (r"\.(clicked|triggered|timeout|finished|pressed|released|toggled|\w+Changed|\w+Clicked|\w+Pressed)\.connect$", "操作や変化があったときの動きを登録する", "画面"),
    (r"\.join$", "つなげて1つにする", "変換"),
    (r"^logging\.(getLogger|basicConfig|\w*Handler|Formatter|config\.\w+)$|\.(addHandler|setFormatter|setLevel)$", "動作の記録(ログ)を残す準備をする", ""),
    (r"^(print|pprint|printf|puts|println!|eprintln!|print!|console\.(log|info|warn|error)|Console\.(Write|WriteLine)|Debug\.WriteLine|logging\.\w+|logger\.\w+|log\.\w+|self\.log\w*|spdlog::\w+)$", "{0} を画面や記録に出す", "表示"),
    # 読み込み
    (r"(^|[.:])(read_csv|read_table|read_excel|read_parquet|loadtxt|genfromtxt|ReadAllLines|ReadAllText|ReadAllBytes|readFileSync|readFile|read_to_string|read_text|read_bytes|ReadToEnd|ReadLine|readlines|readline|getline|fgets|fscanf|fread)$", "{0} からデータを読み込む", "読込"),
    (r"^(json|yaml|pickle|toml|tomllib)\.(load|loads|safe_load)$|JsonSerializer\.Deserialize|^JSON\.parse$|from_str$|JsonConvert\.DeserializeObject", "{0} を解読して、扱えるデータにする", "読込"),
    (r"^(csv\.(reader|DictReader))$", "CSVを1行ずつ読む準備をする", "読込"),
    (r"^(open|io\.open|codecs\.open|fopen|File\.Open(Read)?|File::open|OpenOptions::new)$", "ファイル {0} を開く", "読込"),
    (r"^(std::)?ifstream$|StreamReader$", "ファイル {0} を読み込み用に開く", "読込"),
    (r"^(input|Console\.ReadLine|scanf|std::cin)$|argv$", "利用者の入力を受け取る", "読込"),
    (r"ArgumentParser$|parse_args$|clap::|Parser::parse$|yargs", "起動時に指定された値を読み取る", "読込"),
    (r"(getenv|environ\.get|env::var|GetEnvironmentVariable)$", "PCの環境設定 {0} を読む", "読込"),
    (r"(^|\.)(listdir|scandir|glob|iglob|rglob|iterdir|walk|readdir|readdirSync|GetFiles|EnumerateFiles|read_dir|directory_iterator)$", "フォルダの中のファイルを調べる", "読込"),
    # 保存
    (r"(to_csv|to_excel|to_parquet|savetxt|savez?|save|WriteAllText|WriteAllLines|WriteAllBytes|AppendAllText|writeFileSync|writeFile|appendFile(Sync)?|write_text|write_bytes|fs::write|savefig|SaveAs|fwrite|fprintf)$", "{0} に保存する", "保存"),
    (r"^(json|yaml|pickle|toml)\.(dump)$", "データをファイルに保存する", "保存"),
    (r"^(json|yaml|pickle)\.dumps$|^JSON\.stringify$|JsonSerializer\.Serialize$|serde_json::to_string(_pretty)?$", "データを文字に変換する", "変換"),
    (r"^(std::)?ofstream$|StreamWriter$|File::create$", "ファイル {0} を書き込み用に開く", "保存"),
    (r"\.(write|writelines|writerow|writerows|WriteLine|write_all)$|^writeln!$|^write!$", "ファイルなどへ書き出す", "保存"),
    (r"(makedirs|mkdir|mkdirSync|CreateDirectory|create_dir(_all)?|create_directories)$", "フォルダを作る", "保存"),
    (r"(shutil\.(copy\w*|move)|copyFile(Sync)?|File\.(Copy|Move)|fs::(copy|rename)|os\.(rename|replace))$", "ファイルをコピー・移動する", "保存"),
    (r"(os\.(remove|unlink|rmdir)|shutil\.rmtree|\.unlink|unlinkSync|rmSync|File\.Delete|Directory\.Delete|remove_(file|dir|dir_all))$", "ファイルやフォルダを削除する", "削除"),
    # 表示
    (r"^(plt|ax|fig|axes)\.(plot|scatter|bar|contourf?|imshow|hist|subplots|figure)$|\.add_subplot$", "グラフを描く", "表示"),
    (r"^(plt|ax|fig)\.(xlabel|ylabel|title|legend|grid|set_\w+|tight_layout|colorbar)$", "グラフの見た目を整える", "表示"),
    (r"^(plt\.show|MessageBox\.Show|alert|messagebox\.\w+)$", "画面に表示して知らせる", "表示"),
    # 画面
    (r"(^|\.)(getElementById|querySelector(All)?|getElementsBy\w+)$", "画面の部品 {0} を見つける", "画面"),
    (r"(^|\.)(createElement|appendChild|append|insertAdjacentHTML|replaceChildren)$(?<!\.append)", "画面の部品を作って並べる", "画面"),
    (r"addEventListener$", "操作 {0} が行われたときの動きを登録する", "画面"),
    (r"^(React\.)?useState$", "画面が覚えておく値を用意する", "画面"),
    (r"^(React\.)?useEffect$", "画面の表示後や、値が変わったときに行うことを登録する", "画面"),
    (r"^(React\.)?(useMemo|useCallback|useRef|useContext|useReducer)$", "画面で使い回す値や処理を用意する", "画面"),
    (r"createRoot$|ReactDOM\.render$|^root\.render$|\.render$", "画面を組み立てて表示する", "画面"),
    (r"^(tk|tkinter)\.(Tk)$|^Tk$|QApplication$|Application\.Run$|InitializeComponent$", "アプリの画面を用意する", "画面"),
    (r"mainloop$|\.exec_?$|app\.run$|serve_forever$|\.listen$|app\.Run$|uvicorn\.run$", "起動したまま、操作や通信を待ち続ける", "待機"),
    (r"^(ttk?|tk|tkinter|QtWidgets)\.\w+$|^Q[A-Z]\w+$", "画面の部品を置く", "画面"),
    (r"\.(pack|grid|place|addWidget|setLayout)$", "画面の部品を配置する", "画面"),
    # 通信・外部
    (r"^(fetch|axios(\.\w+)?|requests\.\w+|urllib\.request\.\w+|reqwest::\w+(::\w+)?|httpx\.\w+)$|HttpClient$|GetAsync$|PostAsync$", "{0} と通信する", "通信"),
    (r"^(subprocess\.(run|Popen|call|check_call|check_output)|os\.system|os\.startfile|system|std::system|Process\.Start|exec|execSync|spawn|spawnSync|execFile|child_process\.\w+|Command::new|(std::)?process::Command::new|ShellExecute\w*|CreateProcess\w*)$", "別のプログラム {0} を動かす", "外部"),
    (r"(sqlite3\.connect|\.connect|SqlConnection|create_engine)$", "データベースや相手先につなぐ", "通信"),
    (r"(?i)(^|\.|_)(cur|cursor|conn|connection|con|db|database|session|sql\w*|cmd|command)\.(execute|executemany|executescript|query)$|ExecuteReader$|ExecuteNonQuery$", "データベースに問い合わせる", "通信"),
    (r"win32com\.client\.\w+$|Dispatch$|comtypes\.\w+$", "ExcelなどWindowsのソフト {0} を操作する準備をする", "外部"),
    # 計算
    (r"(linalg\.(solve|lstsq|inv|eig\w*)|spsolve|\.solve|\.ldlt|\.lu|\.colPivHouseholderQr)$", "連立方程式や行列を解く", "計算"),
    (r"^(np|numpy)\.(zeros|ones|empty|array|arange|linspace|full|eye)$", "数値の入れ物(配列)を用意する", "計算"),
    (r"^(np|numpy|math|Math|scipy|torch|tf|std::(sqrt|pow|abs|sin|cos|fabs|max|min|accumulate))(\.\w+)*$", "数値を計算する", "計算"),
    (r"^(sum|max|min|abs|round|pow|sqrt|fabs|mean|len|sorted)$|\.(sum|mean|max|min|std|abs|Sum|Max|Min|Average|reduce|fold)$", "合計や最大などを計算する", "計算"),
    (r"^res\.(json|send|sendFile|end|render)$|^(jsonify|Response|make_response)$", "呼び出した画面へ、結果を返す", "通信"),
    (r"^(app|router)\.use$", "すべての要求に共通する処理を登録する", "通信"),
    (r"\.json$", "届いたデータを読み解く", "読込"),
    (r"\.(filter|Where|query|retain)$|^filter$", "条件に合うものだけを選ぶ", "計算"),
    (r"\.(sort|sort_values|OrderBy(Descending)?|sort_by\w*|sorted)$|^std::sort$|^qsort$", "並べ替える", "計算"),
    (r"\.(map|Select|apply|transform)$|^(map|std::transform)$", "1つずつ加工する", "計算"),
    (r"\.(forEach|for_each|ForEach)$|^std::for_each$", "1つずつ取り出して繰り返す", "計算"),
    (r"\.(groupby|GroupBy|merge|concat|pivot\w*)$|^pd\.(concat|merge)$", "表をまとめたり、つなげたりする", "計算"),
    (r"\.(split|strip|replace|trim|lower|upper|format|Split|Trim|Replace|toLowerCase|toUpperCase|substr(ing)?)$", "文字を切り分けたり整えたりする", "変換"),
    (r"^(int|float|str|bool|list|dict|set|tuple|String|Number|parseInt|parseFloat|std::(stod|stoi|stof|to_string)|atof|atoi|double\.(Try)?Parse|int\.(Try)?Parse|Convert\.To\w+)$|\.(toString|ToString|toFixed|parse|astype|to_string|as_str)$", "値の種類を変換する", "変換"),
    (r"\.(append|push|push_back|emplace_back|Add|extend|insert|AddRange|add)$", "一覧に加える", "計算"),
    (r"^(assert|assert_eq!|assert!|EXPECT_\w+|ASSERT_\w+|expect|Assert\.\w+|self\.assert\w+)$", "結果が正しいか確かめる", "確認"),
    (r"^(time\.sleep|sleep|Thread\.Sleep|Task\.Delay|std::this_thread::sleep_for|thread::sleep|Sleep)$", "少し待つ", "待機"),
    (r"^(setTimeout|setInterval)$|\.after$", "時間をおいて行うことを登録する", "待機"),
    (r"^(time\.\w+|datetime\.\S+|Date\.now|performance\.now|DateTime\.\w+|Instant::now|std::chrono::\S+|clock)$", "時刻や経過時間を調べる", "計算"),
    (r"^(sys\.exit|exit|process\.exit|std::exit|Environment\.Exit|std::process::exit|quit|abort)$", "プログラムを終了する", "停止"),
    (r"(Thread|ThreadPoolExecutor|ProcessPoolExecutor|Pool|std::thread|thread::spawn|std::async|Task\.Run|Parallel\.\w+)$", "同時に進める処理を用意する", "待機"),
    (r"(\.start)$", "用意した処理を開始する", "待機"),
    (r"^super(\(\))?\.__init__$|^super$", "土台になっているクラスの準備をする", "計算"),
)]

VERB = {"load": "読み込む", "read": "読み込む", "import": "取り込む", "open": "開く", "save": "保存する", "write": "書き出す",
        "export": "書き出す", "dump": "書き出す", "parse": "解読する", "calc": "計算する", "calculate": "計算する",
        "compute": "計算する", "solve": "解く", "run": "実行する", "execute": "実行する", "start": "開始する", "launch": "起動する",
        "stop": "止める", "init": "準備する", "initialize": "準備する", "setup": "準備する", "prepare": "準備する", "get": "取り出す",
        "fetch": "取ってくる", "set": "設定する", "update": "更新する", "refresh": "更新する", "draw": "描く", "render": "表示する",
        "plot": "グラフにする", "show": "表示する", "display": "表示する", "print": "表示する", "check": "確かめる",
        "validate": "確かめる", "verify": "確かめる", "test": "テストする", "is": "かどうか調べる", "has": "があるか調べる",
        "convert": "変換する", "transform": "変換する", "to": "に変換する", "format": "整える", "create": "作る", "make": "作る",
        "build": "組み立てる", "generate": "作り出す", "add": "加える", "append": "加える", "insert": "加える", "remove": "取り除く",
        "delete": "削除する", "clear": "消す", "reset": "最初の状態に戻す", "find": "探す", "search": "探す", "select": "選ぶ",
        "filter": "絞り込む", "sort": "並べ替える", "merge": "まとめる", "combine": "まとめる", "split": "分ける",
        "send": "送る", "receive": "受け取る", "post": "送る", "connect": "つなぐ", "close": "閉じる", "copy": "コピーする",
        "move": "移動する", "extract": "抜き出す", "collect": "集める", "apply": "適用する", "handle": "に対応する",
        "on": "が起きたときに動く", "submit": "送信する", "toggle": "切り替える", "assemble": "組み立てる", "interpolate": "補間する",
        "normalize": "そろえる", "compare": "比べる", "count": "数える", "log": "記録する", "login": "ログインする", "analyze": "解析する",
        "analyse": "解析する", "process": "処理する", "summarize": "要約する", "report": "報告する", "evaluate": "評価する",
        "optimize": "最適化する", "simulate": "シミュレーションする", "register": "登録する", "download": "ダウンロードする",
        "upload": "アップロードする", "resize": "大きさを変える", "use": "を使う", "wait": "待つ", "sum": "合計する"}
NOUN = {"mesh": "メッシュ", "node": "節点", "nodes": "節点", "element": "要素", "elements": "要素", "stress": "応力", "strain": "ひずみ",
        "displacement": "変位", "disp": "変位", "force": "力", "forces": "力", "loads": "荷重", "material": "材料", "materials": "材料",
        "result": "結果", "results": "結果", "file": "ファイル", "files": "ファイル", "config": "設定", "settings": "設定",
        "setting": "設定", "boundary": "境界", "condition": "条件", "conditions": "条件", "temperature": "温度", "temp": "温度",
        "solver": "ソルバー", "matrix": "行列", "stiffness": "剛性", "data": "データ", "image": "画像", "table": "表", "path": "場所",
        "name": "名前", "names": "名前", "button": "ボタン", "error": "エラー", "errors": "エラー", "csv": "CSV", "json": "JSON", "report": "報告書",
        "max": "最大", "min": "最小", "maximum": "最大", "minimum": "最小", "average": "平均", "mean": "平均", "total": "合計", "sum": "合計", "value": "値", "values": "値", "list": "一覧", "item": "項目",
        "items": "項目", "row": "行", "rows": "行", "column": "列", "line": "行", "lines": "行", "page": "ページ", "view": "表示", "window": "画面",
        "screen": "画面", "form": "入力欄", "input": "入力", "output": "出力", "time": "時間", "date": "日付", "step": "段階", "steps": "段階",
        "pressure": "圧力", "velocity": "速度", "modulus": "係数", "vector": "ベクトル", "tensor": "テンソル", "model": "モデル",
        "geometry": "形状", "section": "断面", "area": "面積", "volume": "体積", "mass": "質量", "contact": "接触", "job": "ジョブ", "jobs": "ジョブ",
        "case": "ケース", "cases": "ケース", "graph": "グラフ", "chart": "グラフ", "log": "記録", "user": "利用者", "click": "クリック", "change": "変更",
        "text": "文字", "args": "起動時の指定", "params": "条件", "parameters": "条件", "input_file": "入力ファイル", "summary": "要約", "von": "フォン", "mises": "ミーゼス応力", "vm": "ミーゼス応力",
        "server": "サーバ", "client": "利用側", "message": "メッセージ", "folder": "フォルダ", "dir": "フォルダ", "directory": "フォルダ",
        "app": "アプリ", "state": "状態", "status": "状態", "map": "対応表", "grid": "格子", "factor": "係数", "safety": "安全", "id": "番号", "ids": "番号",
        "deflection": "たわみ", "beam": "はり", "moment": "モーメント", "frequency": "周波数", "mode": "モード", "header": "見出し", "url": "アドレス"}

SPECIAL = {"main": "全体の入り口。ここから順に処理が進む", "__init__": "作られたときの準備をする", "new": "新しく作る", "__main__": "直接起動されたときに動く部分",
           "App": "画面全体を組み立てる", "constructor": "作られたときの準備をする", "Main": "全体の入り口。ここから順に処理が進む",
           "componentDidMount": "画面が表示された直後に行う", "__str__": "表示用の文字にする", "__enter__": "使い始めの準備をする",
           "__exit__": "使い終わりの後片付けをする", "fmt": "表示用の文字にする", "Dispose": "使い終わりの後片付けをする", "drop": "使い終わりの後片付けをする"}


def split_name(name: str) -> list[str]:
    parts = re.split(r"[_\-\s]+", re.sub(r"(?<=[a-z0-9])(?=[A-Z])|(?<=[A-Z])(?=[A-Z][a-z])", "_", name.strip("_$#~!")))
    return [p.lower() for p in parts if p]


def gloss(name: str) -> str:
    """名前から推測した日本語。分からなければ空。"""
    if name in SPECIAL:
        return SPECIAL[name]
    words = split_name(re.sub(r"(?i)von_?mises", "mises", name))
    if not words:
        return ""
    verb = VERB.get(words[0])
    rest = words[1:] if verb else words
    if any(re.search(r"[^\x00-\x7f]", w) for w in words):
        return ""
    if not verb and len(words) > 1 and words[-1] in VERB and words[-1] not in NOUN:
        verb, rest = VERB[words[-1]], words[:-1]
    ja = [NOUN.get(w) or (VERB.get(w, "").removesuffix("する") if VERB.get(w, "").endswith("する") else None) for w in rest
          if w not in ("the", "a", "of", "and", "for", "from", "all", "with", "by", "in")]
    if verb and not rest:
        return verb if verb[0] not in "にがをか" else ""
    if not ja or not all(ja):
        # 一部だけ訳すと誤解を招くので、分からない語は元のまま示す
        known = sum(bool(x) for x in ja)
        if not verb or not known:
            return f"{' '.join(rest)} {verb if verb[0] in 'にがをか' else 'を' + verb}" if verb and rest else ""
        ja = [x or w for x, w in zip(ja, [w for w in rest if w not in ("the", "a", "of", "and", "for", "from", "all", "with", "by", "in")])]
    noun = "の".join(ja) if len(ja) <= 3 else "・".join(ja)
    if not verb:
        return f"{noun}に関する処理"
    return noun + (verb if verb[0] in "にがをか" else "を" + verb)


@lru_cache(maxsize=20000)
def known(callee: str) -> tuple[str, str] | None:
    """よく使われる関数の(説明, 目印)。"""
    c = callee.replace("->", ".").removeprefix("self.").removeprefix("this.")
    for rx, text, tag in KNOWN:
        if rx.search(c):
            return text, tag
    return None
