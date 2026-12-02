# 驗收截圖：Unity 專案

> AgentPacks verification 管理，勿在專案內手改；本專案的埠號、場景、解析度等差異寫在 `.agent/spec/verification-project.md`，衝突時以該檔為準。
> 由 `verification-project.md` 的「截圖方式」指到本檔；流程本體見 `.agent/spec/verification.md`。

## 1. 工具（依序選用）

| 優先 | 工具 | 用途 / 注意 |
|---|---|---|
| 1 | `capture_game_view`（`source=screen`） | 拍 Game View 實際顯示，**含 Screen Space - Overlay UI**；UI 驗收一律用這個 |
| 2 | `screenshot`（`view=game`，`output` 給絕對路徑） | `capture_game_view` 逾時或要直接寫到 Unity 專案外時用 |
| 3 | `capture_scene_view` | 只在要看場景擺位、Gizmo 時用；**不能當 UI 驗收證據** |

- `capture_game_view` 的 `source=camera` 拍不到 Overlay Canvas，UI 驗收不要用。
- 工具為 deferred 時先用 tool search 載入；Shell 備援 `unity command <cmd> --result-only`。

## 2. 拍之前

1. **Unity 在前景**：Editor 在背景時擷取常逾時。Windows 用 PowerShell `(New-Object -ComObject WScript.Shell).AppActivate(<Unity pid>)` 叫到前景再拍。
2. **確認連到對的 Editor**：`editor_status` 看專案路徑；多個 session 共用同一個 Editor 時，進 Play Mode、重新編譯前先告知對方。
3. **進 Play Mode**（UI 與遊戲畫面）：`editor_play`，等 `runtime_status` 進入播放再操作。只有 Prefab 預覽類的驗收才在 Edit Mode 拍，並在 `environment` 註明。
4. **固定解析度**：用專案檔指定的 Game View 解析度（未指定時 1920×1080），`width` / `height` 與之相同，寫進 `environment`。

## 3. 存放

- 檔名照 `verification.md`：`shots/NN-說明.jpg`。Unity 擷取只出 PNG：先存成 `NN-說明.png`，拍完跑 `python .agent/scripts/shrink_shots.py <id>` 轉成 JPG 並縮圖，meta.json 的路徑會一併改好。
- 擷取尺寸照專案解析度（例 1920×1080）存，縮圖交給腳本；不要為了檔案小直接用小尺寸擷取，UI 細節會糊。
- `capture_game_view` 的 `save_path` 是**相對 Unity 專案根目錄**；Unity 專案在 repo 子目錄（例 `client/`）時，改用 `screenshot` 的絕對路徑 `output`，或先存到 Unity 專案內的 `Temp/` 再搬到 `verification/<id>/shots/`。
- 不要把截圖存進 `Assets/`（會被匯入成資產、產生 `.meta`）。
- 版控與否依 `verification-project.md` 的「版控」。

## 4. 拍不到時

- 叫到前景後**重試一次**；仍逾時或失敗 → 該案例標 `blocked`，`actual` 寫明原因（例：「capture_game_view 逾時兩次」）。
- **只在對話中看過畫面、沒存成檔，不算截圖**，案例不可標 `pass`。
- batch mode（`-batchmode`）沒有 Game View，拍不到 UI；只能跑自動測試，畫面案例標 `blocked`。
- EditMode / PlayMode 自動測試通過只能寫進 `tests[]`，**不能取代畫面截圖**。
