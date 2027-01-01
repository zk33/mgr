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

待機の `--timeout` は秒単位で、既定は無制限。送信後の待機が戻ったら `mgr-hc read <ref>` で確認する。`stopped` なら今回の依頼 ID に対応する `[mgr-push]` と成果物を照合する。それ以外や報告欠落は完了とせず、判別できた原因を報告する。`lost` は作業消失として扱う。`blocked` には代理応答、キー入力、close、再起動をしない（[確認画面への答え](#確認画面への答え)の `apply` を除く）。

エージェントから送った本文は、相手側で `<hc from="…">…</hc>` に包まれ、slash command は動かない。`/mgr` などは起動時の引数で渡す。

## 終了と入替え

[担当の終了確認](manager.md#担当の終了確認)に従う。送信後の `wait --after` で `stopped` / `error` が返ると `cleanup_hint` が確認を促す。タスク切替時と作業完了から60分後の入替えでも同じ確認を行う。manager の端末は[転生の手順](hc-reincarnation.md)でのみ扱う。

`mgr-hc read <ref>` で作業が停止し、返事や許可を待っていないことを確認する。`idle` / `done` は `mgr-hc close <ref>`、`error` の担当は `mgr-hc close <ref> --discard-error "<記録した不要理由>"` を使う。ツールは停止中の対象について端末の終了と、画面がある場合は pane の消失を確認してから端末記録を削除する。対象、結果、確認項目を `chat.md` に残し、`closed` だけを成功とする。

- `rejected` の場合は `cause` を見る。`user_tab` なら閉じずにユーザーに任せる。`status` なら停止を待ち、条件を再確認してやり直す。`offered` なら [転生](hc-reincarnation.md) の決着まで閉じない。`identity`、`pane_count`、`check_failed` は操作を止めてユーザーに報告する。
- `unverified` は再実行や強制終了をせずユーザーに報告する。

## 統括役との受付と回答

[対象の manager](manager.md#統括役からの依頼) 本人だけが自分の root で使う。以下のコマンドには `mgr-hc directive` を付ける。`list` の `directives` と `show <ID>` で状態を復元する。本人確認が取れなければ進めない。

- `wait` は [背景の待機](#背景の待機) に従い1つ。`wait --answers` は新しい依頼を受けず、`ready` にせずに回答・訂正・PR の結果・質問に関する通知を待つ。戻ったら `event` と `id`、必要なら `question_id` を見て、`directive`（受領）、`answer`、`correction`、`pr`、`closed`、`recheck` は `show <ID>` で照合して処理する。`unattended` は[登録後の通知](manager.md#登録してから尋ねる)に従う。`stop` による `stopped` では受領処理をしない。
- `event: unasked`（通常の受付で既定5分後、同じ停止につき1回、`id` は依頼 ID、`question_id` は `null`）や統括役からの定型の確認は回答でも承認でもない。`list` と `show <ID>` で依頼を確認し、ユーザーの答えや操作を待っているなら[未登録の分を登録する](manager.md#登録してから尋ねる)。それ以外は作業を続けるか、CI など待っているものを確認して受付を張り直す。Codex の `wait --collect` は保存済みの有効な `unasked` を別件の PR 通知より先に返す。PR 通知は次の受付で扱う。
- `stop` が `stop_timeout`（終了コード3）なら受付は未停止として扱い、直接の作業も転生も始めない。通信中の `wait` は通信後に抜ける。バックグラウンドの `wait` の終了を確かめてから `stop` を再実行し、`stopped` を確認する。
- `update <ID> --state accepted --task <タスク名>` か、受領を断るなら `declined --note <理由>`。以後は失敗時に `failed --note <理由> --decisions <JSON>`、完了時に `done --note <結果1行と証拠の場所> --decisions <JSON>`。対応する issue があれば accepted・pr・done・failed の更新に `--issue <URL>` を付ける。
- `done`・`failed` への更新や `pr` から `accepted` への変更が `cause: answers_waiting` で拒否されたら、`question_ids` の各回答を[照合・記録して受け取る](#回答の受け取り)。実行前に前提が変わった場合は[回答後の取り下げ](#質問の見直し)もできる。保留中は解消を待つ。未受領分を解消してから更新し直し、閉じた PR や差し替え前の版への承認は使わない。
- `cause: corrections_waiting` なら `correction_ids` を[受け取って](#訂正の受け取り)からやり直す。

### 質問の登録と回答のコマンド

[登録してから尋ねる](manager.md#登録してから尋ねる)手順で使う。以下も `mgr-hc directive` を付ける。

- `received` なら[起票と記録](manager.md#統括役からの依頼)を済ませ、`update <ID> --state accepted --task <タスク名>` の後に登録する。受けるかどうかが問題なら尋ねずに `update <ID> --state declined --note <理由>`。
- `accepted` と `question` ではそのまま `ask` を使う。回答・取り下げ・自動終了で未回答の質問がすべてなくなるまで `question` のまま。最後の1件がなくなると `accepted` に戻る。
- `pr` のマージ確認は登録済み。別の質問は `update <ID> --state accepted --task <タスク名>` で戻してから登録する。別の依頼が進行中で戻せない間は尋ねない。
- ユーザーのマージ待ちは `update <ID> --state pr --title <題名> --pr <URL> --sha <head SHA> --decisions <JSON>` でマージ確認を置く。選択肢は自動で付く（`github_only` は作業）。`ask --scene merge_approval` と、旧形式の `question` にある同場面への回答は `use_pr` で拒否される。旧質問があれば `withdraw` で取り下げ、検査済みの版を上記の更新で登録する。本番 deploy が伴えば `--note` に明記する。`github_only: true` なら「マージして」と言われても回答登録やマージをせず、ユーザーに GitHub でのマージを案内する。manager が合格後そのままマージする場合は pr にしない。
- pr・done・failed は `--decisions` 必須。B の判断を JSON 配列（各件に `what`、`why`、`impact`、`revert`）かそのファイルのパスで渡す。判断がなければ `--decisions '[]'` を明示する。`cause: invalid` で `missing` があれば、列挙された不足項目をすべて補って再実行する。
- マージ確認以外は[場面の表](autonomy.md#自動での判断)に従い `ask <ID> --scene <キー> --title <題名> [--option <文言> ...] --file <本文>`。操作承認は1件に絞り版や SHA まで指定する（`must_stop` は `--target` 必須）。`cli_prompt` は確認画面のある端末ごとに1件とし、`--terminal <ref>` を付ける。画面の文と選択肢はツールが付ける。本文には操作、対象（スクリプトの中身など画面で分からない点も含む）、理由、許可すると起きることと戻せるか、許可しない場合の進め方を書く。画面に認証情報が見えるときは `--no-screen` を付け、値を書かない。
- 題名は40字以内。判断は選択肢を2〜4個、作業はなし。`cli_prompt` に `--option` は付けない。`--title` と `--option` は各1行で番号や記号を付けない。
- 実際の場面、今の動き、各案でどう変わるか、勧める案と理由を書く。
- 作業に時刻や締め切りを付けず、待つ必要があるか手順の中で確かめられるようにし、遅れると起きる事実だけを書く。
- 「前のメッセージ」を参照させず、手順はその件に全部書く。
- 登録結果の `number` を使い、内部 ID は見せない。内容や対象を直すなら取り下げて新しい番号で登録する。判断に期限があれば `--due <時差付きの ISO 8601 日時>` を付ける。[今の作業に応じた受付](manager.md#統括役からの依頼)で待つ。
- `2a` は番号2の a。行順や内部 ID の末尾で読まない。`14 a、12 b` は空白区切りも可。`14a`・全角・大文字も同じで、先頭の Q は無視する。番号なしや言葉だけでも対象と選択が一意なら受け、曖昧なら聞き直す。「全部OK」は受けない。`quote_mismatch` は原文を変えず聞き直す。
- `cli_prompt` と `github_only` を除き、このタブの回答は1件ずつ `answer <番号> --file <JSON>` で記録し受け取り済みにする。先着を上書きしない。各件の `quote` に同じ返答原文の全文を入れる。選択肢があれば `choice` に記号、補足は `text` に入れる。どれにも当たらなければ `choice` は `other` で `text` 必須。選択肢のない件は `choice` を省き `text` 必須。

### 回答の受け取り

以下も `mgr-hc directive` を付ける。`wait` や `--collect` が `answer` を返しただけでは受け取りにならない。中断後や `answers_waiting` が出たとき（引数なしの `mgr-hc` も含む）は `list` で質問 ID を依頼に対応付ける。

1. `show <依頼ID>` の `verified: true` を確認し、回答者、入口（`answer.via`。`web` は画面からの本人の回答）、質問、対象、版を照合する。質問に `closed` があれば実行しない。`pr_notice: unverified_close` なら[保留中の回答](#質問の見直し)として通知を待つ。
2. 該当タスクの `chat.md` に回答者、回答の原文、対象、次の扱い（実行待ち、再確認など）を残す。
3. 未受領（`received_at: null` または旧記録で未配送）なら現在の manager が `receive <質問ID>` で受け取りを記録し、`received_at` と `received_by` を確認する。再実行しても受け取りは重複せず、依頼の状態は変わらない。

受け取りと実行は分ける。マージを許すのは該当するマージ確認の a だけ（選択肢のない旧確認は原文で判断）。マージ確認の b・c・`other` と作業の返答は何も許可しない。範囲外、曖昧、対象変更なら進めず聞き直す。`list` で依頼に `carry_over: true` があれば、前任が対象付きの回答（承認とは限らない）を受け取った後に manager の `update` が成功していない。別の質問の登録・回答・取り下げ・自動終了では実行待ちは終わらない。旧記録で `received_at` がなく `delivered: true` なら受け取り不明。どちらも履歴・タスク記録・実際の PR 等と照合し、未実行と確かめた操作だけを続ける。実行直前に再び `show` で質問に `closed` がないことと未受領の訂正がないことを確かめ、マージ直前には PR の URL、head SHA、状態も照合する。

### 確認画面への答え

`cli_prompt` は[回答の受け取り](#回答の受け取り)に従い本人の原文を `chat.md` に残し、`receive` 後に `mgr-hc directive apply <質問ID>` を1回実行する。`other` が断りでもやり方の変更でもなければ実行せず聞き直す。キーを自分で押さず、統括役や自分の判断で許可しない。

- 許可は質問に載せた画面の1回の操作だけに効く。担当の待機を続け、次の確認画面は新しく登録する。
- 断りややり方の変更では Esc が担当のターン全体を中断し、並行の呼び出しも止める。停止を待ち、本人の原文を付けて `mgr-hc send` で別の進め方を頼む。方法がなければ C で尋ねる。
- `screen_changed` なら答えを使わず画面を読む。確認画面が残っていれば `withdraw <質問ID> --answered --reason <理由>` の後に新しく登録する。終わっていれば作業に戻る。
- `local_only` なら担当のタブを案内する。省略された内容を見て許可するときも本人が端末で操作する。
- `used` なら何もしない。`unknown` や実行途中の停止では再実行せず、画面を添えて本人に知らせる（`fault`）。後継も受領済みで `applied` がない質問だけを実行できる。

### 訂正の受け取り

`correction` が届くか、`answers_waiting` に訂正 ID(末尾が `-C1` など)があれば、次の区切りで扱う。区切りは、担当の待機から戻ったときと、次の委譲、commit、push、質問の登録、PR、マージの前。

1. `show <依頼ID>` の `verified: true` を確認し、`corrections` の原文、`text`、`question_id` を読む。
2. `chat.md` に原文、影響する作業、次の扱いを残し、`receive <訂正ID>` で受け取る。
3. 影響を受ける作業だけを止めて直し、ほかは続ける。作業中の担当には送らず、停止後に直しを頼む。
4. 訂正は依頼本文と統括役の前の回答より優先し、同じ点は新しい訂正を採る。答えが明らかなら聞き直さず、不要になった質問は取り下げる。分からない点だけを登録する。
5. [承認には使わない](autonomy.md#自動での判断)。固定の場面の質問は残す。未実行の承認の対象に影響するなら、実行せず `withdraw <質問ID> --answered --reason <理由>` で取り下げる。その質問への本人の回答の `at` が訂正の `at` より後なら、訂正後の新しい回答として扱う。実行後なら結果と訂正の違いを知らせる。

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
- PR の照会でマージ・未マージの close・head SHA の変更が分かると、未回答のマージ確認は閉じる。PR の照会失敗は連続2回で `unknown` を知らせる。このタブの回答は照会失敗時に `pr_unknown` で拒否される。統括役経由か画面からの本人のマージ確認への回答は、照会に失敗しても `answer.pr_error` 付きで届く。マージ直前に同じ URL、OPEN、同じ head SHA を確認できるまでマージしない。
  - `pr`（`pr_state: merged` または `closed`）は[報告と終了](autonomy.md#報告と終了)に従う。別の質問を置く前に `update <ID> --state accepted --task <タスク名>` に戻す。
  - 未マージの close を再照会で確認できない間は、その通知と同じ依頼の未受領の回答を保留する。close が確定した場合も再開した場合も、その通知が回答より先に届く。後から届く `answer` や `show <ID>` の質問に `pr_closed_at` があれば、未マージで閉じる前の回答として扱う。旧記録に close の事実だけが残り時刻が不明なら、`pr_closed_time_unknown: true` が同じ意味を持つ。
  - 未マージで閉じても依頼が `pr` の間は監視が続く。再び開くたびに `recheck`（`reason: reopened`、`question_id: null`）が1回届く。`keep` は使わず、`show <ID>` と GitHub を照合する。同じ SHA でも旧質問には答えず、旧承認も使わない。マージ確認が必要なら `accepted` に戻し、現 head の検査後に `pr` に登録し直す。
  - SHA が変わったら（`closed` の `reason: sha_changed` を含む）、旧承認は使わない。`accepted` に戻し、新しい SHA の検査後にその SHA で `pr` に更新して聞き直す。別の依頼が進行中で戻せなければ、それを終えてから `show <ID>` と実際の PR を照合して再開する。
