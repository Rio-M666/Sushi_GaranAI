# Sushi GaranAI

## CI/CD & 自動レビュー セットアップ

### 必要な GitHub Secrets

リポジトリの **Settings → Secrets and variables → Actions** で以下を設定してください：

| Secret 名 | 説明 |
|---|---|
| `DEEPSEEK_API_KEY` | DeepSeek API キー（AI レビュー用） |

`GITHUB_TOKEN` は GitHub が自動で提供するため不要です。

---

### ワークフロー一覧

| ワークフロー | トリガー | 説明 |
|---|---|---|
| `CI` | push / PR | テスト・リント自動実行 |
| `Claude AI Review` | PR open/update | Claude がコードレビューし PR を Approve/RequestChanges |
| `Auto Merge` | PR Approve 後 | 全チェック通過で自動 squash マージ |

---

### 自動マージの流れ

```
PR 作成
  ↓
CI (テスト・リント) ─── 失敗 → マージ不可
  ↓ 通過
Claude レビュー
  ├── REQUEST_CHANGES → マージ不可（修正して再 push）
  └── APPROVE ─────────────────────────────────────────┐
                                                        ↓
                                               Auto Merge (squash)
```

---

### GitHub リポジトリ側の設定

1. **Branch protection rule** を `main` に設定：
   - `Require a pull request before merging` ✅
   - `Require status checks to pass` → `CI` を追加 ✅
   - `Require approvals: 1` ✅
   - `Allow auto-merge` ✅ （Settings → General で有効化も必要）

2. **Settings → General → Pull Requests**：
   - `Allow auto-merge` を ON にする
