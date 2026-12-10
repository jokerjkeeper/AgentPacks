---
name: bot
description: 管理 AI 團隊（ai-team）的角色 bot：list 列出、create 建角色檔與聊天室 bot 帳號、add 拉進房間並啟動、remove 停止並移出房間。當用戶呼叫 /bot（可帶 list、create、add、remove 與角色 id），或說「新增一個 AI 角色 / 加一個 bot 到研討會 / 把某角色移出」時觸發。
---

# bot — AI 團隊的角色 bot 管理

腳本與設定沿用 ai-team：`python .agent/capabilities/skills/ai-team/team.py <指令>`（在專案根目錄執行），設定 `.agent/ai-team.json`。
角色 id = 角色檔名（`.agent/team/<id>.md`）= 聊天室 bot 帳號名稱，只用小寫英數、`-`、`_`。

| 用戶說 | 做什麼 |
|---|---|
| `/bot` 或 `/bot list` | 跑 `status`，列出每個角色：在不在 roles、角色檔、token、在不在房間、執行中 |
| `/bot create <id> [顯示名稱]` | 見下方「建立角色」 |
| `/bot add <id>` | 跑 `bot-add <id>`：bot 加進房間、加進 roles、啟動它（Windows Terminal 視窗開著時多切一格） |
| `/bot remove <id>` | 跑 `bot-remove <id>`：停止、離開房間、從 roles 拿掉；bot 帳號與角色檔保留，之後可再 add |

## 建立角色（`/bot create <id>`）

1. **角色檔**：`.agent/team/<id>.md` 不存在時，先問用戶這個角色的定位（一兩句即可：負責什麼、從什麼角度發言、評估模式要不要產出檔），
   再讀一個現有角色檔（例 `player.md`）照它的結構寫：身份與立場、討論時關心什麼、資料來源、評估模式的產出檔與格式。
   寫完給用戶看重點，確認後再往下。已存在就跳過。
2. **bot 帳號**：跑 `bot-create <id> --display <顯示名稱>`（顯示名稱沒給就用角色檔標題的中文名）。
   它在聊天服務 repo 執行 `pnpm bot create`，token 寫到 `chat_token_dir/<id>.token`，並把 id 加進 roles。
3. 問用戶要不要現在加進房間；要就跑 `bot-add <id>`。
4. 提醒：主持人（`host`）的角色檔或 `.agent/team/README.md` 的角色表若要讓主持人知道有這個角色可點名，順手補一列。

## 也可以從聊天網頁加

AI 團隊的控制台（`/ai-team start` 開的視窗第一格）在跑時，在聊天網頁把 bot 加進房間，控制台幾秒內會自動啟動它；
把 bot 移出房間會停掉它。前提是這個 bot 有對應的角色檔與 token（不然控制台不會啟動它）。
