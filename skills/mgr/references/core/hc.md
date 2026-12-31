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

- 統括役の依頼なら、確認画面を含め[登録してから](manager.md#登録してから尋ねる)タブを案内する。
- 対応依頼: 冒頭に、どの space のどのタブか、何が起きているか、何をしてほしいかを書き、名前に役割の日本語を添える。
  例: 「`mgr/main` の `rv3-herdr-core` タブ（レビュー担当、Codex）が、更新の選択画面で止まっています。タブを開いて選んでください。」
  引き継ぎ後の旧 manager は `sync` を使えないため、[転生時の案内](hc-reincarnation.md) だけを行う。作業主体はタブを案内する直前に `mgr-hc sync` を実行し、`tab_named` が true なら結果の `space` と `tab` で案内し、false なら先にアプリを開くよう頼む。null なら実際の machine 名、名前、address と開き方を伝える。この Mac の端末なら Herdr を開くか `hc attach t7`、別の machine なら Herdr の該当 machine のタブか `hc attach <machine>/t7` を案内する（`<machine>` は実際の machine 名、t7 は対象の address に置換）。直接頼まれた仕事でこの会話で答えれば足りる場合は「ここで答えてください」と書く。複数あれば1件ずつ名前から始める。
- 通知文: `<名前>: <してほしいこと>`。例: `mgr-notify --type confirmation --message "rv3-herdr-core: 更新画面の選択が必要"`。特定のペルソナに関わらない通知は作業名で始める。

## モデル起動

`concreteModel` と `effort` は設定から解決し、指定された値だけを agent argv に渡す。CLI の対応は次のとおりである。

| キー            | claude-code     | codex                                | agy             |
| --------------- | --------------- | ------------------------------------ | --------------- |
| `concreteModel` | `--model <値>`  | `-m <値>`                            | `--model <値>`  |
| `effort`        | `--effort <値>` | `-c 'model_reasoning_effort="<値>"'` | `--effort <値>` |

`agy` は起動前に `agy models` の一覧に `<concreteModel>-<effort>` があることを確認し、起動後は画面冒頭のモデル名と effort を照合する。`idle` でもモデル名がまだ出ていなければ、数秒待って `mgr-hc read <ref>` で読み直す。一覧にない、表示が違う、または確認できない場合は送信せずユーザーに知らせる。信頼画面で止まったら、[対応依頼](#対応依頼と通知)に従いその担当のタブをユーザーに案内し、そこで判断してもらう。代理応答や `--settings` による信頼の指定はしない。

Codex のペルソナと後継 manager では、更新の選択画面で起動が止まるのを防ぐため、起動ごとに `-c check_for_update_on_startup=false` を付ける。永続設定は変えない。0.180.0 の[設定定義](https://github.com/openai/codex/blob/rust-v0.180.0/codex-rs/core/config.schema.json)と[更新判定](https://github.com/openai/codex/blob/rust-v0.180.0/codex-rs/tui/src/updates.rs#L150-L158)に基づく。公式の無効化推奨は更新を集中管理する場合に限られ、実 CLI での抑止は未検証。時間切れなら選択を代行せずユーザーへ報告する。

Codex の `-c` は非推奨。effort は引用符付きの TOML 文字列で渡す。廃止時は代替をユーザーに確認する。

```sh
mgr-hc spawn ROLE WORK --cwd DIR -- agy --model gemini-4-carbon --effort medium
mgr-hc spawn ROLE WORK --cwd DIR -- claude --model MODEL --effort EFFORT
mgr-hc spawn ROLE WORK --cwd DIR -- codex --no-daemon -c check_for_update_on_startup=false -m MODEL -c 'model_reasoning_effort="EFFORT"'
```

ROLE は略称表の正式な役割名（例 `researcher`）、WORK は作業名、DIR は担当の作業ディレクトリ。ラッパーを挟まない。起動前に [設定](../persona-llm-map.yaml) を読み、[manager.md](manager.md) に従い選ぶ。instance の指定を役割の設定より優先し、未指定のモデル・effort 引数は省く。選定理由と結果を記録し、返った `argv` を照合する。失敗や不一致なら送信も再起動もせず、判明した原因をユーザーに伝える。更新・信頼確認などの選択を代行しない。

## 背景の待機

待機する manager 自身の CLI で選ぶ。Claude は下表の待機をそのままバックグラウンドで実行し、戻ったら処理する。Codex は各コマンドの末尾に `--wake` を付けてバックグラウンドで実行し、必要な待機を揃えてターンを終える。待機からの `[mgr-wake]` では該当行の回収だけを行い、その結果で処理を続ける。

| 待機 | Codex の回収 |
| --- | --- |
| `mgr-hc directive wait`（通常。確認画面・回答待ちも含む） | `mgr-hc directive wait --collect` |
| `mgr-hc directive wait --answers`（直接の仕事かその質問が残り、未完了の依頼もあるときだけ） | `mgr-hc directive wait --collect --answers` |
| `mgr-hc wait <ref> --after <turn_before>` | `mgr-hc read <ref>` が失敗したら `chat.md` の依頼と成果物を照合し、完了とせずユーザーに報告する。同じ担当の待機は張り直さない。成功して担当がまだ作業中なら同じ `turn_before` で張り直し、それ以外は下記の送信後の回収へ |
| `mgr-hc handoff wait` | `mgr-hc handoff status` で [転生](hc-reincarnation.md) の手順4へ |

Codex の受付は、該当する行の回収を1回実行する。失敗なら原因をユーザーに伝え、解消まで受付を張り直さない。成功なら[通知の扱い](manager.md#通知とユーザー入力の分離)と下記の受付手順に従う。

別のターンが始まっても生きている待機を重ねない。`already_waiting` は正常。統括役から `mgr-hc directive list` を促す定型文が届いたら、`--collect` はせず、[受付手順](#統括役との受付と回答)で依頼を確認する。上表の回収前に中断して担当の待機がなくなったら、`chat.md` の ref と `turn_before` で未回収の待機だけを張り直す。受付の再開前には [manager の手順](manager.md#統括役からの依頼) で記録を照合する。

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

- `wait` は [背景の待機](#背景の待機) に従い1つ。`wait --answers` は新しい依頼を受けず、`ready` にせずに回答・PR の結果・質問に関する通知を待つ。戻ったら `event` と `id`、必要なら `question_id` を見て、`directive`（受領）、`answer`、`pr`、`closed`、`recheck` は `show <ID>` で照合して処理する。`unattended` は[登録後の通知](manager.md#登録してから尋ねる)に従う。`stop` による `stopped` では受領処理をしない。
- `event: unasked`（通常の受付で既定5分後、同じ停止につき1回、`id` は依頼 ID、`question_id` は `null`）や統括役からの定型の確認は回答でも承認でもない。`list` と `show <ID>` で依頼を確認し、ユーザーの答えや操作を待っているなら[未登録の分を登録する](manager.md#登録してから尋ねる)。それ以外は作業を続けるか、CI など待っているものを確認して受付を張り直す。Codex の `wait --collect` は保存済みの有効な `unasked` を別件の PR 通知より先に返す。PR 通知は次の受付で扱う。
- `stop` が `stop_timeout`（終了コード3）なら受付は未停止として扱い、直接の作業も転生も始めない。通信中の `wait` は通信後に抜ける。バックグラウンドの `wait` の終了を確かめてから `stop` を再実行し、`stopped` を確認する。
- `update <ID> --state accepted --task <タスク名>` か、受領を断るなら `declined --note <理由>`。以後は失敗時に `failed --note <理由> --decisions <JSON>`、完了時に `done --note <結果1行と証拠の場所> --decisions <JSON>`。対応する issue があれば accepted・pr・done・failed の更新に `--issue <URL>` を付ける。
- `done`・`failed` への更新や `pr` から `accepted` への変更が `cause: answers_waiting` で拒否されたら、`question_ids` の各回答を[照合・記録して受け取る](#回答の受け取り)。実行前に前提が変わった場合は[回答後の取り下げ](#質問の見直し)もできる。保留中は解消を待つ。未受領分を解消してから更新し直し、閉じた PR や差し替え前の版への承認は使わない。

### 質問の登録と回答のコマンド

[登録してから尋ねる](manager.md#登録してから尋ねる)手順で使う。以下も `mgr-hc directive` を付ける。

- `received` なら[起票と記録](manager.md#統括役からの依頼)を済ませ、`update <ID> --state accepted --task <タスク名>` の後に登録する。受けるかどうかが問題なら尋ねずに `update <ID> --state declined --note <理由>`。
- `accepted` と `question` ではそのまま `ask` を使う。回答・取り下げ・自動終了で未回答の質問がすべてなくなるまで `question` のまま。最後の1件がなくなると `accepted` に戻る。
- `pr` のマージ確認は登録済み。別の質問は `update <ID> --state accepted --task <タスク名>` で戻してから登録する。別の依頼が進行中で戻せない間は尋ねない。
- マージ確認以外は[場面の表](autonomy.md#自動での判断)から選び、`ask <ID> --scene <キー> --file <件の JSON ファイル>`。
- ユーザーのマージ待ちは `update <ID> --state pr --pr <URL> --sha <head SHA> --decisions <JSON> --card <件の JSON またはファイル名>`。manager が合格後そのままマージする場合は pr にしない。`ask --scene merge_approval` と旧形式の `question` にある同場面への回答は `use_pr` で拒否される。旧質問は `withdraw` で取り下げ、検査済みの版を上記の更新で登録する。
- pr・done・failed は `--decisions` 必須。B の判断を JSON 配列（各件に `what`、`why`、`impact`、`revert`）かそのファイルのパスで渡す。判断がなければ `--decisions '[]'` を明示する。`cause: invalid` で `missing` があれば、列挙された不足項目をすべて補って再実行する。
- どちらも `question_id`、`number`（登録順の Q 番号）、`rev`（初版は整数 1）、`answerer` を確認する。同じ依頼・場面・対象・題名の未回答分は同じ件が返る。質問と回答による状態変更は道具に任せ、[今の作業に応じた受付](manager.md#統括役からの依頼)で待つ。以下の質問 ID には `answer`、`withdraw`、`keep`、`receive` とも Q 番号を使える。

#### 件の書き方

JSON オブジェクト1つに判断か作業を1つだけ書く。本人が操作するかしないかだけなら作業。判断も要るなら先に判断を出し、必要になった作業だけを後から `related` で結ぶ。以下の字数は上限。

- 共通の必須項目は `kind`、`title`（1行40字）、`background`（何の話でなぜ今要るか、250字）、`if_ignored`（放置したときの影響、120字）、`blocks`（ほかに進められる仕事がなければ `project`、この依頼だけ止まるなら `task`、止まらなければ `none`）。`task` と `project` では `blocked`（止まっている AI の作業の中身、60字）が必須。`none` では付けない。
- 任意の `related` は関連する Q 番号、`links` は読まなくても決められる補足 URL の文字列配列。
- 操作の承認には `target`（版や SHA まで特定した対象1件、1行。`ask` では `--target` でも可）を付ける。`must_stop` は対象付きの判断。`cli_prompt` は作業とし、確認画面のある全端末の ref を `terminals` の文字列配列か、端末ごとの `--terminal <ref>` で渡す。

**判断（`kind: decision`、全体900字）** は題名を問いにする。一般論を避け、同じ場面で今と選んだ後を比べられるようにする。

- `case`（150字）に実際にだれが何をして何が起きたかを書く。未発生ならそう明記し、起こりうる場面を1つ挙げる。`now`（120字）に今のままならその場面でどう動くかを書く。
- `options` は2〜4個の配列。各要素に `label`（40字）、`result`（動きがどう変わるか）、`good`（良い点）、`bad`（悪い点、以上各80字）を書く。必要なら `when`（選ぶ場面、40字）を添える。記号は配列順に a〜d が付く。番号や記号を自分で付けない。
- `recommend` に `choice`（勧める記号か `none`）と `reason`（理由、80字）を書く。選んだ後の扱いの補足は任意の `option_note`（100字）。
- 実在する期限だけ `due` に `at`（時差付き ISO 8601 日時）か `before`（「〇〇の前まで」）と `reason`（理由）を書く。文の期限は24時間の判定や期限切れの見直しに使わない。

**作業（`kind: action`、全体1200字）** は手順と同じ内容を「〜してください」と題名にする。時刻や締め切りを指定せず、`due` も `--due` も付けない。遅れると起きる事実だけを `if_ignored` に書く。日付が分かる場合は作業だけの任意項目 `lapse` に `on`（実在する日付、YYYY-MM-DD）と `what`（その日に起きる事実、30字）を書く。急ぎの度合いは `blocks` だけで決まる。

- `steps` は1〜8個の文字列配列（各200字）。いつ始めてもよいよう、待つ必要がありうるなら最初に見分け方と、待つ場合の抜け方・再開方法を書く。方法を1つに絞り、開く場所、コマンド、選ぶ項目、押すキー、確かめ方、抜け方を毎回すべて書く。
- 戻せない操作の前に、後の手順に必要な画面・項目・権限を確かめる。画面によって名前が違うものが同じ対象を指すなら、その関係を説明する。失敗したときの戻り方は、失敗しうる手順の中に書く。
- 期待どおりの画面、既に済んでいる画面、それ以外の画面での行動を分ける。選ぶ項目が見当たらないときや押しても変わらないときの行動も書く。連絡が要るならその手順に入力先のタブを示す。
- タブを開く手順には、タブのまとまりとタブの名前、閉じてよいか、だれがいつ閉じるかを書く。閉じるとプログラムが終わるなら「ほかのタブに移る」とする。
- `effects`（許すこと、変化、分かっている危険の有無、取り消し方。なければ「なし」、200字）、`done_when`（だれが何で完了を確かめるか、80字）、`if_not_done`（しない・できない場合の結果と画面の扱い、100字）を書く。

**マージ確認** の `--card` も同じ形。道具が `target` と PR のリンクを付ける。題名と本文では「取り入れる」と書き、「マージ」を使うなら初出で意味を添える。`background` に利用者から見た変化、レビュー・QA・CI の結果、本番反映の有無と別途確認する場合はその旨を書く。通常は判断で、`options` に「この版を取り入れる（マージする）」「直してほしい」「取りやめる」の順で各案の `result`・`good`・`bad` だけを入れる。`label` と `when` は固定。`mgr_prompts/settings.yaml` を変える PR（`github_only`）は GitHub で本人にマージを頼む作業にする。

**登録前** に、会話やリンクを見ずに初めて読む人が決められ、日を置いても手順を完結できるか見直す。

- プロジェクトの用途と初出の用語・役割を説明し、同じ対象は別の件でも同じ名前で呼ぶ。確認用と本番を区別し、公開・反映の範囲、別途聞く時期とそれまで残る問題を書く。今起きている問題か、次の出来事まで影響がないならその予定があるかを書く。AI の作業が止まったままになるなら `if_ignored` にも書く。不明・未確認ならそう書く。
- 確認に合格したと書くときは、どの環境で何を試した結果かを示す。まだ試していない動きは「見込み」と書く。
- 回答だけですぐ始まることと、別に聞いてから始めることを分ける。AI が続けて行う操作とデータへの影響も示す。
- 今の動きと同じ案は `result` にそう書く。各案で、だれがどこで何をするか、自動か手動か、済んだ分の扱い、後で別の案に変えられるか、失敗すると何に困るか、どこまで影響するか、損を元に戻せるかを書く。手間・件数・費用が判断を左右するなら、各案で実際にかかる分に絞り、概算の範囲と根拠を示す。
- 「しない」と答えた後に起きること、改めて聞くか、気が変わったらどうするかを `if_ignored` を読まなくても分かるように `if_not_done` に書く。
- 作業中に AI を止める必要があるか、失敗した分をだれがやり直すか、再び同じ作業が要るならいつごろかを示す。許可や信頼が後で増えたものにも効くかを書く。
- 本文に認証情報、内部 ID、40桁の SHA、過去の文を指す「前のメッセージ」「上のメッセージ」「先ほど」「さきほど」「さっき」「前述」を入れない。全体字数からバッククォートで囲んだコマンド、URL、道具が付ける文は除く。収まらなければ独立した件に分ける。`invalid` なら `hint` や `errors` の不備をすべて直す。

#### このタブでの本人の回答

- `answer <Q番号> --file <回答の JSON ファイル>` に、見せた版の整数 `rev`、`choice`、本人の原文全体 `quote`、必要なら補足 `text` を渡す。判断は実在する小文字の記号か、どの案でもない `other`（`text` 必須）。作業は「済んだ」なら `done`、「しない」なら `skip`。`cli_prompt` と `github_only` は本人の `skip` だけ受け、完了は端末・PR の状態で確かめる。代行しない。
- 複数の番号を名指ししたら同じ原文全体で1件ずつ記録する。包括承認は受けず、番号なしは対象が1件に決まるときだけ。Q 番号だけなら全文を示す。新形式の返答で `Q` のない `2a` は `Q2 a` と読み、表示順から推測しない。示した件に該当しなければ登録せず聞き直す。`kind` のない旧質問は選んだ文言を含む `text` と `quote` だけを渡す。旧形式の確認画面・GitHub 限定の回答は登録しない。
- `quote_mismatch` なら原文を変えず転記ミスだけ直す。原文の照合を避けるために `other` を使わない。番号違いや曖昧な答えは番号・記号・文言で一度確認する。`changed` なら最新版を示し直す。`Q番号 ? 質問` は回答として記録せず（`not_an_answer`）、質問に答える。説明不足や選択肢・対象の変更で出し直すなら取り下げて新しい番号で登録する。
- 保存成功時は `answer.number` と `answer.at` を伝える。このタブでの記録は同時に受け取り済みになる。`answered` なら先着の回答を上書きしない。

### 回答の受け取り

以下も `mgr-hc directive` を付ける。`wait` や `--collect` が `answer` を返しただけでは受け取りにならない。中断後や `answers_waiting` が出たとき（引数なしの `mgr-hc` も含む）は `list` で質問 ID を依頼に対応付ける。

1. `show <依頼ID>` の `verified: true` を確認し、回答者、入口（`answer.via`）、質問、対象、版を照合する。質問に `closed` があれば実行しない。`pr_notice: unverified_close` なら[保留中の回答](#質問の見直し)として通知を待つ。
2. どちらのタブからでも `answer` に写された `number`、`rev`、`title`、`choice`、`label` で件と選択肢を特定し、回答者、原文、条件、対象、次の扱いとともに該当タスクの `chat.md` に残す。旧形式は `text` を読む。原文の番号から推測し直さない。条件や文意が選択と食い違うなら進めず確認する。
3. 未受領（`received_at: null` または旧記録で未配送）なら現在の manager が `receive <質問ID>` で受け取りを記録し、`received_at` と `received_by` を確認する。再実行しても受け取りは重複せず、依頼の状態は変わらない。

`skip` と `other` は何も許可しない。作業の完了も別操作の承認に使わない。`done` は受け取り後に `done_when` で確認し、不足があればその内容を添えて新しい件を登録する。通常のマージ確認でこの版のマージを認める選択肢は a だけ。

受け取りと実行は分ける。範囲外、曖昧、対象変更なら進めず聞き直す。`list` で依頼に `carry_over: true` があれば、前任が対象付きの承認を受け取った後に manager の `update` が成功していない。別の質問の登録・回答・取り下げ・自動終了では実行待ちは終わらない。旧記録で `received_at` がなく `delivered: true` なら受け取り不明。どちらも履歴・タスク記録・実際の PR 等と照合し、未実行と確かめた操作だけを続ける。実行直前に再び `show` で質問に `closed` がないことを確かめ、マージ直前には PR の URL、head SHA、状態も照合する。

### 質問の見直し

以下も `mgr-hc directive` を付ける。

- 自分の依頼で未回答の質問が不要になったら `withdraw <質問ID> --reason <理由>` で取り下げる。依頼が `pr` なら `pr` のまま。回答と取り下げが競合したら先に成立した方を確認する。閉じた質問への回答は `closed` で拒否される。履歴を残し、閉じた理由を `chat.md` に記録する。
- 回答後も、実行前に前提が変わったら操作を止め、`withdraw <質問ID> --answered --reason <理由>` で原文を残して取り下げる。PR のマージ後も、依頼を `accepted` に戻した後の別の承認は取り下げられる。受け取り後に manager の `update` が成功した場合など、`transition` で拒否されたら履歴と実行結果を確認する。取り下げの理由と成否を `chat.md` に残し、成否によらず古い承認では実行しない。このタブの本人の指示が回答と食い違えば本人を優先し、実行前なら同様に取り下げ、まだ答えが要るなら[登録してから尋ねる](manager.md#登録してから尋ねる)。実行後なら結果と指示との違いを知らせる。
- `pr`・`done`・`failed` への更新が `question_open` で拒否されたら、`questions` の各質問を確認する。まだ必要なら回答を待ち、不要なら `hint` に従って取り下げてから更新し直す。
- `recheck` の `reason: answer_held` は、PR の close の再照会に連続で失敗し、`question_id` の回答を保留中という知らせ。保留が続けば転生後の後継にも1回届く。`receive` が `answer_held` で拒否された場合も同様に扱う。`keep` は使わず、`answers_waiting` にあっても保留中は受け取りも実行もせず、受付を維持して下記の PR の通知を待つ。統括役から再開を促されたら、止まっている受付を[今の作業に応じて再開する](manager.md#統括役からの依頼)。
- それ以外で `question_id` のある `recheck` は、`wait` または `wait --collect`（いずれも `--answers` を含む）で受信してから `reasons` をすべて確認する。`--wake` だけでは未受信で、受信前の `keep` は `not_delivered` で拒否される。質問がまだ必要なら `keep <質問ID>`、不要なら `withdraw`。時間の経過や状態不明だけで閉じない。回答済み・終了済みの質問は通知が止まり、`keep` できない。
  - 3つの理由は独立し、前の通知に未対応でも新しい理由を知らせる。受信までに重なった理由は1件の通知の `reasons` にまとめ、`reason` には `due`、`age`、`unknown` の順で最初に該当するものを返す。
  - `due` は同じ期限につき1回。別の理由で `keep` しても未通知の期限は残る。`age` は登録または直近の `keep` から24時間で1回。次の `keep` からまた24時間を数える。
  - `unknown` は判定不能が続く間に1回。未照会は復旧に数えない。`keep` の有無や時期にかかわらず、復旧を確認した後に再発すれば再び知らせる。
- `cli_prompt` は全端末で確認画面が終わると自動で閉じる。`closed`（`reason: cli_prompt`）を受けたら、許可を推測せず、各端末の状態と画面を確かめてから進む。
  - ツールは端末の終了（明示的な `not_found` を含む）か登録時からの `turn` の増加で、その端末の画面が終わったと判定する。登録時の状態なし・`blocked`・`error` から `idle`・`working`・`done` のいずれかに変わり、同じ状態が2回続いた場合も同じ。ref のない旧記録は自動で閉じない。
  - 同じ端末で読み取りに2回続けて失敗すると `unknown` を知らせる。未照会は失敗回数に含めず、読み取り成功で回数をリセットする。初回の失敗でも画面終了の判定に使う同一状態の連続は途切れる。ref の不一致は初回から判定不能とする。
- PR の照会でマージ・未マージの close・head SHA の変更が分かると、未回答のマージ確認は閉じる。PR の照会失敗は連続2回で `unknown` を知らせる。回答は初回の失敗から `pr_unknown` で拒否されるので、状態が確認できるまで進めない。
  - `pr`（`pr_state: merged` または `closed`）は[報告と終了](autonomy.md#報告と終了)に従う。別の質問を置く前に `update <ID> --state accepted --task <タスク名>` に戻す。
  - 未マージの close を再照会で確認できない間は、その通知と同じ依頼の未受領の回答を保留する。close が確定した場合も再開した場合も、その通知が回答より先に届く。後から届く `answer` や `show <ID>` の質問に `pr_closed_at` があれば、未マージで閉じる前の回答として扱う。旧記録に close の事実だけが残り時刻が不明なら、`pr_closed_time_unknown: true` が同じ意味を持つ。
  - 未マージで閉じても依頼が `pr` の間は監視が続く。再び開くたびに `recheck`（`reason: reopened`、`question_id: null`）が1回届く。`keep` は使わず、`show <ID>` と GitHub を照合する。同じ SHA でも旧質問には答えず、旧承認も使わない。マージ確認が必要なら `accepted` に戻し、現 head の検査後に `pr` に登録し直す。
  - SHA が変わったら（`closed` の `reason: sha_changed` を含む）、旧承認は使わない。`accepted` に戻し、新しい SHA の検査後にその SHA で `pr` に更新して聞き直す。別の依頼が進行中で戻せなければ、それを終えてから `show <ID>` と実際の PR を照合して再開する。
