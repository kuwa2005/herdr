# kuwa2005/herdr 独自機能ガイド

このドキュメントは、upstream [herdrdev/herdr](https://github.com/herdrdev/herdr) にはなく、本フォーク（[`kuwa2005/herdr`](https://github.com/kuwa2005/herdr)）が追加・拡張した機能の**使い方**です。運用メモの全体像は [`FORK.md`](./FORK.md) を参照してください。

対象ランナー: `scripts/herdr-turns` → `scripts/herdr_agent_turns.py`

```bash
# 推奨: 公式インストーラ（herdr 本体 + herdr-turns 一式）
curl -fsSL https://raw.githubusercontent.com/kuwa2005/herdr/master/distribution/install.sh | sh

# またはリポジトリ checkout から手動
install -m 755 scripts/herdr-turns ~/.local/bin/herdr-turns
install -m 755 scripts/herdr_agent_turns.py ~/.local/bin/herdr_agent_turns.py
install -m 644 scripts/herdr_turns_constraints.default.md ~/.local/bin/herdr_turns_constraints.default.md
```

Herdr 管理ペイン内では `HERDR_ENV=1` / `HERDR_PANE_ID` が付きます。ハブ系コマンドは原則その環境で実行します。

固定の役割で現場のチームを回すときは [チームモード（turn-team）](#チームモードturn-team) を参照してください。
2〜4 人の AI に、進行役の中継なしで名指しの質問・反論・事実確認をさせるときは [協議モード（turn-forum）](#協議モードturn-forum) を参照してください。

---

## 1. リーダーハブ（役割非固定の相互指示）

### 何ができるか

- リーダー 1 名 + 部下（reports）最大 7 名（合計最大 8 ペイン）
- **部下の役割は固定しない**（名前は身分だけ。毎回リーダーが会社組織図（下記）から `ROLE` を割り当てる）
- 流れ: 部下の TUI を読む → リーダーへ渡す → `NEXT` / `ROLE` / `MODE` / `INSTRUCTION` / `STATUS` → 指名した部下へ投入
- **書き込みは直列・読み取りは並列**: 1 ステップ（ウェーブ）内で、ファイルを編集する役割（開発部など）は**1 人ずつ順番に**、編集しない役割（レビュー・テスト実行・調査など）は**同時に**動く。例: 「agent-a が次の機能を実装」しながら「agent-b が前ステップの実装をレビュー」「agent-c が次タスクを調査」
- 1 ターンのステップ数は既定で `max(部下数, 4)`（`--steps-per-turn` で 1〜12）。部下数で頭打ちにならない
- ステップ 2 以降は直前ステップ（全メンバー分）の要約（prior handoff）を次へ渡す

```text
部下ペイン (最大7) -- read --> リーダー -- NEXT/ROLE/MODE/INSTRUCTION --> 部下
                                           書き込み役: 直列（1 人ずつ）
                                           読み取り役: 並列（書き込み役とも同時）
                                      \-- prior handoff (前ステップ要約) --/
```

### 会社組織図（ROLE に使うキー）

| 部署 | キー / 役割 | 種別 |
| --- | --- | --- |
| 経営企画部 | `plan.requirements` 要件定義 / `plan.breakdown` タスク分解 | 読み取り（並列） |
| 調査部 | `research.codebase` コード調査 / `research.root-cause` 原因調査 / `research.tech` 技術調査 | 読み取り（並列） |
| 設計部 | `design.architecture` アーキテクト / `design.interface` IF設計 / `design.ux` UI/UX設計 | 読み取り（並列） |
| 開発部 | `dev.implement` 実装 / `dev.bugfix` バグ修正 / `dev.refactor` リファクタ / `dev.test-impl` テスト実装 | **書き込み（直列）** |
| 品質保証部 | `qa.review` コードレビュー / `qa.test-run` テスト実行 / `qa.acceptance` 受け入れ確認 | 読み取り（並列） |
| セキュリティ室 | `sec.audit` セキュリティ監査 | 読み取り（並列） |
| 運用・インフラ部 | `ops.build` ビルド/CI確認 / `ops.perf` 性能計測 | 読み取り（並列） |
| ドキュメント部 | `docs.write` ドキュメント作成 | **書き込み（直列）** |
| ドキュメント部 | `docs.review` 文書校閲 | 読み取り（並列） |

`ROLE` はキーのほか役割名（`コードレビュー`）、`部署/役割`（`開発部/実装`）でも通じます。組織図にない自由記述の役割は、`MODE: read` を付けない限り**書き込み（直列）扱い**です（安全側）。組織図で書き込みの役割に `MODE: read` を付けても直列のままです。

読み取り役には「作業フォルダのファイルを編集しない」指示が付きます（ビルド・テスト実行は可）。編集が必要な作業は開発部の役割で割り当ててください。

**読み取り役のスナップショット**: 書き込み役と読み取り役が同じステップで動くとき、作業フォルダが git リポジトリなら、ステップ開始時点の状態（未コミットの変更と、.gitignore 対象外の未追跡ファイルを含む）を一時フォルダ（`$TMPDIR/herdr-turns-snapshots/`）に git worktree として作り、読み取り役にはそちらを見させます。書き込み役の編集途中の状態を読まずに済み、テストも安定します。ステップ終了時に削除します。無効にするには `--no-reader-snapshot`。

### 部下の報告と失敗の扱い

- 部下は結果を `hub-notes/TURN{n}_WORKER_{名前}_STEP{k}_REPORT.md` に書き、ランナーはそのファイルを優先して読みます（書かれなかった場合は画面の末尾）。画面から流れた結論を取りこぼしません。
- 部下がタイムアウト・エラーになってもハブは止まりません。その部下の結果は `(FAILED: …)` としてリーダーに渡り、リーダーが再割り当て・分割・中止を判断します。同じステップで後に控えていた書き込み役は `(SKIPPED …)` になり、実行されません。
- リーダー自身がタイムアウトした場合はハブを終了します。

### 停止と通知

- boss ペインの右クリック **ターン停止**（CLI: `herdr-turns turn-stop`）で実行中のハブを止めます。作業中の部下はそのまま残るので、必要なら各ペインで中断してください。
- ハブの開始（チーム起動）・終了・停止・エラー、「ターン制を開始...」の失敗は Herdr の通知で表示されます。

自己進化の `--from-here`（director/coder/reviewer ネスト）とは**別経路**です。

### いちばん簡単な始め方: 「ターン制を開始...」（チームを自動で作る）

1. 新しいタブ（ペイン 1 つ）でリーダーにしたい AI（Claude Code / Codex / Cursor など）を起動する
2. そのペインを右クリック → **ターン制を開始...**
3. 目的（goal）・ターン数（1〜10）・部下の人数（reports、1〜7）を入力して Enter

すると次を自動で行います。

- タブを `1 + 人数` 枚のペインに分割（2 段のグリッド）し、`boss` / `agent-a`〜 と命名
- 各部下ペインで**リーダーと同じ種類の AI** を `herdr agent start` で起動（並列）
- 全員の準備ができたら、そのままリーダーハブを開始（バックグラウンド）

部下に付く起動オプション（種類ごとの既定値。権限確認を省いて並列作業が止まらないようにするため）:

| AI | オプション |
| --- | --- |
| Cursor | `--yolo` |
| Claude Code | `--dangerously-skip-permissions` |
| Codex | `--full-auto`（サンドボックス内で自動承認） |
| Gemini / Qwen | `--yolo` |
| Copilot | `--allow-all-tools` |
| その他 | なし |

- これらは**確認なしでファイル操作やコマンド実行を行う**モードです。信頼できる作業フォルダでだけ使ってください。
- 初回起動時に AI 側の確認画面（フォルダの信頼、権限モードの同意など）が出た場合は、そのペインで手で答えてください。各部下は最大 5 分まで準備完了を待ちます。自動では承認しません。
- 準備できなかった部下がいるとハブは開始せず、作ったペイン（と起動した AI）を閉じて元の 1 ペインに戻し、通知で知らせます。経過とエラーは `hub-notes/TURN_SPAWN.log` に残ります。
- CLI では `herdr-turns turn-spawn 3,"目的" --reports 5`。`--agent-arg` を付けると既定オプションを置き換え、`--kind` で種類を指定できます。

### 手動で組む方法（右クリックメニュー）

スラッシュ付き `/turn-init` などはエージェントへの指示と誤解されやすいので、**ペイン右クリック**から起動してください。
右クリックに「自己進化ループ」は出ません（自己進化は CLI の `--from-here` のみ）。

1. **シングルペイン**のタブでペインを右クリック → **ターン制を初期化**
   - 2×2 分割 + 既定名 `boss, agent-a, agent-b, agent-c`
   - この段階では「ターン開始...」は出ません
2. 各ペインで AI を起動（命名は init 済み。`/turn-run` 相当は bind で揃える）
3. **boss** ペインだけ右クリック → **ターン開始...** → 目的とターン数を入力
   - agent-a/b/c にはターン開始も自己進化も出ません

CLI（スラッシュ無し）でも同じことができます:

```bash
herdr-turns turn-init
# boss ペインの環境で:
herdr-turns turn-run 3,"ここに目的"
```

### `/turn-init` — 分割と名前付け

| 項目 | 内容 |
| --- | --- |
| 前提 | **現在タブがシングルペインのみ** |
| 引数なし | `boss,agent-a,agent-b,agent-c` |
| 数字のみ | `turn-init 6` → `boss,agent-a`〜`agent-e`（2〜8） |
| 動作 | 名前数に合わせて 2 段のグリッドに分割（4 なら 2×2、6 なら 3×2、8 なら 4×2。列幅は均等）→ 視覚順（上→下・左→右）で `pane rename`（agent がいれば `agent rename` も） |
| dry-run | 分割・改名はしない |

```bash
herdr-turns /turn-init
herdr-turns turn-init boss,agent-a,agent-b      # 3 名にしたいとき
herdr-turns turn-init 8                         # boss + 部下 7 名（4×2）
herdr-turns turn-init --dry-run                 # 確認のみ
```

### `/turn-run` — ハブ起動

リーダーペイン内で実行します。

| 自動割当 | 内容 |
| --- | --- |
| bind | 起動前に pane ラベル → 生きている agent へ `agent rename` を再適用 |
| `--leader` | 現在ペインの名前（agent 名、無ければ pane ラベル） |
| `--participant` | 同じタブの他ペイン（最大 3。agent 名優先、なければ pane ラベル） |
| `--turns` / `--goal` | 引数の `TURNS,"goal"` |
| その他既定 | `--daemon`、`--notes-dir ./hub-notes`、`--workdir "$PWD"` |

```bash
herdr-turns /turn-run 3,"リリース判定まで進める"
herdr-turns turn-run 3,"リリース判定まで進める"
herdr-turns /turn-run --dry-run 3,"demo"   # 割当確認のみ
```

長形式（同等）:

```bash
herdr-turns \
  --leader boss \
  --participant agent-a \
  --participant agent-b \
  --participant agent-c \
  --turns 3 \
  --goal "リリース判定まで進める" \
  --notes-dir ./hub-notes \
  --workdir "$PWD"
```

| フラグ | 意味 |
| --- | --- |
| `--leader` | ハブ役 |
| `--participant` | 部下プール（1〜7。リーダーは含めない） |
| `--order` | 訪問順のヒント（実順はリーダーの `NEXT` が優先） |
| `--steps-per-turn` | 1 ターンのリーダーステップ数（既定 `max(部下数, 4)`、上限 12） |

### リーダーが画面に出す形式

返答の 1 行目には、ランナーが指示するステップ識別行（例: `HUB-DIRECTIVE T1-S2`）を単独で書きます。ランナーは**この行より後ろだけ**を読むので、画面に残った前ステップの返答や、指示文に含まれる書式例を誤って拾いません。識別行がない場合は 1 回だけ書式の再送を求め、それでも無ければ画面全体から読み取ります（`TURN*_HUB.md` に `MARKER_MISSING` と記録）。

```text
HUB-DIRECTIVE T1-S2
NEXT: agent-a
ROLE: dev.implement
INSTRUCTION: 設計どおりに API ハンドラを実装する
NEXT: agent-b
ROLE: qa.review
INSTRUCTION: 前ステップで実装した認証処理をレビューする
NEXT: agent-c
ROLE: research.codebase
INSTRUCTION: 次に触る画面のコードを洗い出す
STATUS: CONTINUE
```

→ agent-a（書き込み）を実行しながら、agent-b と agent-c（読み取り）が同時に動きます。書き込み役が 2 人以上いれば、書いた順に 1 人ずつ実行されます。

| フィールド | 必須 | 意味 |
| --- | --- | --- |
| `NEXT` | 推奨 | report pool 内の名前。カンマ区切り（例: `agent-a, agent-b`）か NEXT ブロック複数でウェーブ。**省略時のみ** `--order` の default（1 人）。pool 外は 1 回再送、それでも不正なら **fail** |
| `ROLE` | 推奨 | 組織図のキー（`qa.review` など）または短い役割名。pane ラベルが `AI/役割(部署)` になる |
| `MODE` | 任意 | `read` / `write`。組織図にない役割で並列にしたいときに `read` を付ける |
| `INSTRUCTION` | 推奨 | そのステップの作業内容（複数行可） |
| `STATUS` | 推奨 | `CONTINUE` / `DONE`（目的達成、`COMPLETE.md` を書く）/ `STOP` / `ESCALATE`（`NEEDS_OWNER.md` を書く） |

### pane→agent bind

`/turn-init` は分割直後に **pane ラベル**を付ける（agent 未起動なら agent rename はスキップ）。各ペインで AI を起動したあと `/turn-run` が **bind** し、pane ラベルを生きている agent 名へ揃える。名前解決は agent 名優先、無ければ pane ラベル。

### 実行中のペイン表示名（AI/役割）

ハブ実行中、部下ペインの **pane ラベル**は検出された AI 種別に役割を付けた形になります（例: `cursor/検証役`、`claude/実装`）。

| 時点 | 表示 |
| --- | --- |
| turn-init / 待機中 | `agent-a` / `agent-b` / `agent-c`（boss は `boss`） |
| turn-run 開始直後 | まず `cursor` のように **AI 種別のみ** |
| リーダーが `ROLE:` を任命したステップ | `cursor/検証役` のように **AI/役割** |
| ハブ終了（成功・中断・例外） | 再び `agent-a` / `agent-b` / `agent-c`（と `boss`） |

- `NEXT:` は常にスロット名（`agent-a` など）。表示ラベルは変えてもルーティング名は変えない
- agent rename は英数字のみなので、スラッシュ付き表示は **pane ラベル**側に載せる

### 直前手渡し（prior handoff）

同じターンのステップ 2 以降、次の部下の assignment に直前ステップの全メンバーの名前・ROLE・MODE・画面末尾の要約を付ける（並列ウェーブでも最後の 1 人だけにならないよう、メンバーごとに均等に切り詰める）。ステップ 1 は `_(なし)_`。

`TURN*_HUB.md` はステップごとに書き出されるため、途中でタイムアウトしてもそこまでの記録が残ります。

成果物は `notes-dir` の `TURN*_HUB.md` / `TURN*_LEADER_STEP*.md` / `TURN*_WORKER_*` など。

---

## 2. `/auto-yes` — 確認ダイアログの自動 Yes

**既定はオフ。** 有効にすると、エージェントが次のような確認で止まったとき自動で Yes を選びます。

```text
Parser skipped input between top-level statements

Do you want to proceed?
❯ 1. Yes
  2. No
```

```bash
herdr-turns /auto-yes          # 有効化（バックグラウンド watcher）
herdr-turns /auto-yes          # もう一度で無効化
herdr-turns auto-yes status    # 状態確認
```

| 項目 | 内容 |
| --- | --- |
| 操作 | 番号付き Yes なら `1`+Enter。`[Y/n]` なら `y`+Enter（Esc は送らない） |
| 自動承認しないもの | `rm -rf`、`git push --force`、`git reset --hard`、`git clean -f`、`DROP TABLE`、`sudo`、`--no-verify`、`terraform apply/destroy`、`kubectl delete` などを含む確認。ログに警告を出し、手動の回答を待つ |
| 状態ファイル | `~/.config/herdr/auto-yes.json` |
| ログ | `~/.config/herdr/auto-yes.log` |

リーダーハブや自己進化の実行中に確認で止まる場合に併用できます。不要になったら必ず OFF にしてください。

---

## 3. 自己進化ループ（`--from-here`）

ネスト Herdr を隣ペインに立ち上げ、2×2 で director / coder / reviewer を回す公式ワークフローです（最大 10 ターン）。

```bash
# Herdr 管理ペイン内
herdr-turns --from-here --daemon --turns 5 \
  --goal "エラー処理を改善する" \
  --workdir "$PWD"
```

- 進捗: `tail -f ./herdr-turns-notes/runner.log`
- 終了後: `自己改善yyyymmddhhmmss.md` / `notes-dir/SUMMARY.md`（成功時は `COMPLETE.md`）
- 再開: `--resume --notes-dir ...`

詳細（VERDICT、stall、constraints、webhook など）は [`FORK.md`](./FORK.md) の「マルチエージェント自動化」を参照。

---

## チームモード（turn-team）

リーダー 1 人とメンバー最大 3 人（合計 4 ペイン）で、目的に向かって step を回す進行役です。各ペインでは先に AI エージェントを起動しておきます。`herdr-turns turn-team` が、リーダーの計画（`plan.json`）の受け取り、メンバーへの依頼、返信の回収を仲介します。メンバー同士が直接やり取りする配線はありません。

### 前提

- `herdr-turns` と、同じフォルダの `herdr_agent_turns.py` が PATH 上にあること（冒頭のインストール手順）。TUI のメニューも PATH の `herdr-turns` を呼びます。
- 使うペインで、コーディングエージェントが起動していること。
- 「チームを再開...」と「チームの状況...」は、**ローカル接続の TUI だけ**に出ます（リモートの endpoint では出ません）。リモートでは CLI の `turn-team resume` と `status.md` を使ってください。

### 流れ

1. **開始**: リーダーにしたいペインを右クリック →「チームを開始...」。
   - 目的、step 上限（1〜20、**既定 10**）、メンバー 1〜3 行（AI が動いているペインを ◀▶ で選ぶ。役割と読取/書込も選ぶ）を入れます。
   - 作業フォルダに `team-notes/<日時>/` が作られます。
2. **状況確認**: チームのペインを右クリック →「チームの状況...」（下記「状況ボード」）。ファイルでは `status.md`（人向け）、`tasks.json`（機械向け）、`team.log`（進行役のログ）を見られます。
3. **ASK**: リーダーが計画で `status: "ASK"` を返すと、チームは止まって通知します（outcome は `asking`）。`status.md` に質問と再開の例が出ます。
4. **再開**: リーダーだったペインを右クリック →「チームを再開...」（下記「再開」）。
5. **停止**: チームのどのペインでも右クリック →「チームを停止」。実行中の task は終わるまで待ちます（待つのは、その run の `timeout_min`（既定 30 分）までです）。

レビュー・検証で `REVISE` が返ったときの自動の差し戻しは、[VERDICT と自動差し戻し](#verdict-と自動差し戻し) を参照してください。

### 役割

| 画面の役割（ja） | role キー | 既定の権限 |
| --- | --- | --- |
| 実装 | `impl` | 書込 |
| レビュー | `review` | 読取 |
| 検証 | `test` | 読取 |
| 調査 | `research` | 読取 |

- 自由入力の role（英小文字で始まる `a-z0-9_-`、32 文字まで）も使えます。役割一覧にない role は書き込み扱いになるので、相談役・検証役には `:read` を付けてください。
- 同じ step の中では、書き込み役は 1 人ずつ、読み取り役は並列に動きます。

### リーダーの計画（plan.json）

リーダーは自分では作業せず、進行役が指定したパスに `plan.json` だけを書きます。`schema_version` は 1 と 2 を受け付けます（進行役の例示は 2）。

```json
{
  "schema_version": 2,
  "nonce": "（進行役が指示した値）",
  "status": "CONTINUE",
  "summary": "実装してから検証する",
  "tasks": [
    {"id": "s1-impl", "to": "impl", "kind": "implement", "instructions": "指摘どおり修正する"},
    {"id": "s1-verify", "to": "test", "kind": "verify", "depends_on": ["s1-impl"],
     "instructions": "修正を検証し、VERDICT を書く"}
  ]
}
```

- `status`: `CONTINUE`（tasks を実行）/ `DONE`（目的を達成）/ `ASK`（利用者の判断が必要）/ `STOP`（中止）。
- v2 の `kind`（任意）: `implement` / `review` / `verify`。`depends_on`（任意）は**同じ plan の中**の task ID の配列で、循環は不可。
- メンバーは結果を画面ではなく、指定された `reply.md` に書きます（1 行目は nonce、最後の行は `REPLY_END`）。

### VERDICT と自動差し戻し

`kind` が `review` または `verify` の task は、返信に次の行を書きます。

```text
VERDICT: REVISE
REASON: テスト X がまだ失敗する。Y を直すこと。
```

- 値は `APPROVE` か `REVISE`。`REASON:` は任意です。
- 大文字小文字は区別しません。全角コロン（`：`）と、コロンの前後の空白も許容します。行頭・行末の空白は無視されますが、**1 行にその項目だけ**を書いてください。
- コードフェンス（`` ``` `` で囲んだ部分）の中の行は無視します（例として書いた VERDICT は判定に使われません）。
- 異なる VERDICT（または REASON）が複数あると矛盾として扱い、自動判定はしません。VERDICT がない場合も同じで、つながっている task は「リーダーの判断待ち」で止まり、次の計画でリーダーが判断します。

`REVISE` のときは、`depends_on` のうち `kind: "implement"` の task を REASON 付きでやり直させ、同じチェックをもう一度実行します。`depends_on` に implement がない場合（kind を省略した場合など）は、依存先のうち**書き込み役の task** が差し戻し対象です。どちらもないときは差し戻さずにエラーにします。自動差し戻しは **review / verify の task ごとに 2 回まで**です。それでも承認されなければ、つながっている task を止めて、次の step のリーダー計画（または ASK）に回します。

### 役割の説明ファイル（brief_file）

チームの定義ファイル（`turn-team start --team team.toml`）では、メンバーごとに役割の説明ファイルを指定できます。長い役割の説明を、毎回のプロンプトに埋め込まずに渡すための仕組みです。

```toml
goal = "研修資料を受講者の立場で点検する"

[[member]]
pane = "pane-1"
role = "leader"

[[member]]
pane = "pane-2"
role = "clerk"
mode = "read"
instructions = "受講者の立場で資料に反応する"   # 使命の 1 行要約（リーダーのメンバー一覧にも出ます）
brief_file = "briefs/clerk.md"                  # team.toml のあるフォルダからの相対パス
```

- 説明ファイルは UTF-8 の Markdown で、256 KiB まで。どこかの行に単独で `BRIEF_TOKEN: <英数字 8〜32 文字>` を 1 つだけ書きます（コードフェンスの中の行は数えません）。トークンは、説明ファイルを作るたびに乱数で作り直してください。
- そのメンバーへの task のプロンプトには、説明ファイルの**パスだけ**が入り、本文とトークンは入りません。メンバーは最初にそのファイルを読み、返信の本文に `BRIEF_ACK: <BRIEF_TOKEN の値>` を 1 行で書きます。
- リーダー（`role = "leader"`）にも指定できます。リーダーへの計画の依頼にはパスだけが入り、リーダーは `plan.json` に `"brief_ack": "<BRIEF_TOKEN の値>"` を書きます（schema_version 1・2 のどちらでも使える任意の項目。文字列以外は計画のエラー）。
- 進行役は `BRIEF_ACK`（リーダーは `brief_ack`）を照合します。無い・一致しないときは **1 回だけ**書き直しを頼みます。書き直しが時間内に終わらない、または形式が崩れたときは、最初の有効な返信（計画）を使います。それでも一致しなければそのまま進め、警告を `tasks.json`（task または plan の `warning`）・`status.md`（「警告」）・`team.log`（`event=brief-ack-mismatch`）に残します。
- 説明ファイルが無い、読めない、256 KiB を超える、`BRIEF_TOKEN` が無い・複数あるときは、開始（と再開）の時点でエラーになります。CLI の `--member` では指定できないので、チームの定義ファイルを使ってください。

### 再開

再開できる outcome は `step-limit` / `asking` / `stopped` / `stopped-by-leader` / `failed` / `plan-invalid` です。step は**再開を含めて合計 20 まで**で、追加 step 数は残りの枠の中で指定します（既定 3）。

- **TUI**: リーダーだったペイン（AI が動いていて、チームや対話に参加していないもの）を右クリック →「チームを再開...」。
  - 対象は、そのペインの作業フォルダの `team-notes/` にある新しい順 20 件の run のうち、そのペインがリーダーだった最新の run です。outcome が上の 6 種類のどれかで、step がまだ 20 未満のときだけメニューに出ます。
  - フォームには run 名・outcome・完了した step 数が出ます。`asking` のときは「ユーザーの返信（任意）」欄も出ます。
- **CLI**（どの run でも指定できます）:

  ```bash
  herdr-turns turn-team resume --run-dir ./team-notes/<日時> --extra-steps 3 \
    --owner-reply 'この方針で進めてよい' --daemon
  # 返信をファイルで渡す場合（UTF-8）
  herdr-turns turn-team resume --run-dir ./team-notes/<日時> --owner-reply-file ./reply.txt --daemon
  ```

  - 進行役が実行中に落ちて outcome が `running` のまま残った run も、CLI の resume なら `failed` として再開できます（TUI のメニューには出ません）。

**返信ファイル**: TUI の返信は `run_dir/owner-reply-<pid>-<時刻>.txt`（Unix では 0600）に保存して進行役に渡します。進行役は、検証（outcome、step 上限、ペイン、ロック）が通って実行を登録できてから、このファイルを削除します。再開に失敗したときはファイルが残り、同じ文面で再試行すると再利用されます。`--owner-reply-file` で指定したファイルのうち、削除されるのは run_dir 直下の `owner-reply-*.txt`（シンボリックリンクではないもの）だけです。自分で用意したほかのファイルは消えません。

**起動待ち**: 再開ボタンを押すと、フォームは「開始中…」（英語 UI では「starting…」）になり、進行役の起動確認を待ちます（最大 15 秒程度）。失敗するとフォームにエラーが出て、修正して再試行できます。待っている間に Esc で閉じてもかまいません。結果（「チームを再開しました」/「チームを再開できません」）は通知で届きます。

### 状況ボード（「チームの状況...」）

実行中のチームのペイン、または再開できる run のリーダーペインで右クリックすると開けます（ローカル接続のみ）。目的・outcome・step・リーダーの要約と、task ごとの step / task / 担当 / 種類 / 状態 / attempt / VERDICT を表で表示します。`tasks.json` が変わると、約 1 秒ごとの確認で自動的に更新されます。

| 操作 | 動作 |
| --- | --- |
| ホイール | 表をスクロール（返信表示中は本文をスクロール） |
| ↑↓ / PgUp・PgDn | 行を選択 / 1 ページ移動（返信表示中は本文をスクロール） |
| クリック | 行を選択 |
| Enter / ダブルクリック | 選んだ task の `reply.md` を表示（run_dir 内のもののみ。16 KiB・200 行まで） |
| Esc | 返信表示を閉じる。もう一度押すとボードを閉じる |
| r | 再読み込み |

### 記録

`team-notes/<日時>/` に次のファイルが残ります。

- `tasks.json`: 計画・task・outcome の記録。再開とボードもこれを読みます。
- `status.md`: 人が読む状況のまとめ。ASK の質問と再開例もここに出ます。
- `team.log`: 進行役のイベントログ（daemon の出力もここ）。うまく動かないときはまずここを見てください。
- `cases/main/steps/<NN>/…/plan.json`、`cases/main/tasks/<id>/attempt-<n>/reply.md`: リーダーの計画とメンバーの返信。

### インストール済みのスクリプトが古いとき

TUI と CLI は PATH の `herdr-turns` を呼び、それが同じフォルダの `herdr_agent_turns.py` を実行します。`~/.local/bin/herdr_agent_turns.py` が古いと、`turn-team resume` などの新しい機能が使えず、再開フォームにエラーが出ます。次のどちらかで更新してください。

```bash
# 公式インストーラをもう一度実行する
curl -fsSL https://raw.githubusercontent.com/kuwa2005/herdr/master/distribution/install.sh | sh
# またはリポジトリから入れ直す
install -m 755 scripts/herdr-turns ~/.local/bin/herdr-turns
install -m 755 scripts/herdr_agent_turns.py ~/.local/bin/herdr_agent_turns.py
```

実行中の進行役は古いコードのまま動き続けます。新しいコードは次の開始・再開から使われます。

## 協議モード（turn-forum）

2〜4 人の AI（参加者）が、進行役の中継なしに、互いに名指しで質問・反論・事実確認をし合うための進行役です。進行役のペイン（コマンドを実行したペイン）は議題・参加者・役割・上限を渡して開始し、最後に `RESULT.md` を読んで判断とまとめを書きます。途中の中継はしません。

参加者どうしが直接 `herdr agent prompt` を叩くことはありません。投稿はファイルに書かれ、ランナーだけが受理・番号付け・配達をします。だから次が守られます。

- 送り先は開始時に決めた参加者のペインだけ（開始時にペイン ID に固定し、名前を探し直さない）。進行役は参加者になれない。
- 空いている（idle / done）と確かめられたペインにだけ送る。作業中・確認待ち（working / blocked）や、状態が読めない・知らない状態のペインには送らず、空くまで待つ。
- 本文はファイルで受け渡す（画面は読まない。プロンプトにはファイルのパスと番号だけを書き、他の人の本文を貼り付けたり要約したりしない）。
- 発言数・起床回数・時間の上限をランナーが強制する。
- 1 人が応答しなくても、他の人への配達は続く（誰かの返事を待って全員が止まることがない）。

### 始め方（CLI）

```bash
# 進行役のペインで（HERDR_PANE_ID が要る）
herdr-turns turn-forum start \
  --member pane-38=law:posts=3 --member pane-39=ops --member pane-40=design \
  --role "law=法令の根拠を確かめる" --role "ops=運用の実態から反論する" \
  --topic-file agenda.md
```

- `--member ペイン=名前[:posts=N][:wakes=N]`（2〜4 人）。名前（英小文字・数字・`-`・`_`）は投稿の宛先（`TO`）に使います。ペインは名前・ラベル・ID のどれでもよく、開始時に ID に固定します。使用量の上限が低い AI（Codex など）は `posts=3` のように発言数を下げます（起床回数の既定は、その 2 倍）。
- `--topic` または `--topic-file` で議題を渡します。`--role 名前=役割` は任意です。
- 既定でバックグラウンド（daemon）で動きます。`--foreground` でその場で動かします。`--dry-run` は参加者の解決結果だけを表示します。
- 止めるとき: 進行役か参加者のペインで `herdr-turns turn-forum stop`。配達中の待ちを切り、配達中の返信を回収してから結果を書いて終わります（すでに書き終わっている返信は受理します）。60 秒たっても終わらない配達は `RESULT.md` に「未回収の配達」として書き、その後に届いた返信は受理しません。
- 右クリックのメニューと進捗表示はまだありません。

### 進み方

1. **独立意見（ラウンド0）**: 全員に議題を配り、各自が `open`（意見）か `pass` を 1 通書きます。この間は他の人の意見を見せません。欠席扱い（下記）の人を除く全員がそろったら次に進みます。
2. **相互の議論**: 手の空いた人に、未読の投稿（自分宛てと全員宛て）を配ります。ラウンドで全員を待ち合わせることはしません。配達票には「#N までの未読」を書き、投稿の番号順を保ちます。未読が無い人は起こしません。
   - 配達票に載せるのは、自分宛てと全員宛ての投稿のファイルだけです。ほかの参加者どうしの投稿は件数だけを書きます。
   - 配達票には、本人の受理済みの投稿の番号と種類も載せます（自分の投稿を正しい番号で引用できるように）。
   - 独立意見の段階で受理するのは `open` と `pass` だけです。配達票にも、確かめた事実は `open` の本文に書くよう案内します。
   - 返信を受理できたときに、その配達票の投稿を既読にします。返信が無い・受理できない形・時間切れだった起床の未読は、次の起床でもう一度配ります。独立意見の起床は投稿を見せないので、何も既読にしません。
3. **終了**: 次のどれかで終わり、`RESULT.md` を書いて進行役に通知します。
   - 配達する仕事が無くなった（`quiet`）／全員が `close` か上限に達した（`all-closed`）
   - 全体の発言数の上限（`total-posts`）／全体時間の上限（`time`）／停止（`stopped`）
   - 終了処理の間は、新しい `question` と `rebuttal` を受け付けません。

公平のため、同じ人を続けて起こすのは 2 回まで（ほかに起こせる人がいないときは例外）。同じ相手への質問は 3 回続けてまで、答えを待っている自分の質問は 2 件まで。質問は名指しだけで、全員宛て（`TO: *`）の質問は受け付けません（全員に聞きたいときは 1 人ずつ聞きます）。

### 投稿の書式

参加者は、配達票（`inbox/<名前>/wNNN.md`）に書かれた `outbox/<名前>/wNNN.md` だけに書きます。1 ファイルに複数の投稿を書けます（1 回の起床で受理するのは 3 通まで）。

```text
<配達票にある番号（nonce）>
=== POST
FROM: law
TO: ops            # 参加者の名前 1 人か *（全員）
KIND: question     # open / question / answer / rebuttal / agree / fact / pass / close
IN_REPLY_TO: 12    # answer・rebuttal・agree では必須
SOURCE: 労働基準法第32条（e-Gov）   # fact では必須。確かめていなければ unverified
---
本文
POST_END
REPLY_END
```

- 各投稿は `=== POST` の行で始め、`POST_END` の行で閉じます。`POST_END` が抜けている投稿や、本文に `POST_END` だけの行がある投稿（2 通がまとまったり、途中で切れたりするもの）は、その投稿だけを拒否します。`=== POST` より前に書いた行も拒否します。
- 1 行目の番号が違う、または最後の行が `REPLY_END` でないときは、ファイル全体を受理しません（書きかけを拾わないため）。返信がないときは 1 回だけ催促します。ただし、その起床で起床回数を使い切ったときは催促しません（使用量を守るため）。
- ファイルが完成していれば、投稿ごとに受理・拒否します。拒否した理由は本人の次の配達票にだけ書きます（参加者以外への宛先、自分宛て、`IN_REPLY_TO` の誤り、出典のない `fact`、上限超過など）。
- `pass`・`close` と拒否された投稿は発言数に数えません（起床回数には数えます）。

### 上限（既定）

| 項目 | 既定 | フラグ |
| --- | --- | --- |
| 1 人の発言数 | 8 | `--posts-per-member` / `--member …:posts=N` |
| 全体の発言数 | 40 | `--max-posts` |
| 1 人の起床回数（催促も 1 回） | 12（posts を下げた人は posts×2） | `--wakes-per-member` / `--member …:wakes=N` |
| 1 人の全員宛て（*）投稿（独立意見の open は数えない） | 5 | `--star-per-member` |
| 全体時間 | 45 分 | `--minutes` |
| 空くまで待つ上限（1 回） | 10 分 | `--idle-wait-min` |
| 1 回の作業の待ち上限 | 15 分 | `--timeout-min` |
| 1 投稿の文字数 | 8000 | `--max-chars` |

- 発言数の上限に達した人からは `pass`・`close` と、自分宛ての質問への `answer` だけを受け付け、起こすのは自分宛ての質問が来たときだけにします（この `answer` は本人の発言数には数えず、全体の発言数には数えます）。起床回数の上限に達した人は起こしません。その人宛ての質問は未回答として残し、質問した人に知らせます。
- 空くまで待つ上限を超えた人は「応答なし（stalled）」にし、空いたら自動で配達を再開します。同じ協議で 2 回目なら「欠席（absent）」にして、以後は起こしません。返信が無い・受理できない形のままのときも同じ扱いです。
- 確認待ち（blocked）になった参加者は、herdr の通知で「協議: ペイン名 が確認待ち」とだけ知らせます（確認の中身は書きません）。協議中は自動 Yes を使いません。

### 認証情報らしき記述

誤検知の少ない形だけ（秘密鍵の見出し `-----BEGIN … PRIVATE KEY-----`、`AKIA…`、`ghp_…`、`github_pat_…`、`xox…-`、`sk-…`（32 文字以上）、`AIza…`）を調べ、当たった投稿だけを拒否します。値はログ・記録・`RESULT.md` のどこにも書きません。元の outbox ファイルは消さないので、`RESULT.md` に出るパスを進行役が確認して削除してください。検出は補助で、網羅していません。議事録などへ転記する前に、進行役が中身を確認してください。

### 記録

`<作業フォルダ>/forum-notes/<日時>/`（`--run-dir` / `--notes-dir` で変更可）に残ります。作業フォルダが git 管理下で `forum-notes/` が無視されていないときは、開始時に `.gitignore` へ足すよう表示します（自動では足しません）。

- `RESULT.md`: 進行役向けの結果。終了理由、各人の起床・発言数と状態と停止理由（`close` か、発言・起床の上限か）、各人の最初の意見、合意点（`agree` が付いた投稿と付けた人）、対立点（未解決の `rebuttal`）、未回答の質問、事実の一覧（出典あり / 未確認、異論つき）、受理しなかった投稿（定型の理由コードつき）、本人に届かなかった名指しの反論、参加者ごとの未配達の未読の件数、未回収の配達、認証情報で拒否した投稿の場所。どれも投稿番号つきの一覧で、要約や事実認定はしません。
- `draft.md`: 結論の草案。空欄で、進行役が書きます。
- `posts/NNNN.md`・`board.jsonl`・`transcript.md`: 受理した投稿の正本。
- `forum.json`（状態。受理しなかった投稿は理由コードだけを `rejection_details` に残し、本人が書いた値は写さない）、`forum.log`（ランナーのログ。拒否は `code=` つき）、`daemon.log`、`inbox/`・`outbox/`（配達票と参加者の返信）。

### 既知の制限

- 参加者が他の参加者の outbox や記録を書き換えることは、同じ OS ユーザーでは防げません。想定しているのは誤操作と暴走で、悪意のある AI の隔離ではありません。「ファイルを編集しない」も AI への指示で、強制ではありません。
- 送る直前に相手が空いていることを確かめますが、確かめてから送るまでの間に人の手入力や別のプログラムが同じペインを触ると、割り込みになります。協議中のペインは手で触らないでください。チーム・対話・ハブ・協議のランナーどうしは、同じペインを同時に使えないようにしてあります。
- 作業の待ち上限を超えた回の返信は、あとで書かれても受理しません（その回の未読は次の起床で配り直します）。
- ハブの部下のペインは実行中の記録に載らないため、ハブの部下のペインでも協議を始められてしまいます（対話・チームと同じ、既存の穴）。
- 開始時の参加者の名前は、サーバー全体のペイン名・エージェント名から探します。別のタブに同じ名前があると取り違えることがあります（対話・チームと同じ）。開始後はペイン ID に固定するので、実行中に取り違えることはありません。迷うときは `--member` にペイン ID を書いてください。

## 送信の安全と追跡（agent prompt --require-idle と送信ログ）

AI エージェントを道具から操るときに、「作業中の相手に割り込まない」「どのペインに届いたかを後から追える」ための機能です。

### `herdr agent prompt --require-idle`

```bash
herdr agent prompt reviewer "…" --require-idle
```

- 相手の状態（`agent_status`）が `idle` か `done` のときだけ送ります。`working`・`unknown` は、文字を入力する前にエラー `agent_not_idle` で断ります。`blocked` は、これまでどおり `agent_blocked` で断ります。
- 旗を付けないときの動きは、これまでと同じです（作業中の相手にも送れます）。
- 状態の検出には遅れがあるので、割り込みを完全には防げません。「送る直前に見た状態が idle/done だった」ことを保証するものです。
- 古いサーバーはこの旗を知らずに無視して送ってしまうので、CLI は送る前にサーバーの能力（`agent_prompt_require_idle`）を確かめ、無ければ何も送らずに `capability_unavailable` で終わります。サーバーを新しい herdr で起動し直してください。

### 送信ログ（宛先のペインを残す。本文は残さない）

サーバーログ（`herdr-server.log`）に、入力系の要求ごとに次の行が出ます（kuwa2005/herdr #66）。

| event | 出るとき | 主な欄 |
| --- | --- | --- |
| `api.input.target` | `agent.prompt`、`pane.send_text`・`pane.send_input`（`pane run`）・`pane.send_keys` の要求1件につき1行。断ったときも出ます | `request_id`、`method`、`input_target`（渡された宛先の文字。64文字を超えるものは本文の書き間違いとみなして書かない）、`pane_id`（解決後。分からなければ `-`）、`text_chars`（文字数）、`key_count`（キーの数）、`outcome`（`queued`＝送信の列に入れた・`sent`・`rejected`・`submit_failed`）、`error_code`（断ったときのエラーコード。`agent_not_idle` など） |
| `api.input.completed` | `agent.prompt` の送信が終わったとき | `request_id`、`pane_id`、`outcome`（`completed`＝文字と Enter を書き終えた・`timeout`＝入力の前に時間切れ・`failed`） |

- 送った本文はログに書きません（認証情報がログに残らないように）。本文の記録は、これまでどおりセッションの記録（`[session] journal`）の設定に従います。
- `completed` は「文字と Enter を書き終えた」ことで、相手が回答を書き終えたことではありません。

---

## 単発の問い（turn-ask）

進行役が、すでに AI が動いている 1 ペインへ問いを送り、回答を**ファイル**で受け取るためのコマンドです。画面（`herdr pane read`）は読みません。長い回答が欠けることがあるためです。

```bash
herdr-turns turn-ask --pane w3F:p4 --out /path/answer.md \
  --prompt-file question.md [--timeout-min 15]
herdr-turns turn-ask --pane worker --out /path/answer.md \
  --prompt "この差分の要点を書いて"
```

- `--pane` は pane_id か一意なラベル。`--out` は回答ファイルの絶対パス。問いは `--prompt` か `--prompt-file` のどちらか一方。同じラベルが複数あるときは送らず、終了コード 2 です。
- 送る前に、相手の `agent_status` が `idle` か `done` になるまで待ちます。`working` と `blocked` は待ちます。`unknown`、ペインが無い、状態が取れないときは送らず、終了コード 2 です。
- 送ったあとは、`working` を最大 15 秒待ち、そのあと `idle` / `done` / `blocked` まで待ちます。回答ファイルが先にそろっても、相手が落ち着くまで短い上限つきで待ってから返します。
- 問いの本文のあとに、回答を `--out` に書くこと、1行目は今回の照合用の値（nonce）だけ、最終行は `ANSWER_END` だけ、という指示を付けます。
- 受理するのは、1行目が nonce と完全一致し、かつ最終行が `ANSWER_END` のときだけです。書きかけは受理しません。古い回答ファイルは消さず、nonce の不一致で弾きます。
- 回答がそろわないときは 1 回だけ催促します。画面を読んで代わりにしません。
- `herdr agent prompt --wait` は使いません（短い待ちで `agent_prompt_stalled` になるため）。`--wait` なしで送り、状態を見て完了を待ちます。

終了コード:

| コード | 意味 |
| --- | --- |
| 0 | 受理（今回の nonce と終端行がそろった） |
| 1 | 送ったが回答がそろわない（時間切れを含む） |
| 2 | 送る前に中止（送っていないと確かめられる場合だけ） |
| 3 | 配送不明（prompt を呼んだ後の異常。再送の根拠にしない） |

標準出力の最後の 1 行は、機械が読む JSON です。例: `{"result":"accepted","pane":"w3F:p4","out":"/path/answer.md","nonce":"NONCE-…"}`。

---

## 4. よく使うコマンド早見表

| やりたいこと | コマンド |
| --- | --- |
| AI 起動済みの 1 ペインからチームを自動作成して開始 | 右クリック「ターン制を開始...」または `herdr-turns turn-spawn 3,"目的" --reports 3` |
| シングルペインから 2×2 + 命名（AI は手動起動） | 右クリック「ターン制を初期化」または `herdr-turns turn-init` |
| リーダーハブ開始 | boss 右クリック「ターン開始...」または `herdr-turns turn-run 3,"目的"` |
| リーダーハブ停止 | boss 右クリック「ターン停止」または `herdr-turns turn-stop` |
| 確認を自動 Yes | `herdr-turns /auto-yes` |
| auto-yes 状態 | `herdr-turns auto-yes status` |
| ネスト自己進化 | `herdr-turns --from-here --daemon --turns N --goal "..." --workdir "$PWD"` |
| 単体テスト | `python3 -m unittest scripts.test_herdr_agent_turns -q` |
| AI エージェントのペインの文字を herdr でコピー | **Shift を押しながらドラッグ**（エージェントにマウスを渡さず、herdr が選択して全文をコピー。通常のドラッグはエージェント側の選択になり、エージェントの都合で文字数が切られることがある） |
| ペインの既定名 | 名前のないペインには自動で `pane-1`, `pane-2`… が付く（サーバー全体で重複なし）。「ペイン名を変更」で変えられ、消すと既定名に戻る |
| ペイン間で対話 | AI が動いているペインを右クリック →「ペイン間で対話...」。テーマ・往復数（1〜20）・相手のペイン名を入れて開始（`herdr-turns turn-dialog --to <名前> --rounds N --topic=…`）。メッセージはファイル経由で受け渡し、記録は `<作業フォルダ>/dialog-notes/<日時>/transcript.md`。先頭行に `[END]` を書くと早めに終了 |
| ペイン間対話の停止・進捗 | 対話中は両方のペインのサイドバーの状態が `対話中 2/3 ⇄ 相手名` になる（表示用メタデータ source `user:herdr-dialog`、token `herdr_dialog`）。どちらのペインでも右クリック「対話を停止」（対話中は「ペイン間で対話...」は出ない）。止めた後も相手の返信待ちで最大 `--timeout-min` 分（既定 20 分）動くことがある。対話中のペインではハブを開始できず、ハブ実行中の boss では対話を開始できない |
| チーム（最大 4 ペイン） | 右クリック「チームを開始...」（右クリックしたペインがリーダー）。目的・step 上限（1〜20、既定 10）・メンバー 1〜3（役割 impl/review/test/research か自由入力、読取/書込）を指定。実行中は「チームの状況...」で進捗表、終了後はリーダーのペインから「チームを再開...」（どちらもローカル接続のみ。`asking` なら返信欄あり）。止めるときは「チームを停止」。CLI: `herdr-turns turn-team start --leader <名前> --member <名前>=<role>[:read\|write] … --goal "…" --daemon` / `turn-team resume --run-dir <run> --extra-steps N` / `turn-team stop`。記録は `team-notes/<日時>/`（`tasks.json`・`status.md`・`team.log`）。詳細は [チームモード](#チームモードturn-team) |
| 協議（2〜4 人、進行役の中継なし） | 進行役のペインで `herdr-turns turn-forum start --member <ペイン>=<名前>[:posts=N] … --topic "…"`（既定 daemon）。止めるときは `herdr-turns turn-forum stop`。記録と結果は `forum-notes/<日時>/RESULT.md`。詳細は [協議モード](#協議モードturn-forum) |
| 1 ペインへ単発の問い | `herdr-turns turn-ask --pane <pane_id\|label> --out <絶対パス> --prompt-file <file>`（または `--prompt`）。回答はファイル。終了コード 0/1/2/3。詳細は [単発の問い](#単発の問いturn-ask) |
| ペイン名で別ペインを指定 | `herdr pane rename <ID> boss` のあと `herdr agent prompt boss "…" --wait`、`herdr agent read boss`、`herdr pane read boss` など（ID・エージェント名が優先。同じペイン名が複数あるとエラー。`w1:p2` や `p_…` の形の名前は ID 扱い） |

---

## 5. 注意事項

- ペイン同士が直接チャットする配線はない。ランナーが `agent read` / `agent prompt` で仲介する（prior handoff もランナー経由）。協議モードでも、参加者は投稿をファイルに書くだけで、配達はランナーがする。
- `/turn-init` は**分割済みタブでは動かない**（シングルペイン専用）。
- `/turn-run` 前に各ペインで AI を起動する。bind が pane ラベルと agent 名を揃える（手動 `herdr agent rename` も可）。
- リーダーの `NEXT` は report pool 内のみ。未知名は fail（default NEXT へ落とさない）。
- 並列で動く読み取り役は作業フォルダを共有している。編集しない指示は AI への指示であり強制ではないため、編集を伴う作業は必ず開発部（書き込み）の役割で割り当てる。
- ランナーは作業中・確認待ちのエージェントに Esc を送らない（作業の中断や確認ダイアログの拒否を防ぐ）。
- ランナーは作業中・確認待ちのエージェントにプロンプトも送らない。空く（idle / done）まで待ち、待ち時間の上限を超えたら送らずに失敗にする（別の作業の終わりを返信と取り違えることや、確認ダイアログへの誤入力を防ぐ）。
- 右クリックの「ターン開始...」は従来どおり `boss` という名前のペインにだけ出る。
- 前景でリーダー自身を待ち続けるとデッドロックしやすい。`/turn-run` と `--from-here` は daemon 前提。
- upstream への機能 Issue / 実装 PR は出さない（フォーク所有者運用。詳細は `FORK.md` / `AGENTS.md`）。
- **Codex のセッション復元（共有デーモン）の既知の制約**: Codex が共有の app-server デーモンでフックを動かすと、フックはペインの `HERDR_*` を持たない（または別ペインの古い値を持つ）ため、作業フォルダ・プロセスの起動時刻・作業中かどうかで会話とペインを照合し、確信が持てないときは報告しない。ただし、同じフォルダで、ペインの Codex の起動から 10 分以内に Herdr の外で始めた会話を、そのときペインが作業中なら取り違えうる。確実にするには Codex を `codex --no-daemon` で起動する（フックがペインの Codex の中で動き、そのペインにだけ報告する）。照合は Linux では `/proc`、macOS・BSD では `ps` を使う（macOS の実機では未検証）。

---

## 関連ファイル

| パス | 役割 |
| --- | --- |
| `scripts/herdr-turns` | PATH 用ランチャー |
| `scripts/herdr_agent_turns.py` | 実装本体 |
| `scripts/test_herdr_agent_turns.py` | 単体テスト |
| `scripts/herdr_turns_constraints.default.md` | 自己進化の既定制約 |
| `FORK.md` | フォーク運用の総合メモ |
