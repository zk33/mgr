# mgr

mgr は、macOS 上で Claude Code や Codex に GitHub の開発作業を分担させるスキルと補助コマンドです。仕様の相談から実装、レビュー、QA までを一人の窓口（manager）に頼みたい人向けです。個人用に作ったもので、動作やサポートは保証していません。文書とエージェントの規則は日本語です。

mgr coordinates Claude Code and Codex agents on macOS for planning, implementation, review and QA.<br>
It can push branches, open pull requests and merge them when authorized. Instructions and documentation are in Japanese.

**実装を頼むと、manager は作業ブランチで commit、push、PR 作成を行い、条件によってはマージまで行います。** 作業先の main に直接 push はしません（例外は、[統括役](#複数のリポジトリを任せる)を使う場合の管理用リポジトリだけです）。複数のエージェントが動くため、CLI の利用枠を多く消費します。自分でマージしたいときは、依頼に「PR で止めて」と明記してください。

## 必要なもの

macOS で次のツールを用意し、使うコマンドを `PATH` に通してください。mgr は依存ツールをインストールしません。

- [Git](https://git-scm.com/)、[Python 3](https://www.python.org/)（`python3`、テスト確認済みの版は 3.9.6 と 3.11.4）、[GitHub CLI](https://cli.github.com/)（`gh`）。作業先は `origin/main` がある GitHub リポジトリを使い、Git の作者情報と `gh auth login` による認証を済ませます。
- 既定のモデル設定では [Claude Code](https://code.claude.com/docs/ja/setup)（`claude`）と [Codex](https://developers.openai.com/codex/cli/)（`codex`）の両方を使います。使う CLI でログインしておきます。
- [hc（herdr-core）](https://github.com/herdrdev/herdr-core) または [旧 herdr](https://github.com/herdrdev/herdr) 0.9.5。hc を画面付きで使う場合は Herdr アプリと `herdr-app` も必要です。[対応版と更新手順](docs/herdr-compatibility.md)を確認してください。
- 任意で Antigravity CLI（`agy` 1.6.4）。[担当の設定](skills/mgr/references/persona-llm-map.yaml)で `model: agy` を選ぶ場合は、`concreteModel` と `effort` も指定します。hc 0.1.23 で利用でき、旧 herdr 0.9.5 では[画面の確認](docs/herdr-compatibility.md#antigravity-cli)が条件です。**既定の `auto` では、取り消せない操作でも確認なしで実行されることがあります。**
- 任意で [`alerter`](https://github.com/vjeantet/alerter)。macOS の通知から作業画面を開けます。

Codex の sandbox 内（`workspace-write` で確認）では `hc` が動かないため、`hc` で統括役、manager、担当に Codex を使うには、Codex を sandbox の外で実行する設定が必要です。**この設定では、Codex の操作は sandbox による制限を受けません。**

## 導入

### 1. mgr をインストールする

保管場所を決めて、ターミナルで次を実行します。**インストール先から clone へシンボリックリンクを張るため、clone を移動・削除すると動かなくなります。**

```sh
git clone https://github.com/zk33/mgr.git
cd mgr
skills/mgr/scripts/install.sh
tools/install-mgr.sh
export PATH="${MGR_INSTALL_DIR:-$HOME/.local/bin}:$PATH"
```

最初のスクリプトは `~/.claude/skills/` と `${CODEX_HOME:-$HOME/.codex}/skills/` に、スキル `mgr` と `mgr-supervisor` を登録します。次のスクリプトは `mgr-herdr`、`mgr-hc`、`mgr-sup`、`mgr-notify`、`mgr-init` を `~/.local/bin`（変更する場合は実行前に `MGR_INSTALL_DIR` を設定）に置きます。新しい端末でも使えるよう、必要なら最後の行をシェルの起動設定にも加えてください。

[担当ごとのモデル設定](skills/mgr/references/persona-llm-map.yaml)を確認し、使えない CLI やモデルは自分が使えるものに変更してください。`instances` 内の指定も対象です。

### 2. 作業先を初期化する

次のパスを実際の作業先に置き換え、mgr に作業を頼む Git リポジトリに移ります。

```sh
cd /path/to/project
mgr-init
```

`mgr-init` は作業先のルートに `mgr_prompts/project-overlays/README.md` を作ります。既存のファイルは上書きしません。ここにプロジェクト固有のルールを書けます。[ルールの適用範囲](docs/agent-operation.md#skill-とプロジェクト固有ルール)を確認してください。

### 記録と設定を手元だけに置く

依頼や判断を記録する `tasks/` と、設定を置く `mgr_prompts/` は、どちらも Git で管理しなくてかまいません。**公開リポジトリでは初回の依頼前に `/tasks/` を除外し、記録を公開しないでください。**

除外設定を共有するには、ルートの `.gitignore` に `/tasks/` と、必要なら `/mgr_prompts/` を追加します。
自分の環境だけで両方を除外するには、作業先で次を実行します。`mgr_prompts/` を共有する場合は、コマンドから `'/mgr_prompts/'` を外してください。

```sh
printf '\n%s\n' '/tasks/' '/mgr_prompts/' >> "$(git rev-parse --git-path info/exclude)"
```

`info/exclude` は同じ clone の全 worktree に効きます。別の clone では再度実行してください。追跡中のファイルは無視されません。手元だけの記録は別途バックアップしてください。Git に入れないルールは別の worktree や clone に引き継がれないので、必要な場所にも置いてください。進め方の設定は[自動と介入](#自動と介入)を参照してください。

## 起動と最初の依頼

1. Herdr アプリの普通のタブで、作業する Git リポジトリに移ります。
2. `claude` を起動し、`/mgr` に続けて依頼を入力します。Codex では `codex --no-daemon` を起動し、`$mgr` を使います。

```text
/mgr このリポジトリのテスト方法を調べて。調査だけで、コードの変更や PR 作成はしないで。
```

今のタブが manager になり、担当と後継のタブが同じ space に並びます。**space を閉じると、中の担当や後継も終了します。**

既存の manager を開くとき、アプリの外から始めるとき、専用の space で始めたいときは、作業先で `mgr-hc` を実行します。画面がなければ表示された `hc attach` で接続します。新しく開いたタブでは手順2に進みます。旧 herdr では `mgr-herdr` で開いた pane を使います。

前の作業を再開するには、`tasks/` のタスク名を添えて「TASK-YYYYMMDD-001 の続きを進めて」と伝えます。

## 自動と介入

自動では決められた範囲で manager が判断し、介入では節目ごとに確認を求めます。マージを任せる範囲は別に指定できます。どちらの進め方でも CLI の許可画面には自分で対応してください。

| 進め方 | 依頼の例 | マージ範囲の指定も設定もない場合 |
| --- | --- | --- |
| 自動（hc の既定） | 自動でログイン画面を追加して | manager が PR を報告。自分でマージして「マージした」と伝える |
| 介入（旧 herdr の既定） | 確認しながらログイン画面を追加して | 合格後に manager がマージ。main の同期後に成果を確認し、OK か差し戻しの理由を伝える |

「PR で止めて」なら介入でも自分でマージします。「マージまで」なら自動でも[条件](skills/mgr/references/core/autonomy.md)を満たすと manager がマージします。GitHub で `main` を保護し、レビュー承認を必須にすると、承認が揃うまで自動マージは止まります。[介入時の承認例](docs/agent-operation.md#介入用の合言葉)も参照してください。

リポジトリの既定を変えるには `mgr_prompts/settings.yaml` を `origin/main` に反映します。手元だけのファイルは使われません。次の例ではどちらの進め方でも自分でマージします。

```yaml
mode:
  hc: auto
  herdr: interactive
auto_scope: pr
```

### マージ範囲の設定

`auto_scope` には次の3つを指定できます。設定を変える PR は、内容を確認して自分でマージしてください。この PR を[統括役](#複数のリポジトリを任せる)の依頼で作った場合、manager はマージしないので、GitHub でマージします。

| 値 | 合格した PR の扱い |
| --- | --- |
| `pr` | manager が報告して止まり、自分でマージする |
| `merge` | manager がマージする。マージで本番 deploy が起きる場合や、起きるか分からない場合は、先に確認する |
| `merge_deploy` | manager がマージする。**マージに伴う本番 deploy と、それに含まれる migration も確認なしで進む** |

`merge_deploy` は設定でだけ指定でき、依頼文では指定できません。この値でも、別に行う release、データの削除、`mgr_prompts/` や `.github/` などを変える PR のマージは確認を求めます。プロジェクトに deploy を禁じる決まりがあれば、それに従います。

## 複数のリポジトリを任せる

統括役（`/mgr-supervisor`）に goal と優先順位を伝えると、次の作業を決めて各リポジトリの manager に依頼します。manager の質問の一部にも代わりに答えます。hc が必要です。統括役と manager は、それぞれ Claude Code と Codex のどちらでも動きます（Codex は 0.180.0 以降）。**同時に進める数や利用率に固定の上限はなく、CLI の利用枠を短時間で使い切ることがあります。**

goal を置く非公開の GitHub リポジトリを用意し、その clone を登録して始めます。

```sh
mgr-sup init /path/to/mgr-goals
```

`mgr-sup init` で登録した clone のフォルダをアプリの新しいタブで開き、`claude` を起動して `/mgr-supervisor` と入力します。Codex では `codex --no-daemon` を起動し、`$mgr-supervisor` と入力します。

統括役が起動する manager は、既定では統括役と同じ CLI です。変えるには[モデル設定](docs/supervisor.md#manager-の-cli-とモデル)の `manager` を編集します。

準備、任せる範囲、止め方は[統括役の使い方](docs/supervisor.md)を参照してください。

## 通知

Mac の画面にログインしていると、判断や完了確認の依頼が通知されます。`alerter` があれば「開く」で manager タブかエディタ（既定は Zed）に移れます。[通知の設定](docs/agent-operation.md#通知の処理)と[別のマシンからの中継](docs/agent-operation.md#通知の中継)を参照してください。

## 更新と切り戻し

1. 使っている環境で `hc ls --json` または `herdr session list --json` を確認し、各 manager の作業が区切りに達するまで待ちます。リンク先の変更は次の読み込みから反映されます。
2. mgr の clone で `git status --short --branch` を確認します。main にモデル設定などの変更があれば、`git stash push -u -m "mgr 更新前"` で未追跡ファイルも含めて退避し、`git stash list` で確認します。無視対象の `tasks/` などは別に保管してください。
3. main に未コミットの変更がないことを確認し、`git rev-parse HEAD` の結果を控えます。`git pull --ff-only`、`skills/mgr/scripts/install.sh`、`tools/install-mgr.sh` の順に実行します。
4. 今回退避した場合だけ、一覧で対象を確かめて `git stash apply 'stash@{0}'` で戻します。番号は対象に合わせてください。競合したら解消するまで作業を止めます。モデル設定を確認し、作業先で起動、委譲、通知を試します。復元と動作を確認してから、不要になった退避分だけを `git stash drop 'stash@{0}'` で外せます。

問題があれば作業を止め、変更がある場合は `git stash push -u -m "mgr 切り戻し前"` で別に退避します。`git switch --detach <更新前のSHA>` で控えた版に戻します。手順2で退避した場合だけ、`git stash list` で今回の「mgr 更新前」の番号を調べ、その番号で `git stash apply` を実行してください。退避を追加すると番号が変わります。修正版へ更新するときも変更を保全してから main に戻ります。

## 外し方

作業を終え、起動中のエージェントや定期的な中継を停止します。統括役を使っていた場合は、先に[やめ方](docs/supervisor.md#場所の変更とやめ方)の手順を済ませます。[導入](#導入)で作成したスキルのリンク4本とコマンド5本を `ls -l` で確認し、この clone を指すシンボリックリンクだけを `unlink` で外します。次の例は、導入時と同じ環境変数を使い、mgr の clone のルートで実行します。

```sh
for skill in mgr mgr-supervisor; do
  for link in "$HOME/.claude/skills/$skill" "${CODEX_HOME:-$HOME/.codex}/skills/$skill"; do
    if [ -L "$link" ] && [ "$(readlink "$link")" = "$PWD/skills/$skill" ]; then
      unlink "$link"
    fi
  done
done
for cmd in mgr-herdr mgr-hc mgr-sup mgr-notify mgr-init; do
  link="${MGR_INSTALL_DIR:-$HOME/.local/bin}/$cmd"
  if [ -L "$link" ] && [ "$(readlink "$link")" = "$PWD/tools/$cmd" ]; then
    unlink "$link"
  fi
done
```

作業先の `mgr_prompts/` と `tasks/`、mgr の状態を保存する `~/.local/state/mgr/` は残るので、必要な設定や記録を保管してください。導入時にシェルの起動設定に追加した `PATH` の行も残ります。

## 困ったとき

- [Herdr の起動オプション](docs/agent-operation.md#herdr-の起動オプション)で起動先を確認できます。
- コマンドが見つからない場合は、リンク先の clone と `PATH` を確認します。インストーラは既存の別のリンクやファイルを上書きしません。
- 担当が起動しない場合は、担当の CLI、ログイン状態、モデル設定を確認します。

### Herdr 外から始めた場合

Herdr 外ではチームを起動できないため、manager が単独で進めてよいか確認します。了承すると fast-solo モードで、通常の設計・実装・レビュー・QA の流れを省き、依頼した内容だけを優先して進めます。了承前に作業やタスクの起票は行いません。

チームで進めるには[起動と最初の依頼](#起動と最初の依頼)から始め直してください。

## ライセンス

[MIT](LICENSE)
