# 協作動態（Collab）skill

協作動態回答三個問題：誰在做什麼、預計要做什麼、有沒有人撞車。

本目錄是 **collab skill 的母版**（AgentPacks `collab` pack；`SKILL.md` + `collab.py`）。
launcher「Agent 套件」安裝 collab pack 後放在專案的 `.agent/capabilities/skills/collab/`，
跟著 repo 走：**git pull 就能用，不需要每人安裝**。改動請改這裡、升 pack 版本，再到各專案更新。

## 指令

| 指令 | 作用 |
|---|---|
| `/collab start [要做什麼]` | 開啟；AI 依需求從 wiki 的功能清單挑出「模組/功能」宣告範圍，並告訴你其他人在做什麼 |
| `/collab end` | 結束，從頁面與衝突判定中移除 |
| `/collab status` | 只看現在誰在這個 repo 做什麼（不會開啟） |
| `/collab check [--feature 模組/功能] [路徑...]` | 查這些功能 / 檔有沒有人在改 |
| `/collab claim "標題" --feature 模組/功能` | 預告之後要做（還沒開始） |
| `/collab register` | 只把 repo 與功能清單登記到 TaskHub，讓網頁「預告」的 repo 選單與「選擇…」有資料（不開啟） |

忘了 `end` 也沒關係：`start` 會在背景起一個守護程序盯著 Claude，Claude 關掉就自動結束；
就算守護程序也沒了（例如電腦當機），伺服器 8 小時沒收到回報也會視為結束。

## 回報什麼：這次要做什麼，不是本機 git 狀態

- **範圍（scope）由 AI 宣告**：理解需求後執行 `collab.py features <關鍵詞>` 查詞表，再 `collab.py scope --summary "一句話" --feature 模組/功能`。
  HSLR 的詞表：功能 = `agent/state/features.json`（程式 wiki 與 wiki-game 共用同一套 key），模組 = `.agent/spec/modules.json`。
  工作延伸時 `scope --add` 追加；換一件事做就重新宣告。
- **檔案只記 Claude 這次實際改過的**，用 modules.json 的 `path_hints`（以及 `wiki-game/<模組key>/`、`wiki/主題-<模組>`）歸到模組。
  改到宣告範圍以外的模組時，hook 會提醒 AI 補宣告。本機長期未提交的改動不回報。
- **身分**：`git config user.name`（共用 token 也分得出人）+ 身份別（`/role`：程式 / 企劃…）。

## 衝突等級

| 等級 | 條件 | 處理 |
|---|---|---|
| 🔴 同檔 | 兩邊的 Claude 這次都改了同一個檔 | 改之前跳確認（每檔每 session 一次） |
| 🟠 同功能 | 宣告了同一個「模組/功能」 | 提醒「某人已經在修改中」＋對方身份與摘要；同時改不一定有問題，由人判斷 |
| 🟡 同模組 | 同模組、不同功能（或改到的檔落在同模組） | 輕提醒 |
| 📌 認領 | 範圍落在別人認領的功能 / 模組 | 提醒 |

「其他」「系統」這類泛用模組不判定同模組（大家都會碰）；同檔仍會比。
`COLLAB_ON_CONFLICT` 決定同檔時怎麼處理：`ask`（預設）/ `deny`（直接擋下）/ `warn`（只提醒 AI）。

## 運作方式

```
/collab start [需求]
  ├─ Claude 載入 skill → SKILL.md frontmatter 的 hook 掛上（只在這個 session）
  ├─ AI：collab.py features → 挑功能 → collab.py start --summary … --feature …
  └─ 背景守護 collab.py watch：每 15 秒看 Claude 還在不在；每 3 分鐘回報一次心跳
開啟期間（skill hook）：
  UserPromptSubmit  心跳；還沒宣告範圍時提醒 AI 一次；衝突有變化才提醒
  PreToolUse        改檔前：兩邊改同一個檔 → 跳確認
  PostToolUse       記下改過的檔；改到範圍外的模組 → 提醒 AI 補宣告；新出現的衝突 → 提醒
  Stop              心跳
/collab end 或 Claude 關閉（守護程序偵測）→ 結束：移除回報、結案本次認領
```

- **完全不碰使用者設定**：hook 寫在 skill 的 frontmatter，只有呼叫過 `/collab` 的 session 才會掛上；沒 `start`（或已 `end`）時 hook 立刻結束。
- **連線**：`<repo>/.claude/api.conf` 的 `WEPAGES_URL`、`WEPAGES_TOKEN`；可用環境變數 `COLLAB_URL`、`COLLAB_TOKEN` 覆蓋。
- **專案根目錄**：從目前目錄往上找到 git 根為止，第一個有 `.agent/` 或 `.claude/api.conf` 的目錄（monorepo 子專案也讀得到自己的設定與詞表）；
  子專案的 repo 身分是 remote 加上子目錄（例如 `github.com/x/prg/wepages`），不會跟同 repo 的其他子專案混在一起。
- 需要 Python 3.8+（指令用 `python`，與 `/role` 相同）。

## 放進其他專案

1. launcher「Agent 套件」勾選 **collab** 安裝（需 agent-env；`.agent/scripts/sync_agent_skills.py` 會產生 `.claude/skills/collab/` 入口，frontmatter 的 hook 一併帶過去）。
2. 確認專案有 `.claude/api.conf`（`WEPAGES_URL`、`WEPAGES_TOKEN`，由 taskhub 或 wepages pack 建立），且該伺服器提供 `/api/collab/*`。
3. 沒有 `.agent/spec/modules.json` 詞表的專案：範圍直接寫自訂模組名，檔案歸屬改用協作動態頁面的「模塊規則」。

## 隱私

開啟期間只回報 repo、分支、機器名、git user.name、身份別、AI 宣告的範圍與一句話摘要、這次 Claude 改過的檔案路徑。不回報 prompt，也不回報檔案內容。
伺服器連不上或發生任何錯誤時，hook 都會安靜放行。除錯時可設 `COLLAB_DEBUG=1`，錯誤訊息會印到 stderr。
