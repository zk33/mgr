# マルチエージェント運用ドキュメント

この文書は mgr の運用を人向けに説明する概要である。規範の正本は [skill の core](../skills/mgr/references/core/AGENTS.md) とし、詳細な判断・制約は該当 core を参照する。

## エージェント構成

役割は次の12種。責務・成果物は [personas.md](../skills/mgr/references/core/personas.md) と各役割ファイルを参照する。

| 役割 | 主な担当 |
| --- | --- |
| `manager` | ユーザー対応、進行管理、委譲、Git/GitHub 操作 |
| `spec-analyst` | 調査・仕様策定 |
| `developer-frontend` | フロントエンド実装 |
| `developer-backend` | バックエンド実装 |
| `developer-infra` | 実行基盤・設定・運用の実装 |
| `designer` | デザイン仕様・必要なモック等の制作 |
| `reviewer` | 実装レビュー |
| `qa` | 受け入れ・回帰検証 |
| `llm-expert` | プロンプト・AI ガイダンスの改善 |
| `researcher` | 文献・データの調査、仮説の検討、根拠と限界の整理 |
| `audio-expert` | 音声の生成・加工・分析と関連処理の実装 |
| `technical-writer` | 確定した内容に基づく解説・手順書・リファレンスの執筆と編集 |

ユーザーとの対話は manager が担う。他のペルソナは manager またはタスクの `chat.md` に記録された依頼の範囲で作業する。Git の状態変更と `status.txt` の更新は manager のみが行う。制約と報告契約は [rules.md](../skills/mgr/references/core/rules.md) に従う。

複数のリポジトリを横断して進めるときは、manager の上に統括役を置ける。統括役は各 manager に依頼を出すだけで、対象リポジトリのコード、Git、タスク記録は変更しない。使い方は[統括役](supervisor.md)を参照する。

## タスクと記録

タスクは `tasks/TASK-YYYYMMDD-連番-短い説明/` に置く。必須ファイルは次の4つで、manager が skill 同梱の [タスクテンプレート](../skills/mgr/references/templates/tasks/) を使って作成する。テンプレート本文はこの文書に複製しない。

| ファイル | 内容 |
| --- | --- |
| `spec.md` | 背景、目的、スコープ、要件、受け入れ条件、決定事項ログ等 |
| `chat.md` | 依頼・報告・判断・検証の正本 |
| `status.txt` | 現在のステータス |
| `run-origin.txt` | `normal` のみ |

`chat.md` の依頼には目的・依頼内容・期待成果物を記録し、回答は元エントリ ID を参照する。未回答問い合わせ一覧と記入形式はテンプレートを参照する。必要な設計資料や検証結果はタスク配下に追加する。

ステータスの許可値は [AGENTS.md](../skills/mgr/references/core/AGENTS.md) に定める8値である。

- `仕様策定中`
- `ユーザ判断待ち`
- `実装中`
- `レビュー中`
- `QA中`
- `PR中`
- `ユーザ完了確認待ち`
- `完了`

更新時の判断は [manager.md「タスクのステータス管理」](../skills/mgr/references/core/manager.md#タスクのステータス管理) に従う。

## 作業の流れ

[進め方](../skills/mgr/references/core/autonomy.md)はタスクごとに決める。manager は[起動時の判定](../skills/mgr/references/core/manager.md#環境の判定)で使う手順を選ぶ。

- 旧 herdr は [pane での委譲](../skills/mgr/references/core/herdr.md)と[同じ session での転生](../skills/mgr/references/core/manager-reincarnation.md)。
- hc は [タブでの委譲](../skills/mgr/references/core/hc.md)と[同じ space での転生](../skills/mgr/references/core/hc-reincarnation.md)。

担当への依頼が完了したとき、取りやめたとき、転生前には、manager が[担当の終了確認](../skills/mgr/references/core/manager.md#担当の終了確認)を行う。回収済みか結果が不要な担当を閉じ、判断できない端末は残して理由を知らせる。

自動復旧なし。manager は停止や報告欠落を検知したら画面を確認し、判別できた原因を報告する。

標準は仕様策定（必要に応じてデザイン）→実装→独立した reviewer のレビュー→独立した qa の検証→PR→マージである。手順の選択、合否と差し戻し、PR の記載事項は [workflows.md](../skills/mgr/references/core/workflows.md) を参照する。実装担当が自身のレビュー・QA を兼任しない。

介入で PR がある場合、manager はマージとローカル main 同期の後にユーザーへ完了確認を行う。ユーザーは main 上の成果を確認し、chat で `OK` または差し戻し（理由付き）を返す。`OK` の後に manager が対象タスクの Herdr cleanup を実施・検証して記録し、ステータスを `完了` にする。

Herdr 外で始めた場合の制約と、ユーザー了承後の単独作業については [README](../README.md#herdr-外から始めた場合) を参照する。

## skill とプロジェクト固有ルール

共通の規範は user-level `mgr` skill の `references/core/` を正本とする。対象プロジェクトに `mgr_prompts/project-overlays/` が存在する場合、参加者は作業前に README を含む配下の通常ファイルを読む。overlay に core の安全ルールを緩和・置換する内容を書いてはならない。

全プロジェクトに共通する環境固有の制約は `~/.config/mgr/local.md` に書ける。ここでも共通の安全規則は緩められない。

自動では文案の報告までとする。介入での overlay への追記・変更は、manager が内容をユーザーに提示して了承を得てから行う。詳細は [workflows.md の overlay 規定](../skills/mgr/references/core/workflows.md#overlay) を参照する。

ペルソナ別の LLM 設定の正本は [persona-llm-map.yaml](../skills/mgr/references/persona-llm-map.yaml) である。設定スキーマは同ファイル、起動時の扱いは各環境の委譲手順を参照する。

## 導入

[導入](../README.md#導入)を参照する。

## 介入用の合言葉

Git と GitHub の操作をまとめて承認し、マージも任せる場合は、起動時に次のように伝える。以後も介入を希望するタスクごとに「確認しながら進めて」と指定する。

```
Claude Code では `/mgr`、Codex では `$mgr` を実行し、マネージャーとして動いてください。
以降の依頼はマネージャー宛として扱ってください。
今回のタスクは確認しながら進めてください。
GitHub issue の閲覧/取得（gh issue list / gh issue view 等）、作業ブランチ作成、コミット、git push、PR作成、PRマージに必要な Git/GitHub 操作を承認します。
PRマージ後に `ユーザ完了確認待ち` になったタスクは、私が main ブランチ上の成果を確認し、manager の完了確認に chat で OK または差し戻し（理由付き）を返します。
通常起動で作成/進行するタスクは `run-origin.txt` を `normal` にしてください。
```

## Herdr の起動オプション

- **旧 herdr**　`mgr-herdr` は main worktree ではリポジトリ名、linked worktree では個別の session 名を使い、起動元の workspace を選ぶ。`mgr-herdr --print` で確認できる。共有 session は `--session NAME`、次いで空でない `MGR_HERDR_SESSION` を優先する。指定名はそのまま渡すので衝突、長さ、使用文字に注意する。旧 herdr の pane で `hc server start` を実行すると、その後の hc 端末を旧 herdr と誤判定するおそれがあるため、実行しない。
- **hc**　普通のタブで始めると、manager が `mgr-hc adopt` で今の端末を登録する。タブの名前と位置は保ち、担当と後継を同じ space に開く。表示先は `herdr.space`、worktree の識別子は `mgr.space`、普通のタブでの manager 名は `mgr.name` に記録する。`mgr-hc` は画面があれば対象の space と現在の manager タブを選ぶ。画面がなければ表示された `hc attach` で接続する。`mgr-hc --print` で実行予定を確認できる。端末番号は machine ごとに付くので、複数の machine が見える場合は名前も添える。

自動復旧はない。manager は停止や報告の欠落を検知すると画面を確認し、分かった原因を報告する。

## 通知の中継

画面にログインしている Mac で、hc に接続済みの別のマシン1台から通知を受け取れる。受信側では `launchctl managername` が `Aqua`、中継元ではそれ以外になる環境を使う。中継元では `XDG_STATE_HOME` を設定せず、通知の保存先を既定の `~/.local/state/mgr/outbox.jsonl` のままにする。直近100件が残る。

受信側の mgr の clone で `MGR_RELAY_MACHINE=remote-mac tools/mgr-notify-relay` を実行する。`remote-mac` は中継元の machine 名に置き換える。実行ごとに未表示の通知と manager の停止を確認し、タイトルに machine 名を付けて知らせる。変数が未設定または空なら理由を標準エラーに出し、通知せず終了コード 2 で終了する。

中継通知の「開く」は、受信側で `alerter` と `herdr-app` が使え、有効な端末アドレスがある場合に中継元のタブを開く。それ以外は表示のみで、エディタは開かない。受信側で `hc` と `herdr-app` が使えると、中継元の mgr 専用タブ（端末が1つでタブ ID が `mgr-` で始まり `.<端末名>` で終わるもの）の名前も端末名に書き換える。

## 通知の処理

Mac の画面にログインしたユーザーの環境では、通知を画面に表示する。`launchctl managername` が `Aqua` を返すかどうかで判定する。

Aqua 以外では、`mgr-notify` は状態ディレクトリの `mgr/outbox.jsonl` に最新100件を残す。Aqua のローカル通知の標準タイトルは `mgr: <リポジトリ名>/<main または worktree 名>`。起動元は次のように決める。

- `HERDR_PANE_ID` があれば、`HC_TERMINAL_ID` の有無にかかわらず旧 herdr だけを使う。`MGR_HERDR_LAUNCH_ROOT` が既存のディレクトリなら採用する。ただし `MGR_HERDR_LAUNCH_SESSION` と `HERDR_SESSION` が両方とも設定され、値が異なる場合は採用しない。
- `HERDR_PANE_ID` が空で `HC_TERMINAL_ID` が有効なら、`hc get`（最大2秒）で端末の `mgr.root` を取得し、既存のディレクトリの絶対パスなら採用する。
- 起動元が決まらなければ実行時ディレクトリを使う。

通知への応答を待つ時間は `MGR_NOTIFY_TIMEOUT`（既定600秒）で変更できる。

`alerter` がある場合、ローカル通知の「開く」は次のように動く。

- hc では、`HERDR_PANE_ID` が空で、`HC_TERMINAL_ID` 全体が `t[0-9a-z]+` に一致し、`PATH` に `herdr-app` があれば、Herdr を前面に出して通知元の manager のタブを選ぶ。`hc get` が失敗しても端末 ID を使う。タブの選択は約0.5秒おきに最大15秒間試し、開けなければそのまま終了する。操作先は常に普段の Herdr なので、隔離した core での確認には `MGR_NOTIFY_DRYRUN=1` か偽の `herdr-app` を使う。
- herdr 版や上の条件を満たさない場合は、対象リポジトリをエディタで開く。既定の Zed は既存のウィンドウを優先する。`MGR_EDITOR_COMMAND` で Zed 以外を指定すると対象パスだけを渡す。

中継通知は起動元を調べず、machine 名付きのタイトルを使う。「開く」は受信側で `alerter` と `herdr-app` が使え、`--terminal` が `[A-Za-z0-9._-]+/t[0-9a-z]+` に完全一致するときだけ対象タブを選ぶ。条件を満たさなければ表示のみで、エディタは開かない。

`alerter` の応答待ちは Aqua のユーザーの launchd に通知ごとに別のジョブとして登録する。`DARWIN_USER_TEMP_DIR` 内に専用ディレクトリを作り、検証済みのワーカーの写しを実行する（いずれも権限 0700）。終了時は写し、標準エラーのファイル（0600）、専用ディレクトリの順に削除し、残っていないことを確かめてからそのジョブだけを削除する。コピー、事前確認、登録に失敗した場合は警告を出して通知を見送る。旧ワーカーへの切替は行わず、表示専用の `osascript` を使うのは `alerter` がないときに限る。
