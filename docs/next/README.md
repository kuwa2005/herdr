# herdr

<p align="center">
  <img src="assets/logo.png" alt="herdr" width="100" />
</p>

<p align="center">
  <a href="https://github.com/kuwa2005/herdr">このリポジトリ</a>
  · <a href="#インストール">インストール</a>
  · <a href="https://herdr.dev/ja/docs/quick-start/">クイックスタート</a>
  · <a href="https://herdr.dev/ja/docs/">ドキュメント</a>
</p>

<p align="center">
  日本語 · <a href="README.en.md">English</a> · <a href="README.zh-CN.md">简体中文</a>
</p>

<p align="center">
  <a href="LICENSE"><img src="https://img.shields.io/badge/license-Apache--2.0-666666?labelColor=333333" alt="Apache 2.0 license" /></a>
  <a href="https://github.com/kuwa2005/herdr"><img src="https://img.shields.io/badge/fork-kuwa2005%2Fherdr-666666?labelColor=333333&logo=github" alt="kuwa2005/herdr" /></a>
  <a href="https://github.com/herdrdev/herdr"><img src="https://img.shields.io/badge/upstream-herdrdev%2Fherdr-666666?labelColor=333333&logo=github" alt="upstream herdrdev/herdr" /></a>
</p>

---

https://github.com/user-attachments/assets/043ec09f-4bdd-41d5-aee0-8fda6b83e267

**コーディングエージェントが住むランタイム。**

このリポジトリ（[`kuwa2005/herdr`](https://github.com/kuwa2005/herdr)）は [herdrdev/herdr](https://github.com/herdrdev/herdr) の **日本語寄りフォーク**です。UI 言語（`en` / `ja` / `zh-cn`）やローカル向け修正を載せています。upstream の有用な更新は必要に応じて取り込みます。内部運用は [`FORK.md`](./FORK.md) を参照してください。

- **閉じても作業は止まらない** — クライアントを閉じたり SSH が切れても、バックグラウンドサーバー上でターミナルが動き続けます。サーバーやマシン再起動後は保存済みレイアウトを復元し、対応エージェントは再開できます（元プロセスは残りません）。[セッション状態 →](https://herdr.dev/ja/docs/session-state/)
- **複数マシンを一つの窓で** — ローカルと保存済み SSH を並べ、エージェント一覧をまとめ、接続ごとに独立して再接続できます。[リモートマシン →](https://herdr.dev/ja/docs/connecting-machines/)
- **止まっているエージェントを探し回らない** — 各ペインは working / blocked / idle。回答待ちになると Herdr が知らせます。
- **エージェントネイティブ** — CLI と socket API でペイン作成・相互プロンプト・本当に blocked になるまでの待機ができます。[エージェントスキル →](https://herdr.dev/ja/docs/agent-skill/)
- **いま使っているものをそのまま** — Claude Code、Codex、Cursor、OpenCode、Grok など。ラップせず、ターミナルを所有します。
- **キーボードもマウスも一等** — tmux 風プレフィックスと、クリック・ドラッグ・分割の両方。
- **プラグイン** — ペインとワークフローを拡張。[マーケットプレイス →](https://herdr.dev/plugins/)
- **Rust 単体バイナリ、Electron なし** — いつも使っている端末で動きます。

---

## インストール

インストーラ・配布バイナリ・`herdr update` のマニフェストは、すべて **このリポジトリ**（[`kuwa2005/herdr`](https://github.com/kuwa2005/herdr)）の GitHub Releases / `distribution/*.json` を使います。

### Linux / macOS

```bash
curl -fsSL https://raw.githubusercontent.com/kuwa2005/herdr/master/distribution/install.sh | sh
```

### Windows（PowerShell）

PowerShell を開き、次を実行します。

```powershell
powershell -ExecutionPolicy Bypass -Command "irm https://raw.githubusercontent.com/kuwa2005/herdr/master/distribution/install.ps1 | iex"
```

インストール後:

1. **新しい PowerShell ウィンドウ**を開く（PATH 反映のため）
2. `herdr` と入力して起動を確認する

チャネルを明示する／引数を付けたい場合は、いったん保存してから実行します。

```powershell
irm https://raw.githubusercontent.com/kuwa2005/herdr/master/distribution/install.ps1 -OutFile install.ps1
powershell -ExecutionPolicy Bypass -File .\install.ps1 -Channel stable
# プレビューの場合: -Channel preview
Remove-Item .\install.ps1
```

### Windows（エンドポイント保護で PowerShell がブロックされる場合）

**コマンドプロンプト（cmd）** で次を実行します。

```cmd
curl.exe -fsSLo install.cmd https://raw.githubusercontent.com/kuwa2005/herdr/master/distribution/install.cmd && install.cmd && del install.cmd
```

### その他の入手方法

| 方法 | コマンド / リンク |
| --- | --- |
| Homebrew | `brew install herdr` |
| mise | `mise use -g herdr` |
| バイナリ直リンク | [Releases（このリポジトリ）](https://github.com/kuwa2005/herdr/releases) |
| ソースビルド | 下記「開発」 |

作業ディレクトリで起動:

```bash
herdr
```

エージェントを走らせ、ペインを分割し、離れても大丈夫です。`ctrl+b q` でデタッチ、`herdr` で再アタッチ。[クイックスタート →](https://herdr.dev/ja/docs/quick-start/)

UI を日本語にする例（`~/.config/herdr/config.toml`）:

```toml
[ui]
language = "ja" # en | ja | zh-cn
```

グローバルメニューの **language**、または設定の **language** タブからも切り替えられます。

## 付属ツール

### タブ／ペイン要約（`summarize_herdr_tabs`）

Herdr 上のタブとペインが **いま何をしているか** を、エージェント検出や直近の出力から要約します。マルチエージェント自動化向けに、各行へ **automation target**（`herdr agent wait|prompt|read <TARGET>` に渡すハンドル）も含めます。

- 値は `herdr agent list` から取得します（優先: リネームした `name` → `pane_id` → `terminal_id`）。
- `pane.agent`（検出種別。例: `cursor`）とは別物です。
- `agent list` が失敗しても要約本体は続行し、stderr に警告を出します（target 列は欠けることがあります）。
- plain は `target:` 行、markdown は `target` 列（可能なとき `` `name` (`pane_id`) ``）、JSON は `automation_target` フィールドです。

```bash
just tabs-summary
# または
python3 scripts/summarize_herdr_tabs.py
python3 scripts/summarize_herdr_tabs.py --format markdown
```

主なオプション（`python3 scripts/summarize_herdr_tabs.py --help`）:

| オプション | 説明 |
| --- | --- |
| `--format plain` / `markdown` / `json` | 出力形式（既定: plain） |
| `--workspace ID` | 対象ワークスペースを限定（繰り返し可） |
| `--lines N` | トランスクリプトが無いときの直近行数（既定: 120） |
| `--include-shell` | エージェント未検出のペインも含める |

ユニットテスト: `python3 -m unittest scripts.test_summarize_herdr_tabs`（`just maintenance-test` にも登録）。

### ターン制エージェント自己進化（`herdr_agent_turns`）

**自己指示 → 自己修正 → 自己レビュー →（必要なら適用）→ 次の自己指示** を最大 10 ターン回します。`--turns` は 1〜10（既定 10）。終了時は効果判定レポート `自己改善yyyymmddhhmmss.md` を画面表示＋ファイル出力します。

```bash
herdr-turns --from-here --daemon --turns 5 --goal "..." --workdir "$PWD"

just agent-turns --coder coder --reviewer reviewer --turns 10 \
  --goal "..." --notes-dir /var/tmp/herdr-turns-notes --workdir "$PWD"
```

詳細は [`FORK.md`](../../FORK.md#マルチエージェント自動化自己進化) と [`.agents/skills/herdr-self-evolve/SKILL.md`](../../.agents/skills/herdr-self-evolve/SKILL.md) を参照してください。

### チームモード（`turn-team`）

リーダー 1 人とメンバー最大 3 人で、目的に向かって step を回す進行役です（既定 10 step、再開を含めて最大 20 step）。TUI の右クリック「チームを開始...」で始め、「チームの状況...」で進捗を確認し、ASK や上限で止まったら「チームを再開...」で続けます（状況と再開はローカル接続のみ）。記録は作業フォルダの `team-notes/<日時>/`（`tasks.json`・`status.md`・`team.log`）に残ります。

計画の書式、VERDICT による自動差し戻し、メンバーごとの役割の説明ファイル（`brief_file`）、再開の条件は [`FORK_FEATURES.md`](../../FORK_FEATURES.md#チームモードturn-team) を参照してください。

### 協議モード（`turn-forum`）

2〜4 人の AI が、進行役の中継なしに、互いに名指しで質問・反論・事実確認をし合います。進行役は議題・参加者・上限を渡して `herdr-turns turn-forum start --member <ペイン>=<名前> … --topic "…"` で始め、最後に結果を読んで判断します。参加者は投稿をファイルに書くだけで、配達はランナーだけがします（参加者以外のペインや作業中のペインには送りません）。まず全員の独立した意見をそろえ、そのあと手の空いた人へ未読の投稿を配ります。発言数・起床回数・時間には上限があり、使用量の上限が低い AI は発言数を下げられます。記録と結果（合意点・対立点・未回答の質問・事実の一覧）は作業フォルダの `forum-notes/<日時>/` に残ります。

投稿の書式、上限、終了の条件は [`FORK_FEATURES.md`](../../FORK_FEATURES.md#協議モードturn-forum) を参照してください。

## ドキュメント

公開ドキュメントは [herdr.dev/ja/docs](https://herdr.dev/ja/docs/) を参照してください。  
[クイックスタート](https://herdr.dev/ja/docs/quick-start/) · [概念](https://herdr.dev/ja/docs/concepts/) · [対応エージェント](https://herdr.dev/ja/docs/agents/) · [キーボード](https://herdr.dev/ja/docs/keyboard/) · [設定](https://herdr.dev/ja/docs/configuration/) · [セッション状態](https://herdr.dev/ja/docs/session-state/) · [マシン接続](https://herdr.dev/ja/docs/connecting-machines/) · [リモート](https://herdr.dev/ja/docs/persistence-remote/) · [連携](https://herdr.dev/ja/docs/integrations/) · [プラグイン](https://herdr.dev/ja/docs/plugins/) · [Socket API](https://herdr.dev/ja/docs/socket-api/)

## upstream について

- 製品本体・公式ドキュメント・リリースバイナリの本家は [herdrdev/herdr](https://github.com/herdrdev/herdr) / [herdr.dev](https://herdr.dev) です。
- この fork では日本語 UI やローカル向け修正を優先します。upstream の有用な更新は、必要に応じて取り込みます。
- 本家への実装 PR は、Herdr の貢献ポリシー（承認コントリビュータのみ）に従ってください。

スポンサー一覧は [SPONSORS.md](./SPONSORS.md)（upstream 由来）。企業・提携: hey@herdr.dev

## エージェント向け

このリポジトリを触る AI エージェントは、変更前に [`AGENTS.md`](./AGENTS.md) を、Issue / PR 前に [`CONTRIBUTING.md`](./CONTRIBUTING.md) を読んでください。

## 開発

```bash
git clone https://github.com/kuwa2005/herdr
cd herdr
cargo build --release

just test        # ユニットテスト
just check       # フォーマット・テスト・メンテ用チェック
```

upstream を取り込む例:

```bash
git remote add upstream https://github.com/herdrdev/herdr.git   # 初回のみ
git fetch upstream
git merge upstream/master   # または rebase。方針に合わせて選択
```

## ライセンス

Herdr は [Apache License 2.0](LICENSE) です。
