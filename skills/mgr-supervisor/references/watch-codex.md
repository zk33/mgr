# Codex

`wrong_home` では `codex --no-daemon` → `$mgr-supervisor`。`usage_settings` の `not_applicable` は正常。

待機は `watch --wake`。`[mgr-wake]` を受けたら `mgr-sup watch --collect` を1回実行し、登録のない停止で保存された2段目の知らせも回収する。失敗なら原因をユーザーに伝え、解消まで待機を張り直さない。`changes: []` なら何も報告せず待機に戻る。変更があれば進行の手順1へ。
