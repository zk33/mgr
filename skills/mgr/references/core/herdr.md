# Herdr と委譲

managerは、Herdr を使って範囲が限定された割り当て作業を委譲し、その実際の結果を回収する。
選定したペルソナ、理由、起動結果、成果をタスク記録に残す。

稼働時間については `herdr pane current` で自paneを確定してから、`herdr pane process-info --pane <自pane_id>`の`foreground_processes`にあるagent本体のpidを取り、`ps -o lstart= -p <pid>`の起動時刻と現在時刻の差から算出する。

## herdr使用ルール

- ペルソナの `blocked`（承認待ち）に代理応答しない。Enter / esc を送らず、ユーザー判断が返るまで close も restart もしない。
- agent pane の完了検知に `herdr pane wait-output` を使わない。依頼文のエコーで偽合格するためであり、非 agent 背景 pane は対象外である。
- 長文報告は pane 経由だけで回収しない。依頼時点でリポジトリ外ファイルへ書かせ、pane には結論だけ返させる。

## paneレイアウト

managerはHerdrのpaneを分割して各ペルソナを配置する。
manager pane一番左の1列を占有する。
それ以外のペルソナはmanagerの右側に最大2列×4行＝8paneの作業領域を作って配置する。この2列×4行は容量上限であり、事前作成する格子ではない。managerは専用paneが必要な委譲の直前に、必要な1paneだけを増やす。pane IDを固定値として推測せず、必要のないpaneを事前作成しない。

増設前と各split後に、実際のpane状態を確認する。

```bash
herdr pane list
herdr pane layout --current
```

Herdr v0.9.5では`pane current`と`pane layout --current`は`HERDR_PANE_ID`で呼出し元paneを解決する。呼出し元情報がない場合はfocus中paneへfallbackするため、その結果を自paneと断定せず、記録済みの固定identityと照合する。自paneを確定できなければ分割しない。

自paneを分割する場合は、先に`herdr pane current`で自pane IDを確定して位置引数に渡す。分割対象は必ず実pane IDで指定する。manager paneだけから最初の作業paneを増やす場合は、次のように`result.pane.pane_id`を取得する。

```bash
manager_pane="$(herdr pane current | python3 -c 'import json, sys; print(json.load(sys.stdin)["result"]["pane"]["pane_id"])')"
first_work_pane="$(herdr pane split "$manager_pane" --direction right --no-focus | python3 -c 'import json, sys; print(json.load(sys.stdin)["result"]["pane"]["pane_id"])')"
herdr pane list
herdr pane layout --current
```

追加の1paneが必要な場合は、直前の`herdr pane layout --current`で選んだ実pane IDを`target_pane`に入れる。同じ作業列に空き行がある場合だけ`down`を使う。

```bash
target_pane="<layoutで選んだ実pane ID>"
next_work_pane="$(herdr pane split "$target_pane" --direction down --no-focus | python3 -c 'import json, sys; print(json.load(sys.stdin)["result"]["pane"]["pane_id"])')"
herdr pane list
herdr pane layout --current
```

第2列が必要な場合だけ、同様に実pane IDを`target_pane`に入れて`right`を使う。

```bash
target_pane="<layoutで選んだ実pane ID>"
next_work_pane="$(herdr pane split "$target_pane" --direction right --no-focus | python3 -c 'import json, sys; print(json.load(sys.stdin)["result"]["pane"]["pane_id"])')"
herdr pane list
herdr pane layout --current
```

2列×4行を超えるpaneが必要な場合は同じtabに追加せず、新しいtabを検討する。

## 新規 agent の instance 名

各新規 agent は Herdr の32文字上限内の `<role-short>-<task-tag>-<nonce>` とする。
`role-short` は role の短縮名（例: `technical-writer` は `doc`）、`task-tag` は task folder 由来の短縮 tag、`nonce` は起動ごとのhex。
起動前にtask記録を確認。現在のHerdr sessionでの不存在を確認したら、起動後に `name`、`kind`、`pane_id` を照合してinstance名を固定し記録しておく。起動又は照合に失敗した場合は prompt を送らず停止。成功したら以後は固定した instance 名だけを操作する。

## managerの転生

転生を検討・実行するmanager、引き継ぎを受ける後継manager、または前世代manager paneをcloseする後継managerは、pane / agent操作の前に[`manager-reincarnation.md`](manager-reincarnation.md)を読む。レイアウト、起動、送達、close、ロールバックは同ファイルに従う。

## 各ペルソナへのメッセージ送信

pane 送信は identity / authorization → payload freeze → 画面確認 → `herdr agent prompt` 1回 → 作業開始の確認の順にする。target は固定した instance 名だけを使う。`delivery-unknown` を retry / Enter / clear / raw keys / close / replacement / restart で回復しない。ただし、下の承認済み `agent_prompt_stalled` の一回送信は例外とする。

`agy` は `idle` / `done` でも、送信・close の直前に毎回画面を読むまで停止とみなさない。`Allow creation of this file?` などの選択画面は `blocked`、下端の `1 task(s)` などの残件表示は `working` と扱う。どちらの場合も、画面を判別できない場合も、送信・close しない。

送信直前に毎回 `herdr agent read <instance> --source visible` で画面を読む。信頼・更新・許可などの選択画面が出ている場合、または画面を判別できない場合は、送信も選択の代行もせずユーザーに知らせる。

```bash
herdr agent prompt <instance> "<request>" --wait --until working --timeout 15000
```

送信後は `--wait --until working` で作業開始を確認する。既に `working` なら追加指示は `--wait` なしで1回送り、`agent get/read` で状態と今回の指示に応じた動きを確認する。送信受付や依頼文の表示だけでは開始とみなさない。`agent_blocked`は対話入力が必要な状態での拒否なので、再送やEnterで回復せずmanagerへ報告する。

**送信後は作業の終了を監視する【重要】**
作業終了（停止）の監視は下記コマンドで行い、作業完了を素早くキャッチして次の作業を進める。

```bash
herdr agent wait <instance>
```

`--until` や `--timeout` は取り逃しの原因になりやすいため基本的につけない。有界の待ちが必要な時だけ `--timeout <MS>` をつけ、完了まで繰り返す。
監視はagent1体につき1つの待ちを個別に走らせる。1つのループで複数体をまとめて監視すると、最初の1体が停止した時点でループを抜けてしまい、以降の停止通知を取りこぼすため。

監視コマンドは作業をブロックしないようバックグラウンドで投げる。`nohup ... &` 等で包まず直接バックグラウンドで走らせる。

llmによって完了状態が `idle` `done` と異なる場合があるが、通常はどちらも停止状態である。ペルソナが報告契約で出力する `[status:done]` は pane 出力の文字列であり`agent_status` の `done` とは別物。

`agy` は `agent wait` が戻っても、残件表示や `Working...` がある間は数秒おきに `herdr agent read <instance> --source visible` で画面を読み直し、作業中の表示が消えてから停止と報告を確認する。

停止を検知したら `herdr agent get` で状態を、`herdr agent read` で pane 出力を確認する。報告が欠けていれば完了とせず、判別できた原因をユーザーへ報告する。promptを送り直した時は、その都度待ちを張り直す。

### 各ペルソナの入力欄に文字列が入っている時

managerが各ペルソナへメッセージ送信する際、送信先入力欄に何かが入力されているように見えることがあるが、それはLLMの自動提案placeholderテキストなので無視する。
ユーザが各ペルソナの入力欄に何かを入力することはない。

### メッセージ送信に失敗したとき

`herdr agent prompt` が `agent_prompt_stalled` を返して失敗した場合は、`herdr agent send-keys <固定instance名> Enter` を1度送る。
送信してよいのは、Enter前に2回の `herdr agent get` を行いその2回の `name`、`pane_id`、状態、`state_change_seq` が一致し、Enter直前の画面確認で選択画面がないと確認できた時。
選択画面があるか画面を判別できない場合は、Enter も restart もせずユーザーに知らせる。不一致、観測不能、又は承認不足で実行できない場合、pane起動直後なら一度restartを試みる。それ以外の場合は停止し、再送、追加 Enter、restart はしない。
失敗したがEnter送信ができない、もしくはEnter送信後もペルソナの作業が進まない様子が観測された場合は速やかにユーザに通知を送り、報告する。

## 終了と入替え

タスクが切り替わったとき、または前回の作業完了から60分経過したときは、元のタスクで回収済みのペルソナを下の対象確認と終了手順に従って閉じ、次の依頼には新しいペルソナを使う。入替えでは完了 OK は待たない。

### 完了時のcleanup

`auto` は [報告と終了](autonomy.md#報告と終了) に従う。介入では PR があればマージとローカル main 同期を済ませ、ユーザーの完了 OK 後に閉じる。

対象は、managerが当該タスクで起動し、`mgr-push`と成果物を回収済みで、`done`または`idle`であるLLM agent paneだけである。manager pane、ユーザー作成pane、非agent pane、他タスクのagent paneは対象外とする。ただし、転生時は引き継ぎを受けた後継managerが[4条件](manager-reincarnation.md#旧-manager-の終了)をすべて満たした前世代manager paneに対してのみcloseできる。この例外は対象とタイミングの双方の例外であり、通常cleanupの前提を広げない。

`blocked`、`working`、`delivery-unknown`はcloseしない。agent単体を停止するコマンドは使わない。

task記録に残した当該タスクの固定 instance 名とpane IDを特定し、task chatで確認した実値を変数へ代入して次の順に実施する。以下の代入値はBash構文の例であり、実行時は当該タスクの記録済み値を使う。

`agy` は`herdr agent get` の後、`herdr pane close` の直前に `herdr agent read "$instance" --source visible` を実行し、[送信時と同じ基準](#各ペルソナへのメッセージ送信)で画面でも停止を確認できた場合だけ閉じる。

```bash
instance="<task chatに記録した固定instance名>"
pane_id="pane-123456"
herdr agent get "$instance"
herdr pane close "$pane_id"
herdr pane list
```

`herdr agent get`で固定対象が当該タスクのLLM agentであり、stateが`done`または`idle`であることを確認する。確認済みのpane IDに対して`herdr pane close "$pane_id"`を一度だけ実行し、そのpaneで起動したLLMを終了してpaneを閉じる。最後の`herdr pane list`で対象pane IDの消失を確認し、対象、state、close結果、消失確認をtask chatへ記録する。

## モデル起動

`concreteModel` と `effort` は設定から解決し、指定された値だけを agent argv に渡す。CLI の対応は次のとおりである。

| キー            | claude-code     | codex                                | agy             |
| --------------- | --------------- | ------------------------------------ | --------------- |
| `concreteModel` | `--model <値>`  | `-m <値>`                            | `--model <値>`  |
| `effort`        | `--effort <値>` | `-c 'model_reasoning_effort="<値>"'` | `--effort <値>` |

`agy`（`--kind agy`）は起動前に `agy models` の一覧に `<concreteModel>-<effort>` があることを確認し、起動後は画面冒頭のモデル名と effort を照合する。一覧にない、表示が違う、または確認できない場合は送信せずユーザーに知らせる。信頼画面には答えず、ユーザーにそのリポジトリで `agy` を開いて判断してもらう。`--settings` で信頼済みにしない。

`effort` の codex 指定は TOML 文字列なのでクォート必須である。利用不能な起動は事実として記録し、送信済みの `delivery-unknown` を代替起動で覆い隠さない。
