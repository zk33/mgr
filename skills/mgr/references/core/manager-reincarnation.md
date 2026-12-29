# セッション内のmanager転生

転生を実行するmanager、引き継ぎを受ける後継managerだけが読んでください。
通常起動では読んではいけません。

## 転生の意義と目的

多数のタスクをこなしてタスクが長時間になると、managerのコンテクストが膨大になって作業の品質が劣化する。定期的にmanagerを新しく立てて作業を引き継がせることでコンテクストがフレッシュな状態を維持する

## 転生を実施するタイミング

転生は、タスクのキリの良いタイミングで行う。

進行中のペルソナ作業がある場合は、作業がひと段落するところまで待ってからの転生でよい。

## 行うこと

転生は以下の手順を順に行う

### 1.引き継ぎ

自分に instance 名がなければ、引き継ぎ資料を書く前に `herdr agent rename <自分の pane ID> mgr-g1-<nonce>` で付ける。

[引き継ぎ](manager.md#引き継ぎ)の手順でタスクの引き継ぎドキュメントを作成する。

その際、引き継ぎドキュメントに以下を含める

- この引き継ぎが、転生を伴う引き継ぎであること
- 転生元managerのinstance名とpaneID
- 引き継いでの作業開始が無事できたら`manager-reincarnation.md`を読んで転生元managerをcloseする必要があること

### 2.新managerの起動

新managerを通常のペルソナ起動と同じ手順で起動する。

ただし、paneのレイアウトは通常と異なり、managerの転生時だけはmanager pane（一番左の列）を上下に分割する形で起動し、「managerが一番左の列」の状態を維持する

コマンド例：

```bash
old_pane_json="$(herdr pane current)"
old_pane_id="$(printf '%s' "$old_pane_json" | python3 -c 'import json,sys; print(json.load(sys.stdin)["result"]["pane"]["pane_id"])')"
old_kind="$(printf '%s' "$old_pane_json" | python3 -c 'import json,sys; print(json.load(sys.stdin)["result"]["pane"]["agent"])')"
old_cwd="$(printf '%s' "$old_pane_json" | python3 -c 'import json,sys; print(json.load(sys.stdin)["result"]["pane"]["cwd"])')"
herdr agent get "$old_pane_id"
herdr pane process-info --pane "$old_pane_id"
herdr pane list
herdr pane layout --current
new_pane_id="$(herdr pane split "$old_pane_id" --direction down --cwd "$old_cwd" --no-focus | python3 -c 'import json,sys; print(json.load(sys.stdin)["result"]["pane"]["pane_id"])')"
herdr pane list
herdr pane layout --current
```

新managerのinstance名は`mgr-g<世代番号>-<nonce>`とする。

### 3.新managerへの作業開始指示

新manager paneに「転生を伴う引き継ぎ」として /mgr（相手がcodexの場合は$mgr） スキルを使っての作業開始を依頼する。

メッセージ送信方法は通常のペルソナ依頼と同じ方法で。
メッセージはclaudeなら「/mgr 引き継いで作業開始。転生を伴う」、codexなら「$mgr 引き継いで作業開始。転生を伴う」
基本、それ以上の指示はせず、何か渡したい情報があるならHANDOFF.mdに書く。
承認やgoalなどHANDOFF.md経由では渡せない何かがある場合に限り追加指示が可能。

新managerから不明点の確認を行う場合があるので、旧managerは通常のタスク依頼と同様に新managerのpaneに対して監視を行う。

## 旧 manager の終了

旧managerからgoalを引き継いだ場合は旧managerに /goal clear を送信してgoalをクリアする。

引き継ぎ資料に疑問点や不足などがあった場合は、[mgr-push]出力を行い、旧managerに確認を依頼する。

後継は次の4条件をすべて確認してから、[終了手順](herdr.md#終了と入替え)で旧 manager の pane を閉じる。

1. 引き継ぎ資料に欠落がなく、後継が作業を始めている
2. 対象が自分自身でない
3. instance 名と pane ID が引き継ぎ記録と一致する
4. 状態が `idle` か `done` である

## 失敗時・問題発生時

手順の中で失敗や問題があった時はユーザに通知を送信する。
