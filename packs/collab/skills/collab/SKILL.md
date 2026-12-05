---
name: collab
description: 協作動態（TaskHub）：/collab start 開啟後由 AI 依需求宣告這次要改的 wiki 功能（模組/功能），與他人撞車（同功能 / 同模組 / 同檔 / 已認領）時提醒，/collab end 或關閉 Claude 結束。也可 status / check / claim。只在用戶呼叫 /collab 時使用。
argument-hint: start [要做什麼] | end | status | check [--feature 模組/功能] | claim "標題" --feature 模組/功能
disable-model-invocation: true
allowed-tools: Bash(python .agent/capabilities/skills/collab/collab.py:*)
version: 1.0.0
origin: taskhub
hooks:
  UserPromptSubmit:
    - hooks:
        - type: command
          command: python "$CLAUDE_PROJECT_DIR/.agent/capabilities/skills/collab/collab.py" hook
          timeout: 15
  PreToolUse:
    - matcher: "Edit|Write|MultiEdit|NotebookEdit"
      hooks:
        - type: command
          command: python "$CLAUDE_PROJECT_DIR/.agent/capabilities/skills/collab/collab.py" hook
          timeout: 10
  PostToolUse:
    - matcher: "Edit|Write|MultiEdit|NotebookEdit"
      hooks:
        - type: command
          command: python "$CLAUDE_PROJECT_DIR/.agent/capabilities/skills/collab/collab.py" hook
          timeout: 10
  Stop:
    - hooks:
        - type: command
          command: python "$CLAUDE_PROJECT_DIR/.agent/capabilities/skills/collab/collab.py" hook
          timeout: 15
---

# /collab — 協作動態

讓團隊在 TaskHub「協作動態」頁看到**誰正在做什麼功能**，撞車時提醒（AI 也讀得到）。
單位是 wiki 的 **「模組/功能」**（feature）：程式 wiki（`agent/state/features.json`）與企劃的 wiki-game 共用同一套 key，
模組層 = `.agent/spec/modules.json`。**不看本機 git 狀態**——本機長期未提交的改動不等於正在做的事。
**主動開啟制**：沒有 `/collab start` 的 session 不回報任何東西。

腳本：`python .agent/capabilities/skills/collab/collab.py`（以下簡寫 `collab.py`，在專案根目錄執行）。

## /collab start [要做什麼]

1. **使用者有說要做什麼** → 先判斷範圍再開啟：
   - `collab.py features <關鍵詞...>` 列出相關模組與功能（關鍵詞用需求裡的系統名、別名，可多個）。
   - 挑出這次**實際會改到**的功能（通常 1~4 個；只確定模組時用 `--module`）。程式看要改的程式碼屬於哪個功能；
     企劃 / 編劇看要改的設計屬於哪個功能（可參考 `wiki-game/_INDEX.md`）。不確定時寧可少選、寫模組層。
   - `collab.py start --summary "一句話說明要做什麼" --feature 模組/功能 [--feature ...] [--module 模組]`
2. **使用者沒說要做什麼** → 直接 `collab.py start`，之後使用者交代工作、你理解需求後，用 `scope` 宣告（見下）。
3. 用一兩句話轉述輸出：本次範圍、其他人在做什麼、有沒有撞車。

## 開啟期間

- **宣告 / 更新範圍**：`collab.py scope --summary "一句話" --feature 模組/功能 [...]`；工作延伸到新功能時加 `--add` 追加。
  使用者換了一件事做就重新宣告（不加 `--add`）。
- hook 會在改檔前後與每輪對話時回報；改到宣告範圍以外的模組時，會提醒你補宣告。
- 收到以「【協作動態】」開頭的提醒：
  - 🟠 **同功能**（某人已經在修改中）／🟡 **同模組**：**先告訴使用者**對方是誰、身份、在做什麼。同時改不一定有問題（例如企劃改規格、程式改實作），由使用者判斷要不要先協調。
  - 🔴 **同檔**：兩邊的 Claude 改了同一個檔，改之前會跳確認（每檔每 session 一次）。
  - 不要自行繞過或替使用者決定。

## 其他指令

| 參數 | 指令 | 轉述重點 |
|---|---|---|
| `end` | `collab.py end` | 已結束、結案幾筆認領 |
| `status` | `collab.py status` | 誰在這個 repo 做什麼（唯讀，不會開啟） |
| `check [--feature 模組/功能] [路徑...]` | `collab.py check ...` | 這些功能 / 檔有沒有人在改 |
| `register` | `collab.py register` | 只把 repo 與功能清單登記到 TaskHub（網頁「預告」可選），不開啟 |
| `claim "標題" --feature 模組/功能` | `collab.py claim ...` | 預告之後要做（還沒開始），範圍內是否已有人在改 |
| （無） | — | 簡述用法；說明只有 start 之後的 session 會被別人看到，end 或關閉 Claude 就移除 |

## 注意

- 連線用 `.claude/api.conf`（WEPAGES_URL / WEPAGES_TOKEN）；頁面上的名字是 `git config user.name`，身份別取自 `/role`。
- 只回報 repo、分支、機器名、名字、身份別、宣告的範圍與摘要、這次 Claude 改過的檔案路徑；不回報 prompt 與檔案內容。
- 母版在 AgentPacks `packs/collab/skills/collab/`（collab pack）；專案內是 launcher 安裝的 managed 檔，改動請改母版、升版後用「Agent 套件」更新。
