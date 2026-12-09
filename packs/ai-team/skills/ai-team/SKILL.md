---
name: ai-team
description: AI 團隊研討會：多個 AI 角色（主持人、系統企劃、玩家、市場分析、主程式…）在聊天室輪流發言、互相回應與提問，由主持人每輪小結，最後產出討論結論或可行性判定。管理指令 check / room / start / stop / status。當用戶呼叫 /ai-team、說「開 AI 團隊 / 開研討會 / 讓 AI 角色討論 / 啟動 ai team」時觸發。
---

# ai-team — AI 團隊研討會

角色在聊天室被 @ 時，由 `agent_loop.py` 啟動一次 `claude -p`，帶入 `.agent/team/<角色>.md` 扮演該角色；平常只長輪詢，不耗 token。
規則（兩種模式、討論模式的發言規則、主持人流程）在 `.agent/team/README.md`；角色可依專案增刪改（seed 檔，歸專案所有）。

## 前置（一次性）

1. **聊天服務**要先跑著（例：`J:\Git\chat`，後端 `:3268`），並提供 bot token 驗證、`/api/mentions/wait` 長輪詢與 chat MCP（`apps/chat-mcp/dist/index.js`）。
2. **每個角色一個 bot 帳號**，帳號名稱 = 角色 id（`.agent/ai-team.json` 的 `roles`）。在聊天服務 repo 執行：
   `pnpm bot create --username <id> --display <中文名> --role <id> --out data/bot-tokens/<id>.token`
   bot 可跨專案共用；每個專案用自己的房間（`room`），執行器只處理自己房間的 @。
3. 設定 `.agent/ai-team.json`：`chat_base_url`、`chat_token_dir`、`chat_mcp_js`、`room`、`roles`、`host`（主持人）、`runs_dir`（議題資料夾的上層）。

## 指令

腳本：`python .agent/capabilities/skills/ai-team/team.py <指令>`（在專案根目錄執行）

| 用戶說 | 做什麼 |
|---|---|
| `/ai-team check` | 跑 `check`，把 ❌ 項目與修正方式告訴用戶 |
| `/ai-team room` | 跑 `room`：建立或找到房間、把角色 bot 加進去；提醒真人在網頁加入房間 |
| `/ai-team start`（可帶角色） | 先 `check`，通過後 `start`；Windows 每個角色開一個視窗 |
| `/ai-team stop` | 跑 `stop` |
| `/ai-team status` | 跑 `status` |
| `/ai-team`（不帶參數） | 依序 `check` → `room` → `start`，最後給用戶一則開題範例 |

## 開題範例（給用戶貼到聊天室）

```
@<host> 新議題，用討論模式。資料夾：<runs_dir>/<YYYYMMDD>-<英文短名>/。
參考資料：<檔案路徑>。要討論：① … ② … ③ …。參與者：<角色>…；<不參加的角色>這次不用參加。
```

- 評估模式（已有具體方案、要判斷做不做）：開題時寫「用評估模式」。
- 中途插話：不 @ 任何人 = 補充意見，下一位發言者會先回應；@主持人 = 改方向，本輪結束後生效；說「停」= 本輪結束後不再開新一輪。
- 參考資料（簡報、圖片）先放進議題資料夾或專案內，角色才讀得到；pptx 先擷取成 md。

## 注意

- 角色只寫自己的筆記與產出檔；不改設計定案、規格書、資料表、程式（寫在 `.agent/team/README.md`）。
- 每次發言是一個新的 Claude 程序，連貫性靠聊天紀錄、`discussion.md` 與 `notes/<角色>.md`。
- 狀態檔（cursor、含 token 的 MCP 設定、pids）在系統暫存資料夾 `ai-team/<專案名>/`，不進版控。
