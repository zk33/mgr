# hc と委譲

後継を含む manager は自分の CLI の手順だけを併読する（[Claude](hc-claude.md)・[Codex](hc-codex.md)）。

既定の herdr-core を共有し、manager・後継・ペルソナは開始時の space に各1タブで並ぶ。manager を移すと以後の起動先も移る。委譲直前に必要な分だけ起動する。

## 開始時の登録

hc で `/mgr`・`$mgr` を受けた manager は起票・作業前に `mgr-hc adopt` を1回実行する。**転生の後継は実行せず[受領手順](hc-reincarnation.md)へ。** ペルソナも実行しない。成功時は返された `name` と `ref` を使う。

失敗したら作業を始めず、`cause` に応じて案内する。原因不明なら結果をそのまま報告する。

| cause | 案内 |
| --- | --- |
| `not_hc` | 環境判定を確認する。旧 herdr なら [旧手順](herdr.md) に従う。 |
| `not_git` | Git リポジトリに移り、CLI を起動し直す。 |
| `not_plain` | 担当や子の端末は使えない。新しい普通のタブで始める。 |
| `outside` | タブ内での実行を確認できない。タブから直接 CLI を起動し直す。 |
| `other_repository` | この端末は返された `root` 用。別のタブで始める。 |
| `offered` | `mgr-hc handoff status` で自分が旧（`old_ref`）と確認できたら、[転生の手順4](hc-reincarnation.md) に従う。申し出中は「決着していないとき」に進み、`cancelled` または `rejected` で自分が主体なら、作業再開前に `adopt` をやり直す。それ以外の端末（`not_manager` を含む）では受領か取り消しを待つ。 |
| `exists` | 稼働中の `name` と `ref` を伝える。作業先で `mgr-hc` を実行すると開ける。 |

## 操作の制約

環境固有の書込み制限は、ファイルの権限上は書き込める場合も守り、委譲先にも伝える。

端末操作は `mgr-hc` のみ。space は隔離境界ではない。対象は自分が当該タスクで起動した端末、受領一覧の端末、今回の転生元に限る。必ず記録した ref（`<address>@<created_ms>`）を渡し、再利用される名前や番号から推測しない。

本人確認はツールが行う。本人確認の拒否（`cause: identity`）や `not_manager` なら操作を止めてユーザーへ報告する。`not_manager` の `hint` はユーザーへの案内に使い、自分の判断で `adopt` を再実行しない。引き継ぎの申し出中（`offered`）は旧 manager の `spawn`、`send`、`close` が拒否される。転生の決着と失敗時の処理は [hc-reincarnation.md](hc-reincarnation.md) に従う。

hc 内での稼働時間は `hc get "$HC_TERMINAL_ID" --json` の `foreground.pid` を使い、`ps -o lstart= -p <pid>` の起動時刻と現在時刻の差から求める。端末作成時刻 `created_ms` は使わない。

manager 用ラベルがない場合は、普通のタブでの登録手順か、`mgr-hc` で開いたタブからの開始を案内する。

## 名前と起動記録

mgr が起動した端末の名前は hc、タブ表示、manager の発言、通知、`chat.md`、`[mgr-push]` で統一する。

形式: `<役割の略称><番号>-<作業名>`（例 `spec1-herdr-core`）

| 役割 | 略称 | 役割 | 略称 |
| --- | --- | --- | --- |
| `spec-analyst` | `spec` | `qa` | `qa` |
| `developer-frontend` | `fe` | `llm-expert` | `llm` |
| `developer-backend` | `be` | `researcher` | `rs` |
| `developer-infra` | `inf` | `audio-expert` | `au` |
| `designer` | `ds` | `manager` | `mgr`（番号なし） |
| `reviewer` | `rv` | `technical-writer` | `doc` |

- **番号**: `mgr-hc spawn` が全役割・タスク・プロジェクト共通で1〜99を循環採番する。稼働中の番号は飛ばし、起動失敗は欠番。番号ファイル紛失時を除き、閉じた番号も一巡まで使わない。
- **作業名**: タスクフォルダ名の説明からユーザーに作業が伝わる語を選ぶ。頭文字だけの略語・乱数・TASK 番号は禁止。同一タスクで統一し、並行タスクと区別する。25文字超なら manager が語単位で25文字以内に縮める。
- **文字**: 小文字英数とハイフン、全体で32文字以内。
- **manager**: `mgr-<リポジトリ名>`、linked worktree では `mgr-<worktree名>`。英大文字を小文字にし、残る使えない文字は `-` に置き換える。別のリポジトリと重なる場合は space id の digest 先頭4文字を後ろに付け、後継もそれを保つ。後継は末尾に `-g2`、`-g3` と世代を付ける。長い場合は、digest と世代を残して前の部分を切り詰める。
- **mgr-hc が作った space**: `<リポジトリ名>/<main|worktree名>`。`mgr-notify` のタイトルから `mgr: ` を除いた表記と同じにする。

- 起動の記録: `起動: <名前>（<役割>、<CLI> / <モデル> / <effort>、<ref>）` を `chat.md` に1行残す。文章では名前、コマンドでは ref を使う。
- ユーザーの番号だけの指示は稼働中の該当ペルソナを指す。該当がなく手元のタスク記録でも特定できなければ聞き直す。manager は名前全体を書く。

## 対応依頼と通知

- 統括役の依頼なら、確認画面を含め[登録してから](manager.md#登録してから尋ねる)タブを案内する。
- 対応依頼の冒頭に space、タブ、状況、頼む操作を書き、名前に日本語で役割を添える。
  引き継ぎ後の旧 manager は `sync` 不可。[転生時の案内](hc-reincarnation.md) だけを行う。作業主体は案内直前に `mgr-hc sync` を実行し、`tab_named` が true なら結果の `space` と `tab` で案内し、false なら先にアプリを開くよう頼む。null なら実際の machine 名、名前、address と開き方を伝える。この Mac なら Herdr か `hc attach t7`、別の machine なら Herdr の該当 machine のタブか `hc attach <machine>/t7` を案内する（`<machine>` は実際の machine 名、t7 は対象の address に置換）。直接の仕事でこの会話で足りれば「ここで答えてください」と書く。複数なら各件を名前で始める。
- 通知文: `<名前>: <してほしいこと>`。例: `mgr-notify --type confirmation --message "rv3-herdr-core: 更新画面の選択が必要"`。特定のペルソナに関わらない通知は作業名で始める。

## モデル起動

設定の `concreteModel`・`effort` は指定値だけを agent argv に渡し、未指定なら各引数を省く。

| キー | claude-code | codex | agy |
| --- | --- | --- | --- |
| `concreteModel` | `--model <値>` | `-m <値>` | `--model <値>` |
| `effort` | `--effort <値>` | `-c 'model_reasoning_effort="<値>"'` | `--effort <値>` |

`agy` は起動前に `agy models` で `<concreteModel>-<effort>` の有無を確認し、起動後に画面冒頭のモデル名と effort を照合する。`idle` でもモデル名が出なければ数秒待って `mgr-hc read <ref>` で読み直す。一覧にない、表示が違う、または確認できない場合は送信せずユーザーに知らせる。信頼画面で止まれば[担当タブを案内](#対応依頼と通知)し本人にそこで判断してもらう。代理応答や `--settings` による信頼の指定はしない。

Codex のペルソナと後継 manager では、更新の選択画面で起動が止まるのを防ぐため、起動ごとに `-c check_for_update_on_startup=false` を付ける。永続設定は変えない。0.180.0 の[設定定義](https://github.com/openai/codex/blob/rust-v0.180.0/codex-rs/core/config.schema.json)と[更新判定](https://github.com/openai/codex/blob/rust-v0.180.0/codex-rs/tui/src/updates.rs#L150-L158)に基づく。実 CLI での抑止は未検証。時間切れなら選択を代行せずユーザーへ報告する。

Codex の `-c` は非推奨。effort は引用符付きの TOML 文字列で渡す。廃止時は代替をユーザーに確認する。

```sh
mgr-hc spawn ROLE WORK --cwd DIR -- agy --model gemini-4-carbon --effort medium
mgr-hc spawn ROLE WORK --cwd DIR -- claude --model MODEL --effort EFFORT
mgr-hc spawn ROLE WORK --cwd DIR -- codex --no-daemon -c check_for_update_on_startup=false -m MODEL -c 'model_reasoning_effort="EFFORT"'
```

ROLE は略称表の正式な役割名（例 `researcher`）、WORK は作業名、DIR は担当の作業ディレクトリ。ラッパーを挟まない。起動前に[設定](../persona-llm-map.yaml)を読み、[manager.md](manager.md) に従い、役割より instance の指定を優先して選ぶ。選定理由と結果を記録し、返った `argv` を照合する。失敗・不一致なら送信も再起動もせず、判明した原因をユーザーに伝える。更新・信頼確認などの選択を代行しない。

## 背景の待機

[受付](manager.md#統括役からの依頼)・送信後・転生の待機はバックグラウンドで実行する。

ターンをまたいでも待機を重ねない。`already_waiting` は正常。回収前に中断して担当の待機がなくなったら、`chat.md` の ref と `turn_before` で未回収の待機だけを張り直す。受付再開前に記録を照合する。

## 送信と回収

依頼と成果物の保存先を `chat.md` に記録し、長文はファイルで回収する。相手に起動結果の名前を instance 名として伝える。

1. `mgr-hc wait <ref>` で停止（`idle` / `done`）を待つ。`working` の相手には送らない。貼付けから Enter までの間に承認画面が開くと、Enter が承認になるため（herdr-core #564）。
2. `idle` でも `mgr-hc read <ref>` で選択画面・案内・書きかけの文がないことを確認する。CLI の自動提案は無視してよい。判別できなければ送らずユーザーへ報告する。
3. `mgr-hc send <ref> --file <依頼ファイル>` または `mgr-hc send <ref> "<本文>"` を1回実行し、ref、結果と `turn_before` を `chat.md` の依頼に添える。
   - `started`: `mgr-hc wait <ref> --after <turn_before>` を、1体につき1つ、[背景の待機](#背景の待機)に従って走らせる。
   - `rejected`、`not_manager`: 送らずに停止し、ユーザーへ報告する。
   - rc=2 は送信前の引数エラー。`--file` の読取可否、UTF-8、空の本文などを直して手順1へ戻る。
   - `not_sent` は未送信。`cause: offered` なら [転生](hc-reincarnation.md) の決着まで送らない。`cause: check_failed` または `cause: starting`（起動中で hc が未入力を明示）は手順1から1回だけやり直し、続けばユーザーへ報告する。作業中なら手順1へ戻る。それ以外は送らずユーザーに報告する。
   - `unknown`（送信実行後に開始を確認できない）は `delivery-unknown` とする。再送、キー入力、待機、close、置換、再起動をせず、画面の内容を添えてユーザーへ報告する。

待機の `--timeout` は秒単位（既定は無制限）。送信後の待機が戻ったら `mgr-hc read <ref>` で確認し、`stopped` なら今回の依頼 ID の `[mgr-push]` と成果物を照合する。それ以外や報告欠落は未完了とし、判明した原因を報告する。`lost` は作業消失。`blocked` は代理応答・キー入力・close・再起動禁止（[確認画面への答え](#確認画面への答え)の `apply` のみ例外）。

エージェントの送信文は相手側で `<hc from="…">…</hc>` に包まれ、slash command は動かない。`/mgr` などは起動時の引数で渡す。

## 終了と入替え

[担当の終了確認](manager.md#担当の終了確認)はタスク切替時と作業完了から60分後の入替えでも行う。送信後の `wait --after` が `stopped` / `error` なら `cleanup_hint` が確認を促す。manager の端末は[転生の手順](hc-reincarnation.md)でのみ扱う。

`mgr-hc read <ref>` で作業が停止し、返事や許可を待っていないことを確認する。`idle` / `done` は `mgr-hc close <ref>`、`error` の担当は `mgr-hc close <ref> --discard-error "<記録した不要理由>"` を使う。ツールは停止中の対象について端末の終了と、画面がある場合は pane の消失を確認してから端末記録を削除する。対象、結果、確認項目を `chat.md` に残し、`closed` だけを成功とする。

- `rejected` の場合は `cause` を見る。`user_tab` なら閉じずにユーザーに任せる。`status` なら停止を待ち、条件を再確認してやり直す。`offered` なら [転生](hc-reincarnation.md) の決着まで閉じない。`identity`、`pane_count`、`check_failed` は操作を止めてユーザーに報告する。
- `unverified` は再実行や強制終了をせずユーザーに報告する。

## 統括役との受付と回答

[対象の manager](manager.md#統括役からの依頼) 本人だけが自分の root で使う。本人確認できなければ止まる。以下の略記には `mgr-hc directive` を付ける。`list` の `directives` と `show <ID>` で状態を復元する。

- `wait` は [背景の待機](#背景の待機) に従い1つ。`wait --answers` は新しい依頼を受けず、`ready` にせずに回答・訂正・PR の結果・質問に関する通知を待つ。戻ったら `event` と `id`、必要なら `question_id` を見て、`directive`（受領）、`answer`、`correction`、`pr`、`closed`、`recheck` は `show <ID>` で照合して処理する。`unattended` は[登録後の通知](manager.md#登録してから尋ねる)に従う。`stop` による `stopped` では受領処理をしない。
- `event: unasked`（通常の受付で既定5分後、同じ停止につき1回、`id` は依頼 ID、`question_id` は `null`）や統括役の定型確認（`mgr-hc directive list` の促し）は回答でも承認でもない。`list` と `show <ID>` で進行中の全依頼を確認し、本人の答えや操作待ちなら[未登録の分を登録する](manager.md#登録してから尋ねる)。他は作業続行か、CI 等の待ちを確認して受付を張り直す。
- `stop` が `stop_timeout`（終了コード3）なら受付は未停止として扱い、直接の作業も転生も始めない。通信中の `wait` は通信後に抜ける。バックグラウンドの `wait` の終了を確かめてから `stop` を再実行し、`stopped` を確認する。
- `update <ID> --state accepted --task <タスク名>` か、受領を断るなら `declined --note <理由>`。以後は失敗時に `failed --note <理由> --decisions <JSON>`、完了時に `done --note <結果1行と証拠の場所> --decisions <JSON>`。対応する issue があれば accepted・pr・done・failed の更新に `--issue <URL>` を付ける。
- `done`・`failed` への更新や `pr` → `accepted` で `cause: answers_waiting` なら、`question_ids` の各回答を[照合・記録して受け取る](#回答の受け取り)。実行前に前提が変われば[回答後の取り下げ](#質問の見直し)もできる。保留中は解除を待ち、未受領分を解消後に再更新。閉じた PR や差し替え前の版への承認は使わない。
- `cause: corrections_waiting` なら `correction_ids` を[受け取って](#訂正の受け取り)からやり直す。

### 質問の登録と回答のコマンド

[登録してから尋ねる](manager.md#登録してから尋ねる)手順で使う。

- `received` なら[起票と記録](manager.md#統括役からの依頼)を済ませ、`update <ID> --state accepted --task <タスク名>` の後に登録する。受けるかどうかが問題なら尋ねずに `update <ID> --state declined --note <理由>`。
- 直接の仕事は `direct --task <タスク名> --file <経緯>` の `id` に登録する。マージ確認は `--task '<タスク名> PR<番号>'` の別記録に置く。作業が残らない記録は、ほかが回答・PR 待ちでも `done` にする。後の質問は同名で作り直す。
- `accepted`・`question` で `ask` を使う。未回答が残れば `question`、回答・取り下げ・自動終了で全件解消すれば `accepted`。
- `pr` のマージ確認は登録済み。依頼の別の質問は `update <ID> --state accepted --task <タスク名>` で戻してから登録する。
- 本人のマージ待ちは `update <ID> --state pr --title <題名> --pr <URL> --sha <head SHA> --decisions <JSON>` で登録。選択肢は自動（`github_only` は作業）。`ask --scene merge_approval` と旧 `question` の同場面への回答は `use_pr` で拒否。旧質問は `withdraw` し、検査済みの版を上記で登録。本番 deploy は `--note` に明記。`github_only: true` は依頼されても回答登録・マージ禁止。本人に GitHub でのマージを案内。合格後 manager がマージするなら pr にしない。
- pr・done・failed は `--decisions` 必須。B の判断を JSON 配列（各件に `what`、`why`、`impact`、`revert`）かそのファイルのパスで渡す。判断がなければ `--decisions '[]'`。`missing` は補い再実行する。
- マージ確認以外は[場面の表](autonomy.md#自動での判断)に従い `ask <ID> --scene <キー> --title <題名> [--option <文言> ...] --file <本文>`。操作承認は1件に絞り版や SHA まで指定する（`must_stop` は `--target` 必須）。
- `cli_prompt` は確認端末ごとに1件、`--terminal <ref>` 必須。画面の文と選択肢は自動。本文に操作、対象（画面にないスクリプトの中身等も）、理由、許可の影響と復元可否、断った場合の進め方を書く。認証情報が映れば `--no-screen` を付け、値は書かない。
- `--title` は40字以内。`--option` は判断で2〜4個、作業・`cli_prompt` では省略。各1行、番号・記号なし。
- その件だけで分かるよう場面、現状、各案の影響、推奨案と理由、全手順を書く。
- 作業・`cli_prompt`・`github_only` の `pr` は `--account <サービスか機器と確認済みのアカウント名>` 必須。
- 作業は時刻・期限なし。待機の要否を手順で確かめられるようにし、遅れの影響は事実だけを書く。
- 内部 ID は伏せ、`number` と第2版から版も示す。マージ確認以外の未回答は全項目付きの `ask --replace <質問ID>` で修正（同番号）。判断期限は `--due <時差付きの ISO 8601 日時>`。[作業に応じた受付](manager.md#統括役からの依頼)で待つ。
- 第N版の操作は `--rev N`（既定1、回答は見せた版）。`question_changed` は再確認し回答は聞き直す。
- `2a` は番号2の a（行順・内部 ID 末尾は不可）。`14 a、12 b`（空白区切り・全角・大文字も可、先頭の Q は無視）。番号なし・言葉だけでも対象と選択が一意なら受け、曖昧なら聞き直す。「全部OK」は不可。`quote_mismatch` は原文を変えず聞き直す。
- `cli_prompt`・`github_only` を除き、このタブの回答は1件ずつ `answer <番号> --file <JSON>` で記録・受領し、先着は上書き禁止。各 `quote` は同じ返答原文の全文。`choice` は記号、`text` は補足。該当なし（`choice` は `other`）と選択肢なし（`choice` 省略）は `text` 必須。

### 回答の受け取り

受付の `answer` だけでは未受領。中断後や `answers_waiting` 時（引数なしの `mgr-hc` も）は `list` で質問 ID と依頼を照合。

1. `show <依頼ID>` の `verified: true` を確認し、回答者、入口（`answer.via`。`web` は画面からの本人の回答）、質問、対象、版を照合する。質問に `closed` があれば実行しない。`pr_notice: unverified_close` なら[保留中の回答](#質問の見直し)として通知を待つ。
2. 該当タスクの `chat.md` に回答者、回答の原文、対象、次の扱い（実行待ち、再確認など）を残す。
3. 未受領（`received_at: null` または旧記録で未配送）なら現 manager が `receive <質問ID> --rev N`（N は照合済みの `rev`、既定1）。`received_at` と `received_by` を確認。再実行でも重複せず状態不変。

受領と実行は分ける。マージを許すのは該当するマージ確認の a だけ（選択肢のない旧確認は原文で判断）。マージ確認の b・c・`other` と作業の返答は何も許可しない。範囲外、曖昧、対象変更なら進めず聞き直す。`list` で依頼に `carry_over: true` があれば、前任が対象付きの回答（承認とは限らない）を受け取った後に manager の `update` が成功していない。別の質問の登録・回答・取り下げ・自動終了では実行待ちは終わらない。旧記録で `received_at` がなく `delivered: true` なら受け取り不明。どちらも履歴・タスク記録・実際の PR 等と照合し、未実行と確かめた操作だけを続ける。マージ直前は PR の URL・head SHA・状態も照合。実行直前に再び `show` で質問の `closed` と未受領の訂正がないことを確認する（統合時はマージ確認の依頼を最後に）。

### 確認画面への答え

`cli_prompt` は統括役経由の本人の[回答を受け取り](#回答の受け取り)、`receive` 後に `mgr-hc directive apply <質問ID>` を1回実行する。`other` が断り・方法変更以外なら実行せず聞き直す。手動のキー入力、統括役・manager 判断での許可は禁止。

- 許可は登録画面の1回限り。担当の待機を続け、次の画面は新規登録する。
- 断り・方法変更なら Esc で並行呼び出しを含むターン全体が止まる。停止後、本人の原文を添えて `mgr-hc send` で代案を頼む。代案がなければ C で尋ねる。
- `screen_changed` は回答を使わず画面を読む。確認が残れば `withdraw <質問ID> --answered --reason <理由>` 後に新規登録し、終わっていれば作業に戻る。
- `local_only` は担当タブを案内する。省略分を見て許可する場合も本人が端末で操作する。
- `used` は何もしない。`unknown`・途中停止は再実行せず画面を添えて本人に知らせる（`fault`）。後継も受領済みで `applied` のない質問に限る。

### 訂正の受け取り

`correction` が届くか `answers_waiting` に訂正 ID（末尾が `-C1` など）があれば次の区切り（担当の待機から戻ったとき、次の委譲・commit・push・質問登録・PR・マージの前）で扱う。

1. `show <依頼ID>` の `verified: true` を確認し、`corrections` の原文、`text`、`question_id` を読む。
2. `chat.md` に原文、影響する作業、次の扱いを残し、`receive <訂正ID>` で受け取る。
3. 影響を受ける作業だけを止めて直し、ほかは続ける。作業中の担当には送らず、停止後に直しを頼む。
4. 訂正は依頼本文と統括役の前の回答より優先し、同じ点は新しい訂正を採る。答えが明らかなら聞き直さず、不要になった質問は取り下げる。分からない点だけを登録する。
5. [承認には使わない](autonomy.md#自動での判断)。統合時の旧マージ承認は回答時刻を問わず失効する。それ以外は固定の質問を残す。本人の回答の `at` が訂正の `at` より後なら、統合確認を除き新しい回答と扱う。未実行の承認に影響するなら実行せず、未終了なら `withdraw <質問ID> --answered --reason <理由>` で取り下げる。実行後は結果との差を知らせる。

### 質問の見直し

- 自分の依頼で未回答の質問が不要になったら `withdraw <質問ID> --reason <理由>` で取り下げる。依頼が `pr` なら `pr` のまま。回答と取り下げが競合したら先に成立した方を確認する。閉じた質問への回答は `closed` で拒否される。閉じた理由を `chat.md` に残す。
- 回答後も、実行前に前提が変わったら操作を止め、`withdraw <質問ID> --answered --reason <理由>` で原文を残して取り下げる。PR のマージ後も、依頼を `accepted` に戻した後の別の承認は取り下げられる。受け取り後に manager の `update` が成功した場合など、`transition` で拒否されたら履歴と実行結果を確認する。取り下げの理由と成否を `chat.md` に残し、成否によらず古い承認では実行しない。このタブの本人の指示が回答と食い違えば本人を優先し、実行前なら同様に取り下げ、まだ答えが要るなら[登録してから尋ねる](manager.md#登録してから尋ねる)。実行後なら結果と指示との違いを知らせる。
- `pr`・`done`・`failed` への更新が `question_open` で拒否されたら、`questions` を見て必要なら回答を待ち（直接の `pr` は別記録へ）、不要なら取り下げて更新し直す。
- `recheck` の `reason: answer_held` は、PR の close の再照会に連続で失敗し、`question_id` の回答を保留中という知らせ。保留が続けば転生後の後継にも1回届く。`receive` が `answer_held` で拒否された場合も同様に扱う。`keep` は使わず、`answers_waiting` にあっても保留中は受け取りも実行もせず、受付を維持して下記の PR の通知を待つ。統括役から再開を促されたら、止まっている受付を[今の作業に応じて再開する](manager.md#統括役からの依頼)。
- それ以外で `question_id` のある `recheck` は、受付結果（`--answers` を含む）で受信してから `reasons` をすべて確認する。受信前の `keep` は `not_delivered` で拒否される。質問がまだ必要なら `keep <質問ID>`、不要なら `withdraw`。時間の経過や状態不明だけで閉じない。回答済み・終了済みの質問は通知が止まり、`keep` できない。
  - 3つの理由は独立し、前の通知に未対応でも新しい理由を知らせる。受信までに重なった理由は1件の通知の `reasons` にまとめ、`reason` には `due`、`age`、`unknown` の順で最初に該当するものを返す。
  - `due` は同じ期限につき1回。別の理由で `keep` しても未通知の期限は残る。`age` は登録または直近の `keep` から24時間で1回（`keep` ごとに起算し直す）。
  - `unknown` は判定不能が続く間に1回。未照会は復旧に数えない。`keep` の有無や時期にかかわらず、復旧を確認した後に再発すれば再び知らせる。
- `cli_prompt` は全端末で確認画面が終わると自動で閉じる。`closed`（`reason: cli_prompt`）を受けたら、許可を推測せず、各端末の状態と画面を確かめてから進む。
  - ツールは端末の終了（明示的な `not_found` を含む）か登録時からの `turn` の増加で、その端末の画面が終わったと判定する。登録時の状態なし・`blocked`・`error` から `idle`・`working`・`done` のいずれかに変わり、同じ状態が2回続いた場合も同じ。ref のない旧記録は自動で閉じない。
  - 同じ端末で読み取りに2回続けて失敗すると `unknown` を知らせる。未照会は失敗回数に含めず、読み取り成功で回数をリセットする。初回の失敗でも画面終了の判定に使う同一状態の連続は途切れる。ref の不一致は初回から判定不能とする。
- PR の照会でマージ・未マージの close・head SHA の変更が分かると、未回答のマージ確認は閉じる。PR の照会失敗は連続2回で `unknown` を知らせる。このタブの回答は照会失敗時に `pr_unknown` で拒否される。統括役経由か画面からの本人のマージ確認への回答は、照会に失敗しても `answer.pr_error` 付きで届く。マージ直前に同じ URL、OPEN、同じ head SHA を確認できるまでマージしない。
  - `pr`（`pr_state: merged` または `closed`）は[報告と終了](autonomy.md#報告と終了)に従う。依頼の別の質問を置く前に `update <ID> --state accepted --task <タスク名>` に戻す。
  - 未マージの close を再照会で確認できない間は、その通知と同じ依頼の未受領の回答を保留する。close が確定した場合も再開した場合も、その通知が回答より先に届く。後から届く `answer` や `show <ID>` の質問に `pr_closed_at` があれば、未マージで閉じる前の回答として扱う。close 時刻不明の旧記録では `pr_closed_time_unknown: true` が同じ意味を持つ。
  - 未マージで閉じても依頼が `pr` の間は監視が続く。再び開くたびに `recheck`（`reason: reopened`、`question_id: null`）が1回届く。`keep` は使わず、`show <ID>` と GitHub を照合する。同じ SHA でも旧質問には答えず、旧承認も使わない。マージ確認が必要なら `accepted` に戻し、現 head の検査後に `pr` に登録し直す。
  - 統合分の訂正・質問追加・取り下げ・構成変更（`group_changed`）や SHA 変更（`sha_changed`）で旧承認は無効。`accepted` に戻し、全件の訂正と質疑を解決し（`group_not_ready`）、現 SHA を検査後、同じ SHA でも `pr` に再登録して聞き直す。
