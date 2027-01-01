# 端末の互換性

## Antigravity CLI

任意の担当用 CLI として `agy` 1.6.4（Gemini Carbon、low、自動更新無効）を確認した。

- [hc 0.1.23](../skills/mgr/references/core/hc.md#モデル起動) では利用できる。`mgr-hc spawn` は `blocked` / `error` を検出すると、`agy` では5秒続いた時点で、`claude` と `codex` では直ちに rc=1 を返す。`handoff start` は `agy` 非対応。
- [旧 herdr 0.9.5](../skills/mgr/references/core/herdr.md) では送信・終了前の画面確認が条件。ファイル作成の許可待ちやバックグラウンド作業中でも `idle` / `done` と出ることがある。

## 旧 herdr 0.9.5

### 導入と更新

以下はユーザーが旧版を導入・更新する場合の手順。mgr は稼働中の server を自動更新・再起動しない。

1. [v0.9.5公式release](https://github.com/herdrdev/herdr/releases/tag/v0.9.5)からOS/CPUに対応する配布物を取得し、既存の導入方法に従ってPATH上のHerdrを置き換える。新規導入は[公式install案内](https://herdr.dev/docs/install/)を参照し、導入後の版を確認する。latestを取得する方法を使った場合も、対象の0.9.5になったことを確認する。
2. `herdr --version`で`0.9.5`を確認する。`herdr session list --json`で既存sessionを確認し、作業中のpaneがない時間に各sessionを再起動する。0.7.5のserverは新endpoint契約に対応しないため、一回限りの再起動が必要。server停止はpaneプロセスを終了するため、実行中の作業を先に保存・終了する（[公式再起動案内の実装](https://github.com/herdrdev/herdr/blob/v0.9.5/src/session.rs)）。
3. 対象名を指定して`herdr --session NAME server stop`、続けて`herdr --session NAME`をユーザーが実行する。全sessionで繰り返す。socket overrideを使う環境では同じoverrideを維持する。
4. `herdr --session NAME status server --json`の`running: true`、`version: "0.9.5"`、`compatible: true`、`endpoint_compatible: true`、`restart_needed: false`を確認する。

### CLI 契約

[委譲手順](../skills/mgr/references/core/herdr.md)と `mgr-herdr` が使う v0.9.5 の契約を示す。成功は原則 exit 0、API エラーは stderr の JSON と exit 1、CLI 引数不正は exit 2。通信や OS の失敗も非 0 として扱う。

| 使用元・コマンド引数 | stdoutと契約 | 公式根拠・対応 |
| --- | --- | --- |
| wrapper/core: `pane list` / `pane current` / `pane layout --current` | JSON envelope。currentは`result.pane.pane_id`。currentとlayout --currentはHERDR_PANE_IDの呼出し元を解決し、環境がなければfocusへfallback | [parser](https://github.com/herdrdev/herdr/blob/v0.9.5/src/cli/pane.rs)、[caller解決](https://github.com/herdrdev/herdr/blob/v0.9.5/src/cli/target.rs)。coreに自paneを誤認しない手順を追加 |
| core: `pane split ID --direction right\|down --no-focus` / `pane close ID` | JSON envelope。splitは`result.pane.pane_id`を返す。IDは明示する | [parser](https://github.com/herdrdev/herdr/blob/v0.9.5/src/cli/pane.rs)、[handler](https://github.com/herdrdev/herdr/blob/v0.9.5/src/app/api/panes.rs)。既存形式維持 |
| core: `agent start NAME --kind KIND --pane ID -- ARGS...` | JSON envelope。CLIは管理起動のreadyを待機し、name/terminal identityを確認する。default timeoutあり | [parser/ready待機](https://github.com/herdrdev/herdr/blob/v0.9.5/src/cli/agent.rs)。既存の起動後identity照合を維持 |
| core: `agent read NAME --source visible` / `agent get NAME` | `read` は pane の表示範囲のテキストだけを出力する。`get` は JSON の `result.agent` に識別情報と状態を返す | [出力処理](https://github.com/herdrdev/herdr/blob/v0.9.5/src/cli.rs#L86-L95)、[parser](https://github.com/herdrdev/herdr/blob/v0.9.5/src/cli/agent.rs)、[handler](https://github.com/herdrdev/herdr/blob/v0.9.5/src/app/api/agents.rs) |
| core: `agent prompt NAME TEXT --wait --until working --timeout MS` | JSON envelope。waitなしは送信受付、waitありは送信後のactivityを確認して指定状態を待つ。blockedは`agent_blocked`で拒否。stalledは`agent_prompt_stalled`として現存 | [parser](https://github.com/herdrdev/herdr/blob/v0.9.5/src/cli/agent.rs)、[入力拒否](https://github.com/herdrdev/herdr/blob/v0.9.5/src/app/api/agents.rs)、[wait/activity/error](https://github.com/herdrdev/herdr/blob/v0.9.5/src/api/wait.rs)。coreを更新、限定stalled手順維持 |
| core: `agent wait NAME [--timeout MS]` / `agent send-keys NAME Enter` | JSON envelope。wait既定はidle/blocked/doneを待つ。timeoutはms。send-keysはpane版と違いJSON応答 | [parser](https://github.com/herdrdev/herdr/blob/v0.9.5/src/cli/agent.rs)、[wait](https://github.com/herdrdev/herdr/blob/v0.9.5/src/api/wait.rs)。既存形式維持 |
| wrapper: `status server --json` | API envelopeでないcompact JSON、running/version/protocol/capabilities/compatibility等。serverなしもrunning=falseでexit 0 | [status parser/serializer](https://github.com/herdrdev/herdr/blob/v0.9.5/src/cli/status.rs)。wrapperのrunning確認を維持 |
| wrapper: `workspace focus ID` / `workspace create --cwd PATH --label LABEL --focus` | JSON envelope、wrapperはstdout破棄・終了コードを確認 | [parser](https://github.com/herdrdev/herdr/blob/v0.9.5/src/cli/workspace.rs)。引数変更不要 |
| wrapper: `--session NAME` / `session attach NAME` / `--handoff` / `server` / `session list --json` | attachは対話UI、serverはforeground daemonでJSON解析しない。session listは独自JSON（API envelopeでない） | [session実装](https://github.com/herdrdev/herdr/blob/v0.9.5/src/session.rs)、[公式CLI回帰テスト](https://github.com/herdrdev/herdr/blob/v0.9.5/tests/cli/sessions.rs)、[server CLI](https://github.com/herdrdev/herdr/blob/v0.9.5/src/cli/server.rs)。wrapperのPID lease・execと引数転送を維持 |

## hc とアプリ

設計時の確認版は hc / herdr-core 0.1.23、Herdr.app 0.1.21、Claude Code 2.1.358、codex-cli 0.179.0 と 0.180.0。ユーザーが `~/.config/herdr-app/settings.json` の他の設定を保って `"updates": "notify"` にすることを推奨する。

### mgr-hc が依存する契約

- 既定 core は全プロジェクトで共有する。画面にログインしている Mac（[判定方法](agent-operation.md#通知の処理)）で引数なしで起動し、`herdr-app ls` が rc=2 ならアプリを開いて最大15秒待つ。`HC_SESSION`、`HC_SOCKET`、`HERDR_APP_HOME` の指定時は開かない。
- `mgr-hc adopt` は `hc get` で親端末（`parent`）がなく live であることを確かめ、`ps -axo pid=,ppid=` で実行元が端末の `pid` の子孫かを調べる。別の主体が live なら、`foreground.pid` が端末の `pid` と一致し、`foreground.name` が sh、bash、zsh、fish のいずれかのときだけ引き取れる。
- `hc label` で `mgr.root`、`mgr.kind`、識別子 `mgr.space`、普通のタブでの名前 `mgr.name` を設定し、再照合してから主体記録を保存する。旧版で `mgr.space` がなければ `herdr.space` を識別子とする。
- `hc run --bg --no-parent` で親終了から独立させる。アプリはタブの移動時に `herdr.space` と `herdr.tab` を更新する。担当と後継には起動元の現在の `herdr.space` を写し、`herdr.tab` を `<識別子>.<端末名>` とする。中継は端末が1つで、タブ ID が `mgr-` で始まり `.<端末名>` で終わる場合だけ改名する。アプリへの反映には遅れがあり、space の再作成で表示名が戻る。起動ごとに同期し、再接続後は `mgr-hc sync` で確認する。
- `hc get` の address、created_ms、state、ラベルで対象を確認する。状態と turn は JSON から読む。送信前の画面確認を併用しても確認直後に承認画面へ変わる競合は残る。`hc send` の `started:true` と停止後の turn の進行を区別し、`hc wait` から戻るたびに再判定する。
- `mgr.name` がある端末は `user_tab` で終了を拒否する。画面ありの終了は対応する pane が1つのときだけ `herdr-app do pane.close` を1回行う。端末の finished と pane 消失の両方を確認してから `hc rm` し、not_found を確認する。
- `herdr-app` が無いか、rc=2 で自動起動の対象外なら画面なし。起動結果は name、ref、attach と CLI（tab_named なし）。sync・spawn・handoff start の tab_named は null。close は本人・状態確認後に `hc kill <address>` を1回だけ行い、10秒以内に finished を確認してから `hc rm` と not_found 確認を行う。pane_gone は null。未確認なら rc=3 で再実行しない。
- `${XDG_STATE_HOME:-~/.local/state}/mgr/` に採番用の `persona-number` と主体記録 `manager/<space id>.json` を保存する。転生の受領と主体変更は同じ書込みで確定する。

### 確認画面への答えが依存する契約

hc 0.1.23 での実行許可の観測。どちらも `status.state` は `blocked`、`status.kind` は `permission`。信頼画面も同じ値になり得る。

| 項目 | Claude Code 2.1.358 | codex-cli 0.180.0 |
| --- | --- | --- |
| 先頭 | 行頭が `─` の行が1本だけで、罫線だけの行ならそこから | 最初の `Would you like to run the following command?` から |
| 1回だけ許可（Enter 不要） | `❯ 1. Yes` に `1` | `› 1. Yes, proceed (y)` に `y` |
| 恒久的な許可の候補 | 2、3 | 2 |
| 最終行 | `tab to amend · esc to cancel` | `Press enter to confirm or esc to cancel` |
| 省略 | `cannot be shown in full …`、`more lines` | `[… 168 lines] ⌃a view all` |
| Esc | ターン全体を中断し `idle` | 同左。`turn` も増える |

同じ命令が続いても次の確認で `turn` と `status_ms` が変わった。幅の変更では変わらず、選択移動でも変わらない場合があるため、画面の文も照合する。`hc keys` は条件を指定できず、通常約0.05秒、人の入力直後は約3秒待ち、呼び出し側を終了しても取り消せない。3.5秒おいて再照合しても、その直後の画面の入れ替わりは防げない。

CLI・hc の更新時は隔離した環境で表の文言・キー・省略、同じ命令の連続確認、幅と選択の変更、本人が先に答えた場合、入力直後の待ちを再確認する。

### Codex の再開が依存する契約

Codex は、背景の待機コマンドが終わっても次のターンを始めない。そのため `--wake` 付きの待機と、Codex の manager への `mgr-sup wake` は、`codex queue --thread <会話の ID> --message <定型文>` で再開させる。hc 0.1.23、codex-cli 0.180.0、Claude Code 2.1.358 で確認した。`codex queue` の内部の API は experimental で、更新で変わりうる。

- 会話の ID には、Codex が実行するコマンドの環境変数 `CODEX_THREAD_ID` を使う。
- `--no-daemon` の画面が停止中なら、入力なしで新しいターンが始まる（送信から3.3〜8.4秒、4回）。入力欄の書きかけの文は残り、送信されない。
- 作業中に送った文は、そのターンの後に始まる。停止状態が見えないまま次のターンに移ることがあるので、開始は `hc get` の状態と turn の増加で判定する。
- Esc で中断した後は始まらない。送った文は残り、次のターンが終わった後に始まる。
- 許可画面の表示中（`status.state` は `blocked`、`status.kind` は `permission`）に送っても、画面と状態は変わらず、許可の回答にもならない。送った文は、ユーザーが許可し、そのターンが終わった後に始まる。
- `turn` は、ターンの終了時だけでなく、許可画面が出たときにも増える。そのため、作業中に送った後、同じターンで許可画面が出ると、許可した時点で、送った文が始まる前に開始と判定する。その後に中断すると、文が始まっていなくても `wake_failed` と通知は出ない。
- 端末を `hc kill` で終了しても、`--wake` 付きの待機のプロセスはすぐには消えない。待機が端末の終了を検出して自分で終わる（終了から3.4秒と6.0秒、各1回）。
- CLI の種類は `hc get` の `status.app` で判別する。値は Codex が `codex`、Claude Code が `claude-code` である。値が変わると CLI を判別できず、`mgr-sup adopt` は `unknown_cli` で拒否される。

### 登録のない停止の検知が依存する契約

[質問が登録されないまま止まったこと](supervisor.md#質問が登録されないまま止まったとき)は、manager が返答を終えたかどうかで判定する。

- `hc get` の `status.state` が `idle` か `done` なら、返答を終えたとみなす。Codex は、質問して止まると `done` になる（codex-cli 0.180.0、1回）。
- Claude Code は、背景の待機を残して返答を終えると `working` のままになる。そのため、`status.msg` の全体が `<数> shell still running` か `<数> shells still running` のときだけ、返答を終えたとみなす（単数形を Claude Code 2.1.358 で確認）。
- ほかの文は作業中とみなす。更新で文が変わると、受付中の Claude Code の停止を検知できなくなるが、作業中の manager を停止と誤ることはない。

### 統括役の自動交代が依存する契約

[統括役の交代](supervisor.md#統括役の交代)は、Claude Code が `statusLine` のコマンドに渡す JSON の `context_window.used_percentage` と、環境変数 `HC_TERMINAL_ID` で会話の長さを測る（Claude Code 2.1.358、hc 0.1.23 で確認）。読めなくなると、自動の交代はエラーを出さずに始まらなくなる。統括役が1回応答した後、`mgr-sup status` の `handoff.used_percent` が数値なら読めている。

### 更新手順

1. 作業の区切りで現在の版と候補版を記録し、上記の JSON、終了コード、ラベル、タブ操作と [モデル引数](../skills/mgr/references/core/hc.md#モデル起動) の変更を確認する。hc、Claude Code、Codex のどれを更新する場合も、`status.app` の値を確認する。hc か Codex を更新する場合は、[再開の契約](#codex-の再開が依存する契約)も確認する。hc、Claude Code、Codex のどれを更新する場合も、[停止の検知の契約](#登録のない停止の検知が依存する契約)を確認する。hc か Claude Code を更新する場合は、[自動交代の契約](#統括役の自動交代が依存する契約)も確認する。
2. `python3 -m unittest discover -s tools/tests` を実行する。次に専用 HOME、XDG ディレクトリ、HC_SESSION、HERDR_APP_HOME と偽エージェントで隔離した core とアプリを確認する。既定 core と別の ID で専用端末だけを操作できることを確認できなければ中止する。
3. 切替前にユーザーが更新設定を `notify` にし、専用の確認用リポジトリで実際の CLI を使い、起動、委譲、報告の回収、通知、終了を確認する。Codex では、待機の後に入力なしで再開すること、書きかけの文が残ること、作業中、許可画面の表示中、Esc の後の動作、端末の終了後に待機のプロセスが残らないことも確認する。不合格・未検証を残したまま切り替えない。同期前後は [更新と切り戻し](../README.md#更新と切り戻し)に従う。
