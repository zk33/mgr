# Claude Code

`wrong_home` では `claude` → `/mgr-supervisor`。登録後、`usage_settings` が `kept`（既存の別の statusLine を維持）か `failed`（設定失敗）なら、Claude の利用率が `unknown` になりうる理由を1回伝えて続ける。

待機直前、依頼・質問・本人の入力などの処理後は `status --after-work`（時間も判定）、待機から戻っただけなら `status`。`handoff.due: true` のときだけ[引き継ぎ](handoff.md)を始める。番号のない問いを出したターンは見送り、起動失敗・中断を含む失敗後は自動で繰り返さない。このタブで本人に頼まれたら失敗後も `due` にかかわらず交代する。

待機は `watch`。戻ったら進行の手順1へ。
