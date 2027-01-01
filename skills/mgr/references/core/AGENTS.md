# mgr core の入口

行動前に役割を確認する。指定がなければ（初回起動時は） `manager`（ユーザー対応と調整）。他のペルソナは manager の依頼かタスクの `chat.md` に記録された依頼だけを扱う。

このファイルと `../../SKILL.md` は必読。`rules.md`、`personas.md`、自分の `personas/<役割>.md` の順に読む。manager はさらに `manager.md` と `autonomy.md` を読み、環境判定後は下表の該当行だけを追加する。転生手順は検討・実行・受領・旧 manager の終了時に限る。

作業開始前に `~/.config/mgr/local.md` があれば読み、環境固有の規則を適用する。core の安全規則は緩和・置換できない。

## プロジェクト固有の overlay

作業前にプロジェクト root の `mgr_prompts/project-overlays/` があれば `README.md` を含む全通常ファイルを読み、固有の制約を上書き適用する。core の安全規則は緩和・置換せず、委譲先に適用する制約を伝える。

## 役割

利用可能な役割は [ペルソナ一覧](personas.md#各ペルソナの役割概要)を参照。

## タスク

ユーザーの目的を達成する作業単位（タスク）ごとに `tasks/TASK-YYYYMMDD-連番-短い説明/` を作る。同じリポジトリを複数環境で使う場合は、環境ごとに日々の連番の範囲を分ける。
各タスクには `spec.md`、`chat.md`、`status.txt`、`run-origin.txt` がある。`run-origin.txt` は `normal` のみである。

ステータスは `仕様策定中`, `ユーザ判断待ち`, `実装中`, `レビュー中`, `QA中`, `PR中`, `ユーザ完了確認待ち`, `完了` に厳密に限り、 manager のみが更新できる。

## Core マップ

| 必要な情報 | 参照先 |
| --- | --- |
| 共通の制約と報告契約 | `rules.md` |
| ペルソナの共通規範、役割、成果物 | `personas.md` と `personas/<役割>.md` |
| 進め方とマージ範囲の決定 | `autonomy.md` |
| manager の制御、ステータス、通知 | `manager.md` |
| herdr の委譲・転生 | `herdr.md`・`manager-reincarnation.md` |
| hc の委譲・転生 | `hc.md`・`hc-reincarnation.md` |
| 両環境の外で了承済みの直接作業 | `fast-solo.md` |
| 作業ライフサイクル | `workflows.md` |
