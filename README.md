## 📁 ① VSCode でプロジェクトフォルダを開く
```
code /Users/gota/docker/hamster_breeding_project
```
---
## 🔑 ② .env ファイルによる環境変数管理（秘匿性UP）

.envファイル（例）：
```
OPENAI_API_KEY=sk-XXX
PINECONE_API_KEY=pcsk_XXX
PINECONE_NAMESPACE=ns_20260208_1
```
- Pineconeに再書込みたい時は```PINECONE_NAMESPACE```の値を毎回変更すること。
    - その度に再インデックスし直す事で、バージョン管理するため。
- そしてFastAPIで読込みする際もそれに合わせること。
    - ```hamster_rag_server/.env```側の```PINECONE_NAMESPACE```の値も統一することで、更新されたバージョンを扱える仕様にした。

---
## 🧠 ③ 再インデックス運用方針（Jupyterなし・1コマンド実行）

推奨運用（これだけ覚えればOK）

1. Docker Image をビルド（変更があったときだけ）

```
docker build -t hamster-chunk-text .
```

- index_scenarios.py や requirements.txt を変えたら再ビルド
- 変えてなければ 毎回やる必要なし



2. 再インデックスを実行（★メインコマンド）

```
docker run --rm -it \
  --env-file .env \
  -v $(pwd)/senarios:/app/senarios \
  hamster-chunk-text \
  python /app/index_scenarios.py \
    --dir /app/senarios \
    --index hamster-embeddings \
    --namespace default
```
- このコマンドの意味
    - --rm
        - 実行後にコンテナを自動削除（ゴミが残らない）
	- --env-file .env
        - APIキーはローカル管理（安全）
	- -v $(pwd)/senarios:/app/senarios
        - シナリオだけをマウント（コードはImage側）
	- python index_scenarios.py
        - これが chunk_text.ipynb の完全な代替

📌 このコマンドを打つ＝再インデックス完了
---

### 結論（超重要）
```
- docker run --rm ... は「毎回実行する」前提のコマンド
- docker start は使わない
- 再インデックスは
```
👉 「一時コンテナを作って → 実行 → 自動で破棄」
という バッチ処理 として扱う

これは 設計として正しい & 忘れても安全 な運用。
---
### なぜ docker start を使わないのか？

docker start が向いているケース
- 常駐サーバー（Web / API / Jupyter）
- 「起動しっぱなし」に意味があるもの

### 今回の再インデックス処理は？
- 一度実行したら終わり
- 状態をコンテナに残す必要がない
- 毎回「最新のコード × 最新のテキスト」で再計算したい

👉 完全に「バッチ処理」

👉 docker run --rm が最適解

--- 
### ❌ やらない運用（過去のやり方）
- docker start -ai hamster-chunk-text
- Jupyterを起動
- Notebookを開いてセルをRun

👉 もう不要

👉 分析したいときだけ Notebook を使う

---

🧪 分析・デバッグしたい場合（任意）

どうしても分布を見たい・試行錯誤したいときだけ：
```
docker run --rm -it -p 8888:8888 \
  --env-file .env \
  -v $(pwd)/senarios:/app/senarios \
  hamster-chunk-text \
  jupyter lab --ip 0.0.0.0 --port 8888 --no-browser --allow-root
```
- これは 例外的な用途
- 日常運用では使わない

--- 
## 🧭 運用まとめ（忘れたらここだけ見る）
- 🔁 再インデックスしたい
    - docker run –rm … python index_scenarios.py
- 🛠 コードを変えた
    - docker build
- 📊 分析したい
    - Jupyter（任意）
- 🚫 docker start は使わない
--- 

### 補足：なぜこの方針が「将来の自分に優しい」か
- コンテナに状態が残らない
- 実行履歴に依存しない
- READMEを見れば即再現できる
- CI/CD にもそのまま載せられる

👉 「研究用」から「運用コード」へ昇格した構成

--- 
