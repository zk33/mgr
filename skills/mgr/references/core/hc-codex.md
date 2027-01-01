# Codex

`adopt` の `outside` では `codex --no-daemon` を使う。

[背景の待機](hc.md#背景の待機)は末尾に `--wake` を付け、必要な待機を揃えてターンを終える。`[mgr-wake]` で該当分だけ回収し、その結果で続ける。

- 通常の受付は `mgr-hc directive wait --collect`、`--answers` 時は `mgr-hc directive wait --collect --answers` を1回。統括役の定型文では回収しない。
- 送信後は `mgr-hc read <ref>`。失敗なら `chat.md` の依頼と成果物を照合し、完了とせずユーザーに報告する。同じ担当の待機は張り直さない。成功して担当がまだ作業中なら同じ `turn_before` で張り直し、それ以外は[送信後の回収](hc.md#送信と回収)へ。
- `mgr-hc handoff wait` は `mgr-hc handoff status` で[転生](hc-reincarnation.md)の手順4へ。

受付の回収に失敗したら原因をユーザーに伝え、解消まで張り直さない。成功時は[通知の扱い](manager.md#通知とユーザー入力の分離)と[受付手順](hc.md#統括役との受付と回答)に従う。

- 受付結果は `wait --collect`（`--answers` を含む）の戻り値。`--wake` だけでは `recheck` は未受信。
- `none` なら何も報告せず待機に戻る。`stopped` なら受領処理も停止した待機の張り直しもせず、[今の作業に応じた受付](manager.md#統括役からの依頼)に従う。
- `wait --collect` は保存済みの有効な `unasked` を別件の PR 通知より先に返す。PR 通知は次の受付で扱う。

転生時、旧は受付中でも `done` と表示されるため表示で停止を判断しない。後継は受領確定後の `directive list` で自分の会話 ID を記録し、旧の ID を使わない。
