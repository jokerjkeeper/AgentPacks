# 驗收本專案現況（網址 / 帳號 / 清理 / 例外）

> **專案自有檔**：AgentPacks verification 只在不存在時建立一次，之後由本專案直接修改，更新套件不會覆蓋。
> 通用流程見 `.agent/spec/verification.md`；本檔只記本專案的差異，衝突時以本檔為準。不要寫密碼或 token。

## 環境

- 啟動方式：（例：`npm run dev`）
- 網址：（例：`http://localhost:3000`）
- 測試帳號：（例：admin；密碼放哪個環境變數 / 設定檔）
- 自動測試指令：（例：`npm test`；沒有就寫「無」）

## 測試資料與費用

- 命名：（例：「驗收 MM-DD …」開頭）
- 驗收後清理：（例：刪除 / 保留並註明）
- 會產生費用或影響外部系統的步驟：（例：可否執行、上限；未填時先問用戶）

## 截圖方式

依專案類型選一行留下，刪掉其他：

- 網頁：用瀏覽器自動化工具（Claude in Chrome、Playwright…）截整頁或關鍵區塊
- Unity：讀 `.agent/spec/verification-unity.md`（Game View 擷取、前景、逾時處理）；本專案的 Game View 解析度：（例：1920×1080）

## 版控

- 截圖與報告：進 git（截圖不進版控時改寫這行，並把 `verification/**/shots/` 加進 `.gitignore`；整個不進就加 `verification/`）

## 本專案例外

- （例：要涵蓋的端、固定要驗的案例…）
