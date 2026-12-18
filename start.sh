#!/bin/bash
# Claude Codeのセッションを、このフォルダで開始する
set -e
cd "$(dirname "$0")"
if ! command -v claude >/dev/null 2>&1; then
  echo "claude コマンドが見つかりません。普段Claude Codeを起動しているターミナルで実行してください。"
  exit 1
fi
[ -d .git ] || git init -q
exec claude "CLAUDE.md と docs/SPEC.md を読み、docs/PROGRESS.md があれば続きから、なければ最初の段階から実装してください。設計方針を短く示したら、承認を待たずに着手してください。各段階の完了条件をテストで確かめ、コミットしてから次の段階へ進んでください。途中で決められない点は PROGRESS.md に書き、安全な既定値で進めてください。"
