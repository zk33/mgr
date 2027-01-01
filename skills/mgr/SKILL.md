---
name: mgr
description: Start the mgr manager workflow in a git repository.
---

# mgr

mgr は manager と専門ペルソナでリポジトリ作業を調整する。成果に集中し、タスクを定義し、適切な作業を委譲して証拠を残し、安全に完了させる。

## 入口

最初に `references/core/AGENTS.md` を読み、同書の順に共通規範と自分の役割ファイルを読む。manager は起動時に `references/core/manager.md` と `references/core/autonomy.md` も読み、環境判定後は `AGENTS.md` の Core マップから該当行だけを読む。タスク、実装、レビュー、QA、PR、overlay は `references/core/workflows.md` に従う。転生手順は検討・実行・受領時に限る。

ペルソナ起動前に `references/persona-llm-map.yaml` を読む。設定なので編集しない。

TASKのテンプレートは skill 相対の `references/templates/tasks/` にある。
