"""AI 團隊角色執行器：等聊天室 @ 某個 bot，被 @ 時用 Claude Code（headless）扮演該角色回覆。

平常只用 HTTP 長輪詢等待（不耗 token），被 @ 才啟動一次 `claude -p`。
mention cursor 由本程式自己保存（狀態檔），Claude 處理成功才前進，失敗會重試，不會漏訊息。
同一組 bot 可在多個專案共用：只處理 `.agent/ai-team.json` 的 room 指定房間的 @，其他房間的 @ 略過。

用法（通常由 team.py start 啟動）：
    python .agent/capabilities/skills/ai-team/agent_loop.py --role player
    python .agent/capabilities/skills/ai-team/agent_loop.py --role player --once   # 只處理一批就結束（測試用）

設定：`.agent/ai-team.json`（chat_base_url、chat_token_dir、chat_mcp_js、room）；
同名環境變數（CHAT_BASE_URL、CHAT_TOKEN_DIR、CHAT_MCP_JS、AI_TEAM_ROOM）優先。
選填環境變數：AI_TEAM_STATE_DIR（狀態檔目錄）、CLAUDE_BIN（claude 執行檔）。
"""
from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[4]  # .agent/capabilities/skills/ai-team/ → 專案根
TEAM_DIR = PROJECT_ROOT / ".agent" / "team"
CONFIG_FILE = PROJECT_ROOT / ".agent" / "ai-team.json"
WAIT_SECONDS = 110  # 伺服器上限 120
DEBOUNCE_SECONDS = 10  # 收到 @ 後再等一下，把接連而來的 @ 併成一批處理
CLAUDE_TIMEOUT_SECONDS = 900
MAX_RETRIES = 3  # 同一批 @ 連續失敗幾次後略過

TASK_PROMPT = """你在聊天室被 @ 了。下面是觸發你的訊息（JSON）：

{mentions}

請依序做：
1. 先讀 .agent/team/README.md（團隊規則、兩種模式、討論模式的發言規則）。
2. 用 chat 的 read_since 讀該房間最近約 60 則訊息，掌握討論脈絡；議題資料夾的 00-brief.md 寫了模式（討論／評估）與參與者，
   討論模式另讀 discussion.md（主持人的每輪小結）與你自己的 notes/<你的 id>.md（若有）。
3. 依你的角色定義與模式處理。只寫你負責的檔（討論模式：先更新自己的筆記）。
4. 用 chat 的 post 在同一房間回覆（reply_to 填觸發訊息的 id）。
   交棒的 @ 只給規則指定的下一位；沒有要交棒就不要 @ 任何人，避免來回空轉。
5. 回覆完就結束，不要等待後續訊息。
"""


def load_settings() -> dict:
    """讀 .agent/ai-team.json，再以環境變數覆寫。"""
    settings: dict = {}
    if CONFIG_FILE.is_file():
        try:
            settings = json.loads(CONFIG_FILE.read_text(encoding="utf-8"))
        except json.JSONDecodeError as error:
            sys.exit(f"{CONFIG_FILE} 不是合法 JSON：{error}")
    overrides = {
        "chat_base_url": "CHAT_BASE_URL", "chat_token_dir": "CHAT_TOKEN_DIR",
        "chat_mcp_js": "CHAT_MCP_JS", "room": "AI_TEAM_ROOM",
    }
    for key, env_name in overrides.items():
        if os.environ.get(env_name):
            settings[key] = os.environ[env_name]
    for key in ("chat_base_url", "chat_token_dir", "chat_mcp_js", "room"):
        if not settings.get(key):
            sys.exit(f"缺少設定 {key}（{CONFIG_FILE} 或環境變數 {overrides[key]}）")
    return settings


def http_get_json(url: str, token: str, timeout: float) -> dict:
    """帶 bot token 的 GET，回傳 data 欄位。"""
    request = urllib.request.Request(url, headers={"Authorization": f"Bearer {token}"})
    with urllib.request.urlopen(request, timeout=timeout) as response:
        body = json.loads(response.read().decode("utf-8"))
    if not body.get("success"):
        raise RuntimeError(f"API 錯誤：{body.get('error')}")
    return body["data"]


class RoleRunner:
    """單一角色的等待與處理迴圈。"""

    def __init__(self, role: str):
        self.role = role
        settings = load_settings()
        self.base_url = settings["chat_base_url"].rstrip("/")
        self.mcp_js = settings["chat_mcp_js"]
        self.room = settings["room"]
        # Windows 上 claude 是 npm 的 claude.cmd，subprocess 不會自動補副檔名，要先解析出完整路徑
        self.claude_bin = shutil.which(os.environ.get("CLAUDE_BIN", "claude"))
        if not self.claude_bin:
            sys.exit("找不到 claude 執行檔（PATH 或 CLAUDE_BIN）")

        self.role_file = TEAM_DIR / f"{role}.md"
        if not self.role_file.is_file():
            sys.exit(f"找不到角色檔 {self.role_file}")
        token_file = Path(settings["chat_token_dir"]) / f"{role}.token"
        if not token_file.is_file():
            sys.exit(f"找不到 token 檔 {token_file}")
        self.token = token_file.read_text(encoding="utf-8").strip()

        default_state = Path(tempfile.gettempdir()) / "ai-team" / PROJECT_ROOT.name
        state_dir = Path(os.environ.get("AI_TEAM_STATE_DIR", default_state))
        state_dir.mkdir(parents=True, exist_ok=True)
        self.cursor_file = state_dir / f"{role}.cursor"
        self.mcp_config_file = state_dir / f"{role}.mcp.json"
        self.write_mcp_config()

    def write_mcp_config(self) -> None:
        """產生含 token 的 MCP 設定（放在狀態目錄，不進版控）。"""
        config = {
            "mcpServers": {
                "chat": {
                    "command": "node",
                    "args": [self.mcp_js],
                    "env": {"CHAT_BASE_URL": self.base_url, "CHAT_BOT_TOKEN": self.token},
                }
            }
        }
        self.mcp_config_file.write_text(json.dumps(config, ensure_ascii=False, indent=2), encoding="utf-8")

    def fetch_after(self, cursor: int, timeout: int) -> dict:
        """取 cursor 之後的 mention（帶 cursor = 不動伺服器端紀錄）；timeout=0 表示不等待。"""
        url = f"{self.base_url}/api/mentions/wait?timeout={timeout}&limit=100&cursor={cursor}"
        return http_get_json(url, self.token, timeout=timeout + 15)

    def load_cursor(self) -> int:
        """讀本地保存的 mention cursor；第一次啟動時略過所有舊的 @，從現在開始等。"""
        if self.cursor_file.is_file():
            return int(self.cursor_file.read_text().strip() or 0)
        cursor = 0
        while True:  # 一頁頁翻到最新
            data = self.fetch_after(cursor, 0)
            if not data.get("mentions"):
                break
            cursor = int(data["cursor"])
        self.save_cursor(cursor)
        return cursor

    def save_cursor(self, cursor: int) -> None:
        self.cursor_file.write_text(str(cursor))

    def in_my_room(self, mention: dict) -> bool:
        """只處理本專案房間的 @（房間名稱或 id 相符）。"""
        return self.room in (mention.get("channelName"), mention.get("channelId"))

    def handle(self, mentions: list) -> bool:
        """啟動一次 claude -p 處理這批 mention；成功回傳 True。"""
        prompt = TASK_PROMPT.format(mentions=json.dumps(mentions, ensure_ascii=False, indent=2))
        # prompt 走 stdin、角色檔用 -file 參數：避免多行文字經 claude.cmd 時被 cmd.exe 拆壞
        command = [
            self.claude_bin, "-p",
            "--mcp-config", str(self.mcp_config_file),
            "--strict-mcp-config",
            "--append-system-prompt-file", str(self.role_file),
            "--allowedTools", "mcp__chat__read_since", "mcp__chat__post",
            "Read", "Glob", "Grep", "Write", "Edit", "Bash(codegraph explore:*)",
            "--permission-mode", "acceptEdits",
        ]
        try:
            result = subprocess.run(
                command, cwd=PROJECT_ROOT, input=prompt, capture_output=True, text=True,
                encoding="utf-8", timeout=CLAUDE_TIMEOUT_SECONDS,
            )
        except (OSError, subprocess.TimeoutExpired) as error:
            print(f"[{self.role}] claude 執行失敗：{error}", flush=True)
            return False
        if result.returncode != 0:
            print(f"[{self.role}] claude 結束碼 {result.returncode}：{result.stderr.strip()[:500]}", flush=True)
            return False
        print(f"[{self.role}] 完成：{result.stdout.strip()[:300]}", flush=True)
        return True

    def run(self, once: bool) -> None:
        """主迴圈：等 mention → 過濾房間 → 處理 → 前進 cursor。"""
        cursor = self.load_cursor()
        failures = 0
        print(f"[{self.role}] 開始等待（房間 {self.room}，cursor={cursor}）", flush=True)
        while True:
            try:
                data = self.fetch_after(cursor, WAIT_SECONDS)
            except (urllib.error.URLError, TimeoutError, RuntimeError) as error:
                print(f"[{self.role}] 等待失敗，10 秒後重試：{error}", flush=True)
                time.sleep(10)
                continue
            if not data.get("mentions"):
                continue
            time.sleep(DEBOUNCE_SECONDS)
            try:
                more = self.fetch_after(int(data["cursor"]), 0)
                if more.get("mentions"):
                    data["mentions"] += more["mentions"]
                    data["cursor"] = more["cursor"]
            except (urllib.error.URLError, TimeoutError, RuntimeError) as error:
                print(f"[{self.role}] 合併後續 @ 失敗，先處理已收到的：{error}", flush=True)

            mentions = [m for m in data["mentions"] if self.in_my_room(m)]
            if mentions:
                print(f"[{self.role}] 收到 {len(mentions)} 則 @", flush=True)
                if self.handle(mentions):
                    failures = 0
                else:
                    failures += 1
                    if failures < MAX_RETRIES:
                        time.sleep(30)  # 失敗不前進 cursor，稍後重試同一批
                        continue
                    print(f"[{self.role}] 連續失敗 {failures} 次，略過這批 @（可用 read_since 補讀）", flush=True)
                    failures = 0
            cursor = int(data["cursor"])
            self.save_cursor(cursor)
            if once and mentions:
                return


def main() -> None:
    parser = argparse.ArgumentParser(description="AI 團隊角色執行器")
    parser.add_argument("--role", required=True, help="角色 id（.agent/team/<id>.md，也是聊天室 bot 帳號）")
    parser.add_argument("--once", action="store_true", help="處理一批 mention 後結束")
    args = parser.parse_args()
    RoleRunner(args.role).run(args.once)


if __name__ == "__main__":
    main()
