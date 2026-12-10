---
name: ai-team
description: AI 團隊研討會：多個 AI 角色（主持人、系統企劃、玩家、市場分析、主程式…）在聊天室輪流發言、互相回應與提問，由主持人每輪小結，最後產出討論結論或可行性判定。管理指令 check / room / start / stop / status。當用戶呼叫 /ai-team、說「開 AI 團隊 / 開研討會 / 讓 AI 角色討論 / 啟動 ai team」時觸發。增刪角色 bot 用 /bot。
---

# ai-team — AI 團隊研討會

每個角色一個**長駐**的 Claude Code 程序（`agent_loop.py`，stream-json 模式），帶入 `.agent/team/<角色>.md` 扮演該角色。
平常只長輪詢聊天服務、不耗 token；被 @ 時執行器先把房間新訊息抓好貼給它，角色接著上一輪的記憶發言。
規則（兩種模式、討論模式的發言規則、主持人流程）在 `.agent/team/README.md`；角色可依專案增刪改（seed 檔，歸專案所有）。

## 前置（一次性）

1. **聊天服務**要先跑著（例：`J:\Git\chat`，後端 `:3268`）。
2. **每個角色一個 bot 帳號**，帳號名稱 = 角色 id。缺的用 `/bot create <id>` 建（會呼叫聊天服務 repo 的 `pnpm bot create`）。
   bot 可跨專案共用；每個專案用自己的房間（`room`），執行器只處理自己房間的 @。
3. `.agent/ai-team.json`：`chat_base_url`、`chat_token_dir`、`chat_mcp_js`、`room`、`roles`、`host`（主持人）、`runs_dir`；
   選填 `model`（全部角色，例 `sonnet`，空白 = claude 預設）、`models`（個別角色，例 `{"player": "haiku"}`）、
   `terminal`（`auto`／`wt`／`console`／`background`）、`debounce_seconds`（預設 3）、`context_messages`（預設 40）、
   `session_turns`（一個 session 最多幾輪，預設 30，超過換新 session）、`chat_repo`（聊天服務 repo；預設從 token 目錄推回）。

## 指令

腳本：`python .agent/capabilities/skills/ai-team/team.py <指令>`（在專案根目錄執行）

| 用戶說 | 做什麼 |
|---|---|
| `/ai-team check` | 跑 `check`，把 ❌ 項目與修正方式告訴用戶 |
| `/ai-team room`（可帶角色） | 跑 `room [--roles …]`：建立或找到房間、把角色 bot 加進去（主持人一定在）；提醒真人在網頁加入房間 |
| `/ai-team start`（可帶角色） | 先 `check`，通過後 `start [--roles …]` |
| `/ai-team stop`（可帶角色） | 跑 `stop [--roles …]`；正在發言的會先講完再停（最多等 40 秒） |
| `/ai-team status` | 跑 `status`：每個角色有沒有角色檔、token、在不在房間、執行中 |
| `/ai-team`（不帶參數） | 依序 `check` → `room` → `start`，最後給用戶一則開題範例 |

用戶只想讓部分角色參加時，`room` 與 `start` 都帶 `--roles`（例：這次不要主程式）。

## 視窗

- Windows 有 Windows Terminal（`wt`）時，`start` 開一個名為 `ai-team-<專案名>` 的視窗，分割成「控制台」＋每個角色一格，
  每格即時顯示該角色收到誰的 @、讀了哪些檔、發了什麼、花幾秒與累計費用。
- **控制台**（`team.py watch`）每 10 秒看房間成員：有角色檔的 bot 被加進房間（例如在聊天網頁拉進來、或 `/bot add`）就自動開它的窗格；
  bot 被移出房間就停掉它。
- 沒有 `wt` 時每個角色一個主控台視窗；非 Windows 背景執行，log 在狀態目錄 `<角色>.log`。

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
- 角色記憶留在各自的 session（狀態目錄 `<角色>.session`）；重啟執行器會接回。要讓角色忘掉前文重新開始，刪掉該檔再啟動。
- 改了角色檔（`.agent/team/<角色>.md`）要重啟該角色才生效：`stop --roles <角色>` 再 `start --roles <角色>`。
- 狀態檔（cursor、session、含 token 的 MCP 設定、pid）在系統暫存資料夾 `ai-team/<專案名>/`，不進版控。
