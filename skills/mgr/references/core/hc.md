# hc と委譲

既定の herdr-core を共有する。manager、後継、ペルソナは各1タブで、始めた space に並ぶ。manager を移すと、以後の起動先も移る。委譲直前に必要な分だけ起動する。

## 開始時の登録

hc で `/mgr` または `$mgr` を受けた manager は、起票や作業の前に `mgr-hc adopt` を1回実行する。**転生の後継は実行せず、[受領の手順](hc-reincarnation.md) に従う。** ペルソナも実行しない。成功したら返された `name` と `ref` を使う。普通のタブの表示名は変わらない。

失敗したら作業を始めず、`cause` に応じて案内する。原因不明なら結果をそのまま報告する。

| cause | 案内 |
| --- | --- |
| `not_hc` | 環境判定を確認する。旧 herdr なら [旧手順](herdr.md) に従う。 |
| `not_git` | Git リポジトリに移り、CLI を起動し直す。 |
| `not_plain` | 担当や子の端末は使えない。新しい普通のタブで始める。 |
| `outside` | タブ内での実行を確認できない。タブから直接 CLI を起動し直す。Codex は `codex --no-daemon` を使う。 |
| `other_repository` | この端末は返された `root` 用。別のタブで始める。 |
| `offered` | `mgr-hc handoff status` で自分が旧（`old_ref`）と確認できたら、[転生の手順4](hc-reincarnation.md) に従う。申し出中は「決着していないとき」に進み、`cancelled` または `rejected` で自分が主体なら、作業再開前に `adopt` をやり直す。それ以外の端末（`not_manager` を含む）では受領か取り消しを待つ。 |
| `exists` | 稼働中の `name` と `ref` を伝える。作業先で `mgr-hc` を実行すると開ける。 |

## 操作の制約

環境固有の書込み制限は、ファイルの権限上は書き込める場合も守り、委譲先にも伝える。

端末の操作には `mgr-hc` だけを使う。space は隔離境界ではない。対象は自分が当該タスクで起動した端末、受領した一覧の端末、今回の転生元に限る。必ず記録した ref（`<address>@<created_ms>`）を渡す。名前は再利用される。名前や番号から ref を推測しない。

本人確認はツールが行う。本人確認の拒否（`cause: identity`）や `not_manager` なら操作を止めてユーザーへ報告する。`not_manager` の `hint` はユーザーへの案内に使い、自分の判断で `adopt` を再実行しない。引き継ぎの申し出中（`offered`）は旧 manager の `spawn`、`send`、`close` が拒否される。転生の決着と失敗時の処理は [hc-reincarnation.md](hc-reincarnation.md) に従う。

hc 内での稼働時間は `hc get "$HC_TERMINAL_ID" --json` の `foreground.pid` を使い、`ps -o lstart= -p <pid>` の起動時刻と現在時刻の差から求める。端末作成時刻 `created_ms` は使わない。

manager 用ラベルがない場合は、普通のタブでの登録手順か、`mgr-hc` で開いたタブからの開始を案内する。

## 名前と起動記録

mgr が起動した端末では、1つの名前を、hc の端末名、タブの表示名、manager の発言、通知文、`chat.md`、`[mgr-push]` のすべてで使う。

形式: `<役割の略称><番号>-<作業名>`（例: `spec1-herdr-core` → `fe2-herdr-core` → `rv3-herdr-core`）

| 役割 | 略称 | 役割 | 略称 |
| --- | --- | --- | --- |
| `spec-analyst` | `spec` | `qa` | `qa` |
| `developer-frontend` | `fe` | `llm-expert` | `llm` |
| `developer-backend` | `be` | `researcher` | `rs` |
| `developer-infra` | `inf` | `audio-expert` | `au` |
| `designer` | `ds` | `manager` | `mgr`（番号なし） |
| `reviewer` | `rv` | `technical-writer` | `doc` |

- **番号**: 役割、タスク、プロジェクトをまたぐ1本の通し番号。1から99まで進み、99の次は1に戻る。稼働中のペルソナの番号は飛ばすので、番号だけで1体に決まる。タスクが変わっても1に戻さない。`mgr-hc spawn` が決め、起動に失敗した番号は欠番にする。閉じた番号は一巡するまで使わない。ただし番号ファイルを失った場合は、この限りでない。
- **作業名**: ユーザーが見て何の作業か分かる語を、タスクフォルダ名の説明部分から選ぶ。頭文字だけの略語、乱数、TASK 番号は使わない。同じタスクでは全員同じにし、同時に進む別タスクと重ねない。25文字以内。超える場合は manager が語の単位で短くする。
- **文字**: 小文字英数とハイフン、全体で32文字以内。
- **manager**: `mgr-<リポジトリ名>`、linked worktree では `mgr-<worktree名>`。英大文字を小文字にし、残る使えない文字は `-` に置き換える。別のリポジトリと重なる場合は space id の digest 先頭4文字を後ろに付け、後継もそれを保つ。後継は末尾に `-g2`、`-g3` と世代を付ける。長い場合は、digest と世代を残して前の部分を切り詰める。
- **mgr-hc が作った space**: `<リポジトリ名>/<main|worktree名>`。`mgr-notify` のタイトルから `mgr: ` を除いた表記と同じにする。別の machine での表示名は最初の端末のフォルダ名になる。

- 起動の記録: `起動: <名前>（<役割>、<CLI> / <モデル> / <effort>、<ref>）` を `chat.md` に1行残す。文章では名前、コマンドでは ref を使う。
- 番号だけの指示: ユーザーが「3番」と言えば、その番号の稼働中のペルソナと解釈する。該当が無く、手元のタスク記録でも特定できなければ、ユーザーに確認する。manager からは番号だけでなく名前全体を書く。

## 対応依頼と通知

- 対応依頼: 冒頭に、どの space のどのタブか、何が起きているか、何をしてほしいかを書き、名前に役割の日本語を添える。
  例: 「`mgr/main` の `rv3-herdr-core` タブ（レビュー担当、Codex）が、更新の選択画面で止まっています。タブを開いて選んでください。」
  引き継ぎ後の旧 manager は `sync` を使えないため、[転生時の案内](hc-reincarnation.md) だけを行う。作業主体はタブを案内する直前に `mgr-hc sync` を実行し、`tab_named` が true なら結果の `space` と `tab` で案内し、false なら先にアプリを開くよう頼む。null なら実際の machine 名、名前、address と開き方を伝える。この Mac の端末なら Herdr を開くか `hc attach t7`、別の machine なら Herdr の該当 machine のタブか `hc attach <machine>/t7` を案内する（`<machine>` は実際の machine 名、t7 は対象の address に置換）。この会話で答えれば足りる場合は「ここで答えてください」と書く。複数あれば1件ずつ名前から始める。
- 通知文: `<名前>: <してほしいこと>`。例: `mgr-notify --type confirmation --message "rv3-herdr-core: 更新画面の選択が必要"`。特定のペルソナに関わらない通知は作業名で始める。

## モデル起動

`concreteModel` と `effort` は設定から解決し、指定された値だけを agent argv に渡す。CLI の対応は次のとおりである。

| キー            | claude-code     | codex                                | agy             |
| --------------- | --------------- | ------------------------------------ | --------------- |
| `concreteModel` | `--model <値>`  | `-m <値>`                            | `--model <値>`  |
| `effort`        | `--effort <値>` | `-c 'model_reasoning_effort="<値>"'` | `--effort <値>` |

`agy` は起動前に `agy models` の一覧に `<concreteModel>-<effort>` があることを確認し、起動後は画面冒頭のモデル名と effort を照合する。`idle` でもモデル名がまだ出ていなければ、数秒待って `mgr-hc read <ref>` で読み直す。一覧にない、表示が違う、または確認できない場合は送信せずユーザーに知らせる。信頼画面で止まったら、その担当のタブをユーザーに案内し、そこで判断してもらう。代理応答や `--settings` による信頼の指定はしない。

Codex のペルソナと後継 manager では、更新の選択画面で起動が止まるのを防ぐため、起動ごとに `-c check_for_update_on_startup=false` を付ける。永続設定は変えない。0.180.0 の[設定定義](https://github.com/openai/codex/blob/rust-v0.180.0/codex-rs/core/config.schema.json)と[更新判定](https://github.com/openai/codex/blob/rust-v0.180.0/codex-rs/tui/src/updates.rs#L150-L158)に基づく。公式の無効化推奨は更新を集中管理する場合に限られ、実 CLI での抑止は未検証。時間切れなら選択を代行せずユーザーへ報告する。

Codex の `-c` は非推奨。effort は引用符付きの TOML 文字列で渡す。廃止時は代替をユーザーに確認する。

```sh
mgr-hc spawn ROLE WORK --cwd DIR -- agy --model gemini-4-carbon --effort medium
mgr-hc spawn ROLE WORK --cwd DIR -- claude --model MODEL --effort EFFORT
mgr-hc spawn ROLE WORK --cwd DIR -- codex --no-daemon -c check_for_update_on_startup=false -m MODEL -c 'model_reasoning_effort="EFFORT"'
```

ROLE は略称表の正式な役割名（例 `researcher`）、WORK は作業名、DIR は担当の作業ディレクトリ。ラッパーを挟まない。起動前に [設定](../persona-llm-map.yaml) を読み、[manager.md](manager.md) に従い選ぶ。instance の指定を役割の設定より優先し、未指定のモデル・effort 引数は省く。選定理由と結果を記録し、返った `argv` を照合する。失敗や不一致なら送信も再起動もせず、判明した原因をユーザーに伝える。更新・信頼確認などの選択を代行しない。

## 背景の待機

待機する manager 自身の CLI で選ぶ。Claude は下表の待機をそのままバックグラウンドで実行し、戻ったら処理する。Codex は各コマンドの末尾に `--wake` を付けてバックグラウンドで実行し、必要な待機を揃えてターンを終える。`[mgr-wake]` では該当行の回収だけを行い、その結果で処理を続ける。

| 待機 | Codex の回収 |
| --- | --- |
| `mgr-hc directive wait` | `mgr-hc directive wait --collect` を1回実行する。失敗なら原因をユーザーに伝え、解消まで受付を張り直さない。成功なら [通知の扱い](manager.md#通知とユーザー入力の分離) と下記の受付手順に従う |
| `mgr-hc wait <ref> --after <turn_before>` | `mgr-hc read <ref>` が失敗したら `chat.md` の依頼と成果物を照合し、完了とせずユーザーに報告する。同じ担当の待機は張り直さない。成功して担当がまだ作業中なら同じ `turn_before` で張り直し、それ以外は下記の送信後の回収へ |
| `mgr-hc handoff wait` | `mgr-hc handoff status` で [転生](hc-reincarnation.md) の手順4へ |

別のターンが始まっても生きている待機を重ねない。`already_waiting` は正常。上表の回収前に中断して担当の待機がなくなったら、`chat.md` の ref と `turn_before` で未回収の待機だけを張り直す。受付の再開前には [manager の手順](manager.md#統括役からの依頼) で記録を照合する。

## 送信と回収

依頼と成果物の保存先を `chat.md` に記録し、長文はファイルで回収する。相手に起動結果の名前を instance 名として伝える。

1. `mgr-hc wait <ref>` で停止（`idle` / `done`）を待つ。`working` の相手には送らない。貼付けから Enter までの間に承認画面が開くと、Enter が承認になるため（herdr-core #564）。
2. `mgr-hc read <ref>` で画面を見て、選択画面、案内、書きかけの文が無いことを確かめる。`idle` でも出ていることがある。CLI の自動提案は無視してよい。判別できなければ送らず、ユーザーへ報告する。
3. `mgr-hc send <ref> --file <依頼ファイル>` または `mgr-hc send <ref> "<本文>"` を1回実行し、ref、結果と `turn_before` を `chat.md` の依頼に添える。
   - `started`: `mgr-hc wait <ref> --after <turn_before>` を、1体につき1つ、[背景の待機](#背景の待機)に従って走らせる。
   - `rejected`、`not_manager`: 送らずに停止し、ユーザーへ報告する。
   - rc=2 は送信前の引数エラー。`--file` の読取可否、UTF-8、空の本文などを直して手順1へ戻る。
   - `not_sent` は未送信。`cause: offered` なら [転生](hc-reincarnation.md) の決着まで送らない。`cause: check_failed` または `cause: starting`（起動中で hc が未入力を明示）は手順1から1回だけやり直し、続けばユーザーへ報告する。作業中なら手順1へ戻る。それ以外は送らずユーザーに報告する。
   - `unknown`（送信実行後に開始を確認できない）は `delivery-unknown` とする。再送、キー入力、待機、close、置換、再起動をせず、画面の内容を添えてユーザーへ報告する。

待機の `--timeout` は秒単位で、既定は無制限。送信後の待機が戻ったら `mgr-hc read <ref>` で確認する。`stopped` なら今回の依頼 ID に対応する `[mgr-push]` と成果物を照合する。それ以外や報告欠落は完了とせず、判別できた原因を報告する。`lost` は作業消失として扱う。`blocked` には代理応答、キー入力、close、再起動をしない。

エージェントから送った本文は、相手側で `<hc from="…">…</hc>` に包まれ、slash command は動かない。`/mgr` などは起動時の引数で渡す。

## 終了と入替え

閉じる機会は次の3つに限る。未回収のペルソナと `delivery-unknown` は閉じない。

| 機会 | 条件 |
| --- | --- |
| タスク終了時 | `auto` は [報告と終了](autonomy.md#報告と終了) に従う。介入時は `[mgr-push]` と成果物を回収済み。PR マージとローカル main 同期の後、ユーザーが完了を OK した。PR のない調査などでは、ユーザーの完了 OK だけでよい |
| 作業の途中での入替え | `[mgr-push]` と成果物を回収済みで、タスクが切り替わったか、作業完了から60分経過した。完了 OK は待たない |
| 転生時の旧 manager | [転生の終了条件](hc-reincarnation.md#旧-manager-の終了) |

`mgr-hc close <ref>` を実行する。ツールは停止中の対象について端末の終了と、画面がある場合は pane の消失を確認してから端末記録を削除する。対象、結果、確認項目を `chat.md` に残し、`closed` だけを成功とする。

- `rejected` の場合は `cause` を見る。`user_tab` なら閉じずにユーザーに任せる。`status` なら停止を待ち、条件を再確認してやり直す。`offered` なら [転生](hc-reincarnation.md) の決着まで閉じない。`identity`、`pane_count`、`check_failed` は操作を止めてユーザーに報告する。
- `unverified` は再実行や強制終了をせずユーザーに報告する。

## 統括役との受付と回答

[対象の manager](manager.md#統括役からの依頼) 本人だけが自分の root で使う。以下のコマンドには `mgr-hc directive` を付ける。`list` の `directives` と `show <ID>` で状態を復元する。本人確認が取れなければ進めない。

- `wait` は [背景の待機](#背景の待機) に従い1つ。戻ったら `event` と `id`、必要なら `question_id` を見て、`directive`（受領）、`answer`、`pr`、`closed`、`recheck` は `show <ID>` で照合して処理する。PR 報告・完了確認を含め、manager が通知するのは `unattended` のときだけ。質問が開いていて未回答・未通知と確認して直接知らせる。通知は重複させない。`stop` による `stopped` では受領処理をしない。
- `stop` が `stop_timeout`（終了コード3）なら受付は未停止として扱い、直接の作業も転生も始めない。通信中の `wait` は通信後に抜ける。バックグラウンドの `wait` の終了を確かめてから `stop` を再実行し、`stopped` を確認する。
- `update <ID> --state accepted --task <タスク名>` か、受領を断るなら `declined --note <理由>`。以後は失敗時に `failed --note <理由> --decisions <JSON>`、完了時に `done --note <結果1行と証拠の場所> --decisions <JSON>`。対応する issue があれば accepted・pr・done・failed の更新に `--issue <URL>` を付ける。
- ユーザーのマージ待ちは `update <ID> --state pr --pr <URL> --sha <head SHA> --decisions <JSON>` でマージ確認も置く。`ask --scene merge_approval` と、旧形式の `question` にある同場面への回答は `use_pr` で拒否される。旧質問があれば `withdraw` で取り下げ、検査済みの版を上記の更新で登録する。本番 deploy が伴えば明記する。`github_only: true` なら「マージして」と言われても回答登録やマージをせず、ユーザーに GitHub でのマージを案内する。manager が合格後そのままマージする場合は pr にしない。
- pr・done・failed は `--decisions` 必須。B の判断を JSON 配列（各件に `what`、`why`、`impact`、`revert`）かそのファイルのパスで渡す。判断がなければ `--decisions '[]'` を明示する。`cause: invalid` で `missing` があれば、列挙された不足項目をすべて補って再実行する。
- マージ確認以外は[場面の表](autonomy.md#自動での判断)に従い `ask <ID> --scene <キー> --file <質問>` に背景・選択肢・推奨を書く。操作承認は1件に絞り版や SHA まで指定する（`must_stop` は `--target` 必須）。`cli_prompt` は確認画面のある全端末について1台ごとに `--terminal <ref>` を付ける。期限があれば `--due <時差付きの ISO 8601 日時>` を付ける。質問と回答による状態変更はツールに任せ、`wait` で待つ。
- `cli_prompt` と `github_only` を除き、このタブでの明確な返答は `answer <質問ID> --file <JSON>` に `text` と `quote`（本人の原文）を入れて記録する。先着の回答だけを採り、競合時はこのタブの本人の指示を優先する。中継は回答者・質問・対象を照合し、範囲外、曖昧、対象変更なら進めず聞き直す。

### 質問の見直し

以下も `mgr-hc directive` を付ける。

- 自分の依頼で未回答の質問が不要になったら `withdraw <質問ID> --reason <理由>` で取り下げる。依頼が `question` なら `accepted` に戻り、`pr` なら `pr` のまま。回答と取り下げは先に保存された方だけが有効。閉じた質問への回答は `closed` で拒否される。履歴を残し、閉じた理由を `chat.md` に記録する。
- `pr`・`done`・`failed` への更新が `question_open` で拒否されたら、`questions` の各質問を確認する。まだ必要なら回答を待ち、不要なら `hint` に従って取り下げてから更新し直す。
- `question_id` のある `recheck` は、通常の `wait` または `wait --collect` で受信してから `reasons` をすべて確認する。`--wake` だけでは未受信で、受信前の `keep` は `not_delivered` で拒否される。質問がまだ必要なら `keep <質問ID>`、不要なら `withdraw`。時間の経過や状態不明だけで閉じない。回答済み・終了済みの質問は通知が止まり、`keep` できない。
  - 3つの理由は独立し、前の通知に未対応でも新しい理由を知らせる。受信までに重なった理由は1件の通知の `reasons` にまとめ、`reason` には `due`、`age`、`unknown` の順で最初に該当するものを返す。
  - `due` は同じ期限につき1回。別の理由で `keep` しても未通知の期限は残る。`age` は登録または直近の `keep` から24時間で1回。次の `keep` からまた24時間を数える。
  - `unknown` は判定不能が続く間に1回。未照会は復旧に数えない。`keep` の有無や時期にかかわらず、復旧を確認した後に再発すれば再び知らせる。
- `cli_prompt` は全端末で確認画面が終わると自動で閉じる。`closed`（`reason: cli_prompt`）を受けたら、許可を推測せず、各端末の状態と画面を確かめてから進む。
  - ツールは端末の終了（明示的な `not_found` を含む）か登録時からの `turn` の増加で、その端末の画面が終わったと判定する。登録時の状態なし・`blocked`・`error` から `idle`・`working`・`done` のいずれかに変わり、同じ状態が2回続いた場合も同じ。ref のない旧記録は自動で閉じない。
  - 同じ端末で読み取りに2回続けて失敗すると `unknown` を知らせる。未照会は失敗回数に含めず、読み取り成功で回数をリセットする。初回の失敗でも画面終了の判定に使う同一状態の連続は途切れる。ref の不一致は初回から判定不能とする。
- PR の照会でマージ・未マージの close・head SHA の変更が分かると、未回答のマージ確認は閉じる。PR の照会失敗は連続2回で `unknown` を知らせる。回答は初回の失敗から `pr_unknown` で拒否されるので、状態が確認できるまで進めない。
  - `pr`（`pr_state: merged` または `closed`）は[報告と終了](autonomy.md#報告と終了)に従う。別の質問を置く前に `update <ID> --state accepted --task <タスク名>` に戻す。
  - 未マージの close を再照会で確認できない間は、その通知と同じ依頼の未配送の回答を保留する。close が確定した場合も再開した場合も、その通知が回答より先に届く。後から届く `answer` や `show <ID>` の質問に `pr_closed_at` があれば、未マージで閉じる前の回答として扱う。旧記録に close の事実だけが残り時刻が不明なら、`pr_closed_time_unknown: true` が同じ意味を持つ。
  - 未マージで閉じても依頼が `pr` の間は監視が続く。再び開くたびに `recheck`（`reason: reopened`、`question_id: null`）が1回届く。`keep` は使わず、`show <ID>` と GitHub を照合する。同じ SHA でも旧質問には答えず、旧承認も使わない。マージ確認が必要なら `accepted` に戻し、現 head の検査後に `pr` に登録し直す。
  - SHA が変わったら（`closed` の `reason: sha_changed` を含む）、旧承認は使わない。`accepted` に戻し、新しい SHA の検査後にその SHA で `pr` に更新して聞き直す。別の依頼が進行中で戻せなければ、それを終えてから `show <ID>` と実際の PR を照合して再開する。
