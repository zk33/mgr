---
name: mgr
description: Start the mgr manager workflow in a git repository.
---

# mgr

mgr は manager と専門ペルソナを通じてリポジトリ作業を調整する。成果に集中して進めること。すなわち、タスクを定義し、適切な作業を委譲し、証拠を保持し、安全に完了させる。

## 入口

最初に `references/core/AGENTS.md` を読む。manager は起動時に `references/core/manager.md` と `references/core/autonomy.md` も読む。すべての参加者は `references/core/rules.md`、`references/core/personas.md`、および自身の役割に対応する `references/core/personas/<役割>.md` を読む。ペルソナを起動する前に `references/persona-llm-map.yaml` を読む。これは設定であり、編集するプロンプトではない。

manager は環境判定後、該当する行だけを読む。転生手順は検討・実行・受領時に限る。

| 主題                                    | ファイル                       |
| --------------------------------------- | ------------------------------ |
| herdr の委譲・転生 | `references/core/herdr.md`・`references/core/manager-reincarnation.md` |
| hc の委譲・転生 | `references/core/hc.md`・`references/core/hc-reincarnation.md` |
| 両環境の外で了承済みの直接作業             | `references/core/fast-solo.md` |
| タスク、実装、レビュー、QA、PR、overlay | `references/core/workflows.md` |

TASKのテンプレートは skill 相対の `references/templates/tasks/` にある。
