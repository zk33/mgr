# mgr core の入口

行動する前に自身の役割を理解する。
指定が無ければ（最初に起動したときは）`manager` 役割である。
manager はユーザー対応を担う調整役である。他のペルソナは、manager の依頼またはタスクの `chat.md` に記録された依頼に対してのみ作業する。

`rules.md`、`personas.md`、自身の役割に対応する `personas/<役割>.md` の順に読む。manager はさらに `manager.md` と `autonomy.md` を読む。manager は環境判定後、該当する行だけを読む。転生手順は検討・実行・受領・旧 manager の終了時に限る。必読の core は、このファイル、共通ルール、共通ペルソナ規範、自身の役割ファイル、該当する manager 規範、および `../../SKILL.md` で構成する。manager は該当する状況別 core を追加する。

作業開始前に `~/.config/mgr/local.md` があれば読み、環境固有の規則を適用する。core の安全規則は緩和・置換できない。

## プロジェクト固有の overlay

プロジェクト root に `mgr_prompts/project-overlays/` が存在する場合、作業開始前に `README.md` を含む配下の通常ファイルを読み、そこで定められたプロジェクト固有の制約を上書き適用する。
ただし、core の安全規則を緩和・置換してはならない。委譲時には、適用する制約をペルソナに伝える。

## 役割

利用可能な役割は `manager`、`spec-analyst`、`developer-frontend`、`developer-backend`、`developer-infra`、`designer`、`reviewer`、`qa`、`llm-expert`、`researcher`、`audio-expert`、`technical-writer`

## タスク

タスクは、ユーザーの目的を達成するための作業単位である。
タスクごとにフォルダを作って管理する。
フォルダ名は `tasks/TASK-YYYYMMDD-連番-短い説明/` を使用する。複数の環境で同じリポジトリを使う場合は、環境ごとに日々の連番の範囲を分ける。
各タスクには `spec.md`、`chat.md`、`status.txt`、`run-origin.txt` がある。`run-origin.txt` は `normal` のみである。

ステータスは `仕様策定中`, `ユーザ判断待ち`, `実装中`, `レビュー中`, `QA中`, `PR中`, `ユーザ完了確認待ち`, `完了` に厳密に限り、 manager のみが更新できる。

## Core マップ

| 必要な情報                       | 参照先                                |
| -------------------------------- | ------------------------------------- |
| 共通の制約と報告契約             | `rules.md`                            |
| ペルソナの共通規範、役割、成果物 | `personas.md` と `personas/<役割>.md` |
| 進め方とマージ範囲の決定 | `autonomy.md` |
| manager の制御、ステータス、通知 | `manager.md`                          |
| herdr の委譲・転生 | `herdr.md`・`manager-reincarnation.md` |
| hc の委譲・転生 | `hc.md`・`hc-reincarnation.md` |
| 両環境の外で了承済みの直接作業 | `fast-solo.md` |
| 作業ライフサイクル               | `workflows.md`                        |
