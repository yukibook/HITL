# HITL / フック / アクション 可視化デモ（出張手配）

Microsoft Foundry と Microsoft Agent Framework（Python）を使い、次の 3 つの動きを画面で確認するためのデモです。

- **Human in the Loop（HITL）**: 不明点の質問と、実行前の承認
- **フック**: ミドルウェアによる監査・ポリシー・事後処理
- **アクション**: ツール実行

業務処理（予約・申請）はすべてモックです。外部サービスへの連携はありません。

- 計画と経緯: [Issue #1](https://github.com/yukibook/HITL/issues/1)
- Azure 側の準備: [docs/SETUP.md](docs/SETUP.md)
- Azure へのデプロイ: [docs/DEPLOY.md](docs/DEPLOY.md)

## 構成

```mermaid
flowchart LR
  User([利用者 / ブラウザ])
  subgraph APP["FastAPI（Codespaces または Azure Container Apps）"]
    UI["static/ 画面<br/>左:チャット・質問・承認 / 右:タイムライン"]
    API["server.py<br/>Basic認証 / SSE / POST /api/respond"]
    subgraph WF["Workflow（WorkflowBuilder + FileCheckpointStorage）"]
      ORC["OrchestratorExecutor<br/>orchestrator: 条件整理→作業指示→結果報告"]
      TRV["TravelAgentExecutor<br/>travel_agent: 不足情報は推測せず ask_human"]
    end
    subgraph MW["ミドルウェア（フック）"]
      AMW["Agent MW: 開始/終了ログ"]
      FMW["Function MW: ①監査+PIIマスク ②予算ポリシー ③事後通知"]
    end
    subgraph TOOLS["ツール（モック）"]
      SF["search_flights<br/>承認不要"]
      SH["search_hotels<br/>承認不要"]
      AH["ask_human<br/>HITL:質問"]
      BT["book_trip<br/>承認必須"]
      ST["submit_travel_request<br/>承認必須"]
    end
  end
  FILES[("checkpoints/<br/>（Azure では Azure Files）")]
  MODEL["Microsoft Foundry<br/>mini 系モデル 1 デプロイ（両エージェント共用）"]

  User <--> UI <--> API
  API -- "run / responses / checkpoint_id" --> WF
  WF -- "request_info（質問・承認待ち）" --> API
  ORC -- "TravelTask" --> TRV -- "TravelResult" --> ORC
  ORC & TRV -. "推論（DefaultAzureCredential）" .-> MODEL
  AMW -. 包む .- ORC & TRV
  TRV --> FMW --> SF & SH & AH & BT & ST
  WF <-- "一時停止時に保存/復元" --> FILES
  MW -. "AGENT/TOOL/HOOK/HITL イベント" .-> API
```

| 要素 | 役割 | HITL / フック |
|---|---|---|
| orchestrator | 依頼を整理し、出張手配担当へ作業を指示する。結果を利用者に報告する | Agent MW: 開始/終了 |
| travel_agent | 検索・予約・申請を行う | Agent MW: 開始/終了 |
| search_flights / search_hotels | 固定データから検索する | 監査ログ |
| ask_human | 不足している情報を利用者に質問する | HITL 質問 → 回答で再開 |
| book_trip | 予約を確定する | HITL 承認 → 予算ポリシー（上限超過でブロック）→ 事後通知 |
| submit_travel_request | 出張申請を登録する | HITL 承認 → 監査ログ |
| Workflow + チェックポイント | 一時停止・放置・再起動後の再開を担う | 保留一覧に経過時間を表示 |

### 設計メモ（2026-11 時点の公式ドキュメントとパッケージで確認）

- パッケージは `agent-framework-core==1.26.0` と `agent-framework-foundry==1.16.2` です。クライアントは `agent_framework.foundry.FoundryChatClient` を使います。
- `agent.as_tool()` は使っていません。この方式では、サブエージェントの承認要求が呼び出し元のエージェントに伝わらず、エラーになるためです（ライブラリにも「対話的な承認には Workflow を使う」と書かれています）。代わりに、2 つのエージェントを Workflow でつなぎ、承認や質問のたびに `request_info` で Workflow 全体を一時停止します。
- `ask_human` は `approval_mode="always_require"` を付けたツールです。一時停止したあと、利用者の回答を `session.state` に入れてから承認し、`ask_human` 本体がその回答をそのまま返します。
- フレームワークの却下応答には、理由を入れる欄がありません。そのため、却下応答と同じメッセージに「却下理由: …」というテキストを添えて、エージェントに再計画させます。
- 予算ポリシーは、利用者が承認した**後**、ツールを実行する**直前**に働きます。承認画面に見積額と「ブロックされます」という警告は出ますが、実際に止めるのはフックです。

## 起動手順（Codespaces）

1. このリポジトリで Codespace を作成します。`make setup` が自動で実行されます。
2. [docs/SETUP.md](docs/SETUP.md) の手順で、Foundry プロジェクトとモデルデプロイを用意します。
3. ターミナルで次を実行します。
   ```bash
   az login --use-device-code
   # .env を編集: AZURE_AI_PROJECT_ENDPOINT / AZURE_AI_MODEL_DEPLOYMENT_NAME
   make run
   ```
4. 転送されたポート 8000 をブラウザで開きます。

| コマンド | 内容 |
|---|---|
| `make setup` | `.venv` を作成して依存パッケージを入れ、`.env` がなければ `.env.example` からコピーします |
| `make run` | サーバーを起動します（http://localhost:8000） |
| `make test` | モデルを使わないテストを実行します（フック・承認・却下・チェックポイント再開・API・認証） |

## 動作確認シナリオ

画面は 3 列です。左は「＋ 新しいチャット」とチャット履歴、中央はチャット、右はそのチャットのイベントタイムラインです。
入力欄の下にある「サンプル指示」ボタンを押すと、例文が入ります。

- **チャットごとに会話が続きます**: 同じチャットで続けて送ると、前のやり取りを踏まえて処理します（例: 予約後に「やっぱりホテルを変えて」）。別の依頼は「新しいチャット」で始めます。チャット同士で文脈は混ざりません。
- **履歴が残ります**: チャット一覧、チャットの内容、タイムラインはチェックポイントと同じ場所（`checkpoints/<チャットID>/`、Azure では Azure Files）に保存されます。サーバーを再起動しても、0 台に縮んだあとでも表示されます。
- HITL 待ちのチャットでは、新しい発言を受け付けません。保留中の要求に回答・承認すると、続きを実行します。
- 会話の文脈そのものは、Foundry（Responses API）側に保存されます。サーバーはその参照 ID を `sessions.json` に持つだけです。Foundry 側の保存期間（目安 30 日）を過ぎたチャットは、続きを送っても前の文脈を引き継げないことがあります。

| シナリオ | 期待される流れ（右側のタイムライン） |
|---|---|
| **(a) 情報不足** | AGENT orchestrator 開始/終了 → 作業指示（不明項目つき）→ AGENT travel_agent 開始 → **HITL ask_human: 質問（一時停止）** → 画面に質問と入力欄が出る → 回答すると **HITL 回答** → 検索の TOOL → そのまま (b) の承認フローに進む |
| **(b) 条件が揃った指示** | TOOL search_flights / search_hotels → **HITL book_trip: 承認待ち**（引数・見積額 43,600 円）→ 承認すると HOOK ポリシーチェック: OK → TOOL book_trip → HOOK 監査ログ・**事後フック: 通知（モック）** → **HITL submit_travel_request: 承認待ち** → 承認 → 報告がチャットに届く。却下して理由（例: 「ホテルは別のにして」）を入れると、エージェントがその理由を踏まえて再計画する |
| **(c) 予算超過** | 最高級ホテル・ビジネス席で **見積額 232,000 円**（上限 100,000 円）。承認画面に警告が出る → 承認すると **HOOK ポリシーチェック: ブロック**（赤）。ツールは実行されず、理由がエージェントに返る → エージェントが安いプランで再提案するか、ask_human で相談する |
| **放置** | 承認待ちや質問待ちのまま放置する → カードの「待機 ○分○秒」が増え続ける（タイムアウトなし）。この間、モデルは呼ばれない。サーバーを止めて（Ctrl+C）から `make run` で起動し直すと、SYSTEM「再起動: チェックポイントから復元」が出て、保留一覧に同じ要求が経過時間つきで戻る → 承認や回答をすると続きから実行する |

> モデルの応答には揺らぎがあるため、ツールを呼ぶ順番や質問の文面は毎回同じとは限りません。
> モックの PII（`taro.yamada@example.com` など）は、タイムライン上で `t***@example.com` / `***-****-5678` のようにマスクされて表示されます。

## 料金について（放置したとき）

- HITL を待っている間は**モデルを呼ばないので、トークン料金はかかりません**（従量課金のデプロイの場合）。PTU（プロビジョンド）デプロイの場合は、待っている間も時間単位で料金がかかります。
- 再開するときは、会話の続きの分だけトークン料金がかかります。
- Codespaces は起動している間、料金がかかります。既定では操作がないまま 30 分たつと停止します。チェックポイントはファイルに残るので、Codespace を開き直して `make run` すれば再開できます。
- Azure Container Apps に置いた場合の 24 時間放置の見積もり（約 27 円/日）は [docs/DEPLOY.md](docs/DEPLOY.md#料金の目安24-時間放置) にあります。

## ディレクトリ

```
src/config.py        .env の読込
src/events.py        タイムライン用のイベントバス（SSE）
src/tools.py         ツール（モック）
src/hooks.py         フック（監査 / PII マスク / 予算ポリシー / 事後通知 / エージェント開始・終了）
src/subagent.py      出張手配担当エージェント
src/orchestrator.py  オーケストレーター
src/workflow.py      Workflow（Executor・HITL 要求/応答・チェックポイント）
src/server.py        FastAPI（/api/chats, /api/chats/{id}/messages, /api/chats/{id}/events, /api/respond, /api/state, /api/events, Basic 認証）
static/              画面（HTML/CSS/JS、ビルド工程なし）
tests/               モデル不要のテスト（台本どおりに応答するフェイクのチャットクライアントを使用）
```
