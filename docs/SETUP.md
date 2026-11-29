# Azure 側の事前準備（Portal 操作）

このデモをローカル（Codespaces）で実モデルにつないで動かすための準備です。料金が発生する操作は、すべてご自身で行ってください。
Portal の画面名やメニュー名は変わることがあります。見つからないときは、近い名前の項目を探してください。

## 1. Microsoft Foundry のリソースとプロジェクトを作る

1. [Azure Portal](https://portal.azure.com) の上部検索で「Microsoft Foundry」（または「Foundry」）を開き、**[作成]** を選びます。
2. 次の項目を入力します。
   - **サブスクリプション / リソースグループ**: 新しいリソースグループ（例: `rg-hitl-demo`）を作ると、後で片付けやすくなります。
   - **名前**: Foundry リソース名（例: `hitl-demo-foundry`）
   - **リージョン**: 使いたい mini 系モデルが提供されているリージョン（迷ったら Japan East か East US 2）
   - **既定のプロジェクト名**: 例 `hitl-demo`
3. **[確認と作成] → [作成]** を選び、作成が終わるのを待ちます。

## 2. モデルをデプロイする（両エージェントで共用する 1 つ）

1. 作成したリソースの **[Foundry ポータルに移動]**（[ai.azure.com](https://ai.azure.com)）から、プロジェクトを開きます。
2. **[モデル カタログ]**（または「モデル + エンドポイント」→「モデルのデプロイ」）を開きます。
3. トークン単価の安い **mini 系のモデル**（例: `gpt-5.4-mini`。使えるものはリージョンとサブスクリプションによって違います）を選び、**[デプロイ]** を押します。
   - **デプロイの種類**: **Global Standard**（または Standard）を選びます。従量課金なので、使っていない間は料金がかかりません。
     ※ 「プロビジョンド（PTU）」は、待っている間も時間単位で料金がかかるので選ばないでください。
   - **デプロイ名**: 例 `gpt-5.4-mini`。この名前を `.env` の `AZURE_AI_MODEL_DEPLOYMENT_NAME` に設定します。
4. nano 系はさらに安いですが、「推測せずに質問する」という指示や、ツールを続けて呼ぶ動きが不安定になりやすいため、このデモでは mini 系をおすすめします。

## 3. 自分のアカウントにロールを付ける

1. Azure Portal で Foundry リソース（またはプロジェクト）を開き、**[アクセス制御 (IAM)] → [追加] → [ロールの割り当ての追加]** を選びます。
2. ロールに **Foundry User**（旧名 Azure AI User） を選びます。
3. **アクセスの割り当て先** は「ユーザー、グループ、またはサービス プリンシパル」を選び、**メンバー** に自分のアカウントを追加して **[レビューと割り当て]** を押します。
4. ロールが反映されるまで、数分かかることがあります。

## 4. エンドポイントを取得して .env に設定する

1. Foundry ポータルでプロジェクトの **[概要]** を開き、**プロジェクトのエンドポイント**（`https://<アカウント>.services.ai.azure.com/api/projects/<プロジェクト>`）をコピーします。
2. Codespaces で `.env` を編集します。
   ```dotenv
   AZURE_AI_PROJECT_ENDPOINT=https://<アカウント>.services.ai.azure.com/api/projects/<プロジェクト>
   AZURE_AI_MODEL_DEPLOYMENT_NAME=gpt-5.4-mini
   BUDGET_LIMIT=100000
   ```
   キーは使いません。認証は `DefaultAzureCredential` が Azure CLI のログイン情報を使って行います。

## 5. Codespaces でサインインして起動する

```bash
az login --use-device-code          # 表示されたコードを https://microsoft.com/devicelogin で入力
az account set --subscription "<サブスクリプション名またはID>"   # 複数ある場合
make run
```

画面右上に「Foundry 接続設定あり」と出れば準備は完了です。README の (a)(b)(c) のシナリオを試してください。

### うまくいかないとき

| 症状 | 確認すること |
|---|---|
| `401` / `PermissionDenied` | 手順 3 のロールが付いているか、反映を待ったか。`az account show` で正しいテナントにログインしているか |
| `DeploymentNotFound` | `.env` のデプロイ名が、手順 2 のデプロイ名と同じか |
| 画面に「.env が未設定です」と出る | `.env` の `<...>` のプレースホルダーが残っていないか |

## 片付け

使い終わったら、Portal でリソースグループごと削除すると、課金されるものがすべて消えます。
