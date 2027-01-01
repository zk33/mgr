# 同じ space での manager 転生

転生を検討・実行する旧 manager と後継だけが読む。起動・送達と終了操作は [hc.md](hc.md) に従う。

**作業主体は主体記録の `manager_ref` である**。受領が確定するまで主体は旧のままだが、申し出中は双方ともタスクの作業を止める。受領後は後継が作業する。どちらも、迷ったら `mgr-hc handoff status` で確かめる。確かめられなければ、双方とも作業を進めずユーザーへ報告する。

1. [統括役の受付対象](manager.md#統括役からの依頼)なら旧は `--answers` を含め先に `mgr-hc directive stop` で停止を確認し、進行中の依頼 ID（質問中・PR 待ちを含む）と受け取り済みで未実行の回答の質問 ID も引き継ぐ。受付中でも Codex は `done` と表示されるため、表示で停止を判断しない。旧が[担当の終了確認](manager.md#担当の終了確認)を済ませ、`tasks/HANDOFF.md` を書く。[通常の引き継ぎ](manager.md#引き継ぎ) の内容と、転生を伴うことと受領後の旧端末の扱い（普通のタブはユーザーに任せる）に加え、旧の名前と ref、引き継ぐ goal、残った全ペルソナの一覧を含める。一覧の項目は、名前、ref、`chat.md` の依頼 ID、送達の状態（未送信 / 待機中 / 送達不明 / 回収済み）、`turn_before`。
   旧の ref は `mgr-hc handoff status` の `manager_ref`、名前は `mgr-hc sync` の同じ ref から得る。前回の試行と区別できるよう、起動前の `successor_ref` も控える。
2. 旧が後継を起動する。後継は旧と同じ space に1タブで開き、上下分割はしない。
   - `mgr-hc handoff start --cwd <旧の cwd> -- claude <モデル引数> '/mgr 引き継いで作業開始。転生を伴う'`
   - `mgr-hc handoff start --cwd <旧の cwd> -- codex --no-daemon -c check_for_update_on_startup=false <モデル引数> '$mgr 引き継いで作業開始。転生を伴う'`
   - `start` は最大540秒かかる。前面で実行し、終わるまで待つ。Claude Code では Bash の `timeout` に 600000 を指定し、バックグラウンドにしない。Codex では、同じ実行の終了まで待つ。途中で打ち切らない。540秒はユーザーに知らせるまでの時間で、過ぎても後継は受領できる。
3. 後継は `mgr-hc adopt` を実行せず、`tasks/HANDOFF.md` と参照先を読み、旧の ref と今回の申し出を照合する。一覧を含む資料が揃っていれば `mgr-hc handoff accept`、足りなければ `mgr-hc handoff reject --reason "<不足点>"` を実行する。`you_are_manager` が true なら、`mgr-hc sync` で自分のタブを確かめ、自分の名前と引き継いだことをユーザーに1行で伝えて作業を始める。false なら作業せずに停止する。応答が得られなければ `mgr-hc handoff status` で確かめる。
4. 旧は `start` の結果に従う。`start` が途中で切れた、または rc=3 の場合は、`mgr-hc handoff status` の結果に従う。その結果も得られなければ、作業を進めずユーザーへ報告する。**`offered` の間、旧は作業を再開しない。** 取り消すのは、後継が終了したとき（ツールが行う）と、ユーザーが取り消しを選んだときだけである。
   - `you_are_manager` が false: 引き継ぎは成立している。自分の待機をすべて止め、「引き継ぎました。以後は `<successor_name>` に話しかけてください。見つからなければ、このリポジトリで `mgr-hc` を実行すると開きます」とだけ伝えて応答を終える。以後は入力があっても同じ案内だけをする。`mgr-hc sync` は使えないので実行しない。タブの確認は後継が行う。
   - true で、`accepted`、または `successor_ref` が前回の試行と同じ `rejected` / `cancelled`: 前回の記録が残っている（今回の試行は始まっていない）。`none` と同じに扱う。
   - true で `rejected`: 旧が作業を続ける。資料を直して手順2からやり直す。
   - true で `cancelled`: 旧が作業を続ける。ユーザーが選んだ取り消しでなければ、ユーザーへ通知する。
   - true で `none`: 後継へ申し出る前に失敗した。旧が作業を続け、ユーザーへ通知する。残った端末は受領できない。
   - true で `offered`: 下の「決着していないとき」に進む。

   旧が続ける場合、今回起動して残った後継端末は `mgr-hc sync` の一覧で ref を確かめて `mgr-hc close <後継の ref>` で閉じ、閉じられなければユーザーに頼む。作業の再開時は、ペルソナの状態を取り直し、申し出中に戻っていた待機の回収から始める。

   **決着していないとき**（`offered`）:

   1. `cause` が `blocked` / `error` なら540秒を待たず、直ちに知らせる。[通知規定](manager.md#通知の送信重要) に従い `confirmation` を1回送り、後継の名前と、次のどちらかを伝える。後継のタブは [対応依頼](hc.md#対応依頼と通知) に従って案内する。
      - `timeout`、`pending`、または理由が分からない: 「引き継ぎがまだ終わっていません。待つ場合は何もしなくて構いません。取り消す場合は『取り消し』と言ってください。」
      - `blocked` / `error`: 「後継の `<successor_name>` が確認画面またはエラーで止まっています。タブを開いて対応してください。引き継ぎをやめる場合は『取り消し』と言ってください。」旧は代理応答しない。
   2. [背景の待機](hc.md#背景の待機) に従い `mgr-hc handoff wait` を1つ走らせ、時間制限なしで決着を待つ。待つ間は、ペルソナの待機が戻っても回収や送信をせず、別の依頼を受けたら、引き継ぎの完了か取り消しが先に要ると答える。
   3. `wait` が戻ったら、手順4の分岐に従う（rc=3 や途中で切れた場合に `status` を見るのも同じ）。待機中断後の `status` でまだ `offered` なら、通知は繰り返さず `wait` をやり直す。`wait` が `cause` を付けて `offered` のまま戻るのは、新たに `blocked` / `error` になったときなので、1から繰り返す。
   4. ユーザーが取り消しを選んだら `mgr-hc handoff cancel` を実行し、手順4と同じく中断や rc=3 では `mgr-hc handoff status` で確かめる。`you_are_manager` が true で `cancelled` と確かめてから作業を再開する。先に受領されていれば `you_are_manager` が false になるので、引き継ぎ成立として扱う。
5. 受領確定後、後継は [directive list と受付](manager.md#統括役からの依頼) の手順で `tasks/HANDOFF.md` の依頼 ID と照合して引き継ぐ。Codex の後継はこの `directive list` で自分の会話 ID を記録し、旧の ID を使わない。引き継ぎにない回答も含め、別の作業や待機の前に[未受領の回答と `carry_over`](hc.md#回答の受け取り)を処理する。受付と担当の待機は後継自身の CLI で [背景の待機](hc.md#背景の待機) に従う。`待機中` は `mgr-hc wait <ref> --after <turn_before>` を張る。既に停止していればすぐ戻る。`送達不明` には何もせずユーザーへ報告する。`未送信` は [送信と回収](hc.md#送信と回収) の手順で送る。`回収済み` は待たない。

## 旧 manager の終了

後継は `mgr-hc wait <旧の ref> --timeout 600` で旧の停止を待ち、次の4条件を満たせば `mgr-hc close <旧の ref>` を実行する。

1. 引き継ぎ資料に欠落がなく、`handoff` が `accepted` で、自分が `manager_ref` である
2. 対象が自分自身でない
3. address と `created_ms` が記録と一致する
4. 状態が `idle` か `done` である

旧が普通のタブなら、`close` は `cause: user_tab` で拒否される。再試行せず、閉じるか使い続けるかはユーザーに任せる。

それ以外で旧が停止しない、または close できない場合は、後継が作業を続け、旧のタブを閉じるようユーザーに頼む。goal が残って止まらない場合は、旧のタブで `/goal clear` を実行するよう頼む（goal が残るときの挙動は未確認）。後継からコマンドを送らない。
