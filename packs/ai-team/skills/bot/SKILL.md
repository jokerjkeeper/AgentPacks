---
name: bot
description: 管理 AI 團隊（ai-team）的角色：list 列出 .agent/team/ 的角色檔、create 寫新角色檔並提示在 chat 建 bot 帳號；加入／移出 channel 在 chat 網頁操作。當用戶呼叫 /bot（可帶 list、create 與角色 id），或說「新增一個 AI 角色 / 有哪些 AI 角色 / 加一個 bot 到研討會」時觸發。
---

# bot — AI 團隊的角色管理

角色 id = 角色檔名（`.agent/team/<id>.md`）= chat 的 bot 帳號名稱，只用小寫英數、`-`、`_`。
bot 的執行由 chat 內建執行器負責（見 `ai-team` skill），本 skill 只管專案端的角色檔。

| 用戶說 | 做什麼 |
|---|---|
| `/bot` 或 `/bot list` | 列出 `.agent/team/*.md`（README.md 除外）：id、角色檔標題、README 角色表裡的「看事情的角度」；角色表有、檔案沒有（或反過來）的也標出來 |
| `/bot create <id> [顯示名稱]` | 見下方「建立角色」 |
| `/bot add` / `/bot remove` | 不再由指令處理：告訴用戶在 chat 網頁的 channel 成員面板「加入 bot」或移出（移出即停止執行器） |

## 建立角色（`/bot create <id>`）

1. **角色檔**：`.agent/team/<id>.md` 不存在時，先問用戶這個角色的定位（一兩句即可：負責什麼、從什麼角度發言、評估模式要不要產出檔），
   再讀一個現有角色檔（例 `player.md`）照它的結構寫：身份與立場、討論時關心什麼、資料來源、評估模式的產出檔與格式。
   寫完給用戶看重點，確認後再往下。已存在就跳過。
2. **README 角色表**：在 `.agent/team/README.md` 的角色表補一列，主持人才知道有這個角色可點名。
3. **bot 帳號**：提示用戶在 chat 建立（目前在 chat repo 執行 `pnpm bot create <id>`，之後 chat 會提供網頁建 bot）。帳號已存在就跳過。
4. 提示用戶到 chat 網頁把 bot 加進 channel；已在 channel 裡的角色改了角色檔，要在網頁重啟該 bot 才生效。
