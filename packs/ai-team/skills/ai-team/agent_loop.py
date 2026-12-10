"""AI 團隊角色執行器：等聊天室 @ 某個 bot，被 @ 時讓長駐的 Claude Code 程序扮演該角色回覆。

- 平常只用 HTTP 長輪詢等待（不耗 token）。
- 每個角色一個**長駐** `claude -p --input-format stream-json` 程序：不必每次冷啟動、角色規則只讀一次，
  上下文留在同一個 session；程序意外結束時用 `--resume` 接回同一個 session。
- 被 @ 時，執行器先用 REST 把房間的新訊息抓好貼進 prompt，角色不必自己呼叫 read_since。
- mention cursor 由本程式保存（狀態檔），處理成功才前進，失敗會重試，不會漏訊息。
- 同一組 bot 可在多個專案共用：只處理 `.agent/ai-team.json` 的 room 指定房間的 @。

用法（通常由 team.py start / watch 啟動）：
    python .agent/capabilities/skills/ai-team/agent_loop.py --role player
    python .agent/capabilities/skills/ai-team/agent_loop.py --role player --once   # 處理一批就結束（測試用）

設定：`.agent/ai-team.json`（chat_base_url、chat_token_dir、chat_mcp_js、room；選填 model、models、
debounce_seconds、context_messages、session_turns）。同名環境變數（CHAT_BASE_URL、CHAT_TOKEN_DIR、
CHAT_MCP_JS、AI_TEAM_ROOM）優先。選填環境變數：AI_TEAM_STATE_DIR（狀態目錄）、CLAUDE_BIN（claude 執行檔）。
停止：狀態目錄出現 stop.flag（全部）或 <角色>.stop（單一角色）時，處理完手上的事就結束（team.py stop 會寫）。
"""
from __future__ import annotations

import argparse
import json
import os
import queue
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[4]  # .agent/capabilities/skills/ai-team/ → 專案根
TEAM_DIR = PROJECT_ROOT / ".agent" / "team"
CONFIG_FILE = PROJECT_ROOT / ".agent" / "ai-team.json"
STATE_DIR = Path(os.environ.get("AI_TEAM_STATE_DIR", Path(tempfile.gettempdir()) / "ai-team" / PROJECT_ROOT.name))
WAIT_SECONDS = 25  # 長輪詢一次等多久；短一點才能及時看到停止旗標（伺服器上限 120）
CLAUDE_TURN_TIMEOUT = 900  # 一次發言最長秒數
MAX_RETRIES = 3  # 同一批 @ 連續失敗幾次後略過
ALLOWED_TOOLS = ["mcp__chat__read_since", "mcp__chat__post", "mcp__chat__download_attachment",
                 "Read", "Glob", "Grep", "Write", "Edit", "Bash(codegraph explore:*)"]

FIRST_TURN_INTRO = """你是聊天室裡的 AI 團隊角色「{role}」，角色定義在系統提示。這個 session 會一直沿用：
之後每次有人 @ 你，我會把房間的新訊息直接貼給你，你不必自己呼叫 read_since（要更早的脈絡才用）。

先讀 .agent/team/README.md（團隊規則、兩種模式、討論模式的發言規則），之後記住即可，不用每次重讀。
議題資料夾的 00-brief.md、discussion.md、你的 notes/{role}.md 只在第一次接觸該議題、或檔案可能更新時再讀。
"""

TURN_PROMPT = """{intro}房間「{channel_name}」（channel_id={channel_id}）自你上次看過之後的訊息（舊→新）：

{transcript}

這次觸發你的 @：{trigger_ids}

依你的角色與團隊規則處理：只寫你負責的檔（討論模式先更新自己的筆記），然後用 chat 的 post 在同一房間回覆
（room_id 填上面的 channel_id，reply_to 填觸發訊息的 id）。交棒的 @ 只給規則指定的下一位；沒有要交棒就不要 @ 任何人。
訊息附的圖片要看時，用 chat 的 download_attachment 下載再用 Read 讀；要附圖回覆用 post 的 image_paths。
回覆完就結束這一輪。
"""


def log(role: str, text: str) -> None:
    """帶時間的單行輸出（窗格裡看得到進度）。"""
    print(f"{datetime.now():%H:%M:%S} [{role}] {text}", flush=True)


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


def summarize_tool(name: str, tool_input: dict) -> str:
    """把工具呼叫縮成一行，供窗格顯示。"""
    short = name.replace("mcp__chat__", "chat.")
    if name == "mcp__chat__post":
        return f"{short} 「{str(tool_input.get('text') or tool_input.get('content') or '')[:60].replace(chr(10), ' ')}…」"
    for key in ("file_path", "path", "pattern", "command"):
        if key in tool_input:
            value = str(tool_input[key])
            if key in ("file_path", "path"):
                value = value.replace("\\", "/").replace(PROJECT_ROOT.as_posix(), "").lstrip("/")
            return f"{short} {value[:80]}"
    return short


class ClaudeSession:
    """一個長駐的 claude（stream-json）程序；死掉時用 --resume 接回同一個 session。"""

    def __init__(self, role: str, base_command: list[str], session_file: Path):
        self.role = role
        self.base_command = base_command
        self.session_file = session_file
        self.session_id = session_file.read_text().strip() if session_file.is_file() else ""
        self.process: subprocess.Popen | None = None
        self.events: queue.Queue = queue.Queue()
        self.turns = 0

    @property
    def is_new(self) -> bool:
        """還沒有 session（下一輪要帶開場說明）。"""
        return not self.session_id

    def reset(self) -> None:
        """丟掉目前 session，下一輪重新開始（上下文太長時用）。"""
        self.close()
        self.session_id = ""
        self.session_file.unlink(missing_ok=True)
        self.turns = 0

    def ensure_process(self) -> None:
        """程序不在就啟動（有 session id 就 --resume）。"""
        if self.process and self.process.poll() is None:
            return
        command = list(self.base_command)
        if self.session_id:
            command += ["--resume", self.session_id]
        self.events = queue.Queue()
        self.process = subprocess.Popen(
            command, cwd=PROJECT_ROOT, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            text=True, encoding="utf-8", errors="replace",
            env=dict(os.environ, ENABLE_TOOL_SEARCH="false"))  # chat 工具直接載入，省一次 ToolSearch
        threading.Thread(target=self._pump_stdout, args=(self.process, self.events), daemon=True).start()
        threading.Thread(target=self._pump_stderr, args=(self.process,), daemon=True).start()
        log(self.role, f"Claude 程序已啟動{'（接回 session）' if self.session_id else ''}")

    @staticmethod
    def _pump_stdout(process: subprocess.Popen, events: queue.Queue) -> None:
        """把 stdout 的每行 JSON 放進佇列；程序結束時放 None。"""
        for line in process.stdout:
            line = line.strip()
            if not line:
                continue
            try:
                events.put(json.loads(line))
            except json.JSONDecodeError:
                pass
        events.put(None)

    def _pump_stderr(self, process: subprocess.Popen) -> None:
        for line in process.stderr:
            if line.strip():
                log(self.role, f"claude stderr：{line.strip()[:200]}")

    def ask(self, prompt: str) -> bool:
        """送一則 user 訊息，等到 result；邊等邊把工具呼叫印出來。成功回傳 True。"""
        try:
            self.ensure_process()
            message = {"type": "user", "message": {"role": "user", "content": prompt}}
            self.process.stdin.write(json.dumps(message, ensure_ascii=False) + "\n")
            self.process.stdin.flush()
        except (OSError, ValueError) as error:
            log(self.role, f"無法送出訊息給 Claude：{error}")
            self.close()
            return False

        deadline = time.time() + CLAUDE_TURN_TIMEOUT
        while True:
            try:
                event = self.events.get(timeout=max(1.0, deadline - time.time()))
            except queue.Empty:
                log(self.role, f"超過 {CLAUDE_TURN_TIMEOUT} 秒沒有完成，重啟 Claude 程序")
                self.close()
                return False
            if event is None:
                log(self.role, f"Claude 程序意外結束（結束碼 {self.process.poll()}）")
                self.process = None
                return False
            self._remember_session(event)
            kind = event.get("type")
            if kind == "assistant":
                for block in event.get("message", {}).get("content", []):
                    if block.get("type") == "tool_use":
                        log(self.role, "→ " + summarize_tool(block.get("name", ""), block.get("input") or {}))
            elif kind == "result":
                seconds = (event.get("duration_ms") or 0) / 1000
                cost = event.get("total_cost_usd")
                cost_text = f"，累計約 ${cost:.3f}" if isinstance(cost, (int, float)) else ""
                if event.get("is_error") or event.get("subtype") != "success":
                    log(self.role, f"這輪失敗（{event.get('subtype')}）：{str(event.get('result'))[:200]}")
                    return False
                self.turns += 1
                log(self.role, f"完成，{seconds:.0f} 秒{cost_text}")
                return True

    def _remember_session(self, event: dict) -> None:
        session_id = event.get("session_id")
        if session_id and session_id != self.session_id:
            self.session_id = session_id
            self.session_file.write_text(session_id)

    def close(self) -> None:
        """關掉程序（session id 保留，之後可接回）。"""
        if not self.process:
            return
        try:
            self.process.stdin.close()
            self.process.wait(timeout=10)
        except (OSError, ValueError, subprocess.TimeoutExpired):
            self.process.kill()
        self.process = None


class RoleRunner:
    """單一角色的等待與處理迴圈。"""

    def __init__(self, role: str):
        self.role = role
        settings = load_settings()
        self.base_url = settings["chat_base_url"].rstrip("/")
        self.mcp_js = settings["chat_mcp_js"]
        self.room = settings["room"]
        self.debounce = float(settings.get("debounce_seconds", 3))
        self.context_messages = int(settings.get("context_messages", 40))
        self.session_turns = int(settings.get("session_turns", 30))
        model = (settings.get("models") or {}).get(role) or settings.get("model") or ""

        # Windows 上 claude 是 npm 的 claude.cmd，subprocess 不會自動補副檔名，要先解析出完整路徑
        claude_bin = shutil.which(os.environ.get("CLAUDE_BIN", "claude"))
        if not claude_bin:
            sys.exit("找不到 claude 執行檔（PATH 或 CLAUDE_BIN）")
        self.role_file = TEAM_DIR / f"{role}.md"
        if not self.role_file.is_file():
            sys.exit(f"找不到角色檔 {self.role_file}")
        token_file = Path(settings["chat_token_dir"]) / f"{role}.token"
        if not token_file.is_file():
            sys.exit(f"找不到 token 檔 {token_file}")
        self.token = token_file.read_text(encoding="utf-8").strip()

        STATE_DIR.mkdir(parents=True, exist_ok=True)
        self.cursor_file = STATE_DIR / f"{role}.cursor"
        self.seen_file = STATE_DIR / f"{role}.seen.json"  # 每個房間看過的最後一則訊息 seq
        self.pid_file = STATE_DIR / f"{role}.pid"
        self.mcp_config_file = STATE_DIR / f"{role}.mcp.json"
        self.write_mcp_config()

        command = [
            claude_bin, "-p", "--input-format", "stream-json", "--output-format", "stream-json", "--verbose",
            "--mcp-config", str(self.mcp_config_file), "--strict-mcp-config",
            "--append-system-prompt-file", str(self.role_file),
            "--allowedTools", *ALLOWED_TOOLS,
            "--permission-mode", "acceptEdits",
        ]
        if model:
            command += ["--model", model]
        self.model = model or "預設"
        self.session = ClaudeSession(role, command, STATE_DIR / f"{role}.session")

    def write_mcp_config(self) -> None:
        """產生含 token 的 MCP 設定（放在狀態目錄，不進版控）。"""
        config = {"mcpServers": {"chat": {
            "command": "node", "args": [self.mcp_js],
            "env": {"CHAT_BASE_URL": self.base_url, "CHAT_BOT_TOKEN": self.token},
        }}}
        self.mcp_config_file.write_text(json.dumps(config, ensure_ascii=False, indent=2), encoding="utf-8")

    # ── mention 與訊息 ──────────────────────────────────────────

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
        self.cursor_file.write_text(str(cursor))
        return cursor

    def in_my_room(self, mention: dict) -> bool:
        """只處理本專案房間的 @（房間名稱或 id 相符）。"""
        return self.room in (mention.get("channelName"), mention.get("channelId"))

    def load_seen(self) -> dict:
        return json.loads(self.seen_file.read_text(encoding="utf-8")) if self.seen_file.is_file() else {}

    def fetch_transcript(self, channel_id: str, since_seq: int | None) -> tuple[list, int | None]:
        """抓房間 since_seq 之後的訊息（沒有就抓最近 context_messages 則）；太多時只留最近的。"""
        base = f"{self.base_url}/api/channels/{urllib.parse.quote(channel_id)}/messages/since"
        if since_seq is None:
            data = http_get_json(f"{base}?limit={self.context_messages}", self.token, 15)
            return data.get("messages", []), data.get("cursor")
        messages: list = []
        cursor = since_seq
        for _ in range(10):  # 最多翻 10 頁
            data = http_get_json(f"{base}?cursor={cursor}&limit=200", self.token, 15)
            messages += data.get("messages", [])
            cursor = data.get("cursor", cursor)
            if not data.get("hasMore"):
                break
        return messages[-max(self.context_messages * 2, 80):], cursor

    def format_transcript(self, messages: list) -> str:
        """訊息轉成給角色看的文字。"""
        lines = []
        for message in messages:
            who = message.get("senderDisplayName") or message.get("senderName")
            if message.get("senderName") == self.role:
                tag = "（你自己）"
            else:
                tag = "（bot）" if message.get("senderIsBot") else "（真人）"
            head = f"[{message.get('id')}] {who} @{message.get('senderName')}{tag}"
            if message.get("replyTo"):
                head += f" 回覆 {message['replyTo']}"
            body = message.get("content", "")
            for attachment in message.get("attachments") or []:
                if isinstance(attachment, dict):
                    url = attachment.get("downloadUrl") or attachment.get("url")
                    body += f"\n（附件 {attachment.get('name') or ''} {attachment.get('mime') or ''}：{url}）"
                else:
                    body += f"\n（附件：{attachment}）"
            lines.append(f"{head}：\n{body}\n")
        return "\n".join(lines) if lines else "（沒有新訊息）"

    def build_prompt(self, mentions: list) -> tuple[str, dict]:
        """組這一輪的 prompt；回傳 prompt 與處理成功後要寫回的 seen 紀錄。"""
        seen = self.load_seen()
        channel_id = mentions[-1]["channelId"]
        channel_name = mentions[-1].get("channelName") or channel_id
        since = None if self.session.is_new else seen.get(channel_id)
        messages, last_seq = self.fetch_transcript(channel_id, since)
        if last_seq is not None:
            seen[channel_id] = last_seq
        intro = FIRST_TURN_INTRO.format(role=self.role) + "\n" if self.session.is_new else ""
        trigger_ids = "、".join(m["message"]["id"] for m in mentions if m.get("message"))
        prompt = TURN_PROMPT.format(intro=intro, channel_name=channel_name, channel_id=channel_id,
                                    transcript=self.format_transcript(messages), trigger_ids=trigger_ids)
        return prompt, seen

    def handle(self, mentions: list) -> bool:
        """把這批 mention 交給長駐的 Claude 處理；成功回傳 True。"""
        if self.session.turns >= self.session_turns:
            log(self.role, f"已連續 {self.session.turns} 輪，換新 session（脈絡改由議題檔與聊天紀錄接續）")
            self.session.reset()
        try:
            prompt, seen = self.build_prompt(mentions)
        except (urllib.error.URLError, TimeoutError, RuntimeError, OSError) as error:
            log(self.role, f"讀房間訊息失敗：{error}")
            return False
        senders = sorted({m.get("message", {}).get("senderName", "?") for m in mentions})
        self.set_presence("thinking", "回覆 " + "、".join(f"@{name}" for name in senders))
        try:
            if not self.session.ask(prompt):
                return False
        finally:
            self.set_presence("idle")
        self.seen_file.write_text(json.dumps(seen), encoding="utf-8")
        return True

    def set_presence(self, status: str, text: str = "") -> None:
        """回報聊天室的在線狀態（idle／thinking／offline）；舊版聊天服務沒有這個 API 時略過。"""
        body = {"status": status, **({"text": text[:200]} if text else {})}
        request = urllib.request.Request(
            f"{self.base_url}/api/presence", data=json.dumps(body).encode("utf-8"), method="POST",
            headers={"Authorization": f"Bearer {self.token}", "Content-Type": "application/json"})
        try:
            urllib.request.urlopen(request, timeout=5).close()
        except (urllib.error.URLError, TimeoutError, OSError):
            pass

    # ── 主迴圈 ────────────────────────────────────────────────

    def should_stop(self) -> bool:
        """停止旗標比本程序晚出現才算（之前殘留的不算）。"""
        for flag in (STATE_DIR / "stop.flag", STATE_DIR / f"{self.role}.stop"):
            try:
                if flag.stat().st_mtime >= self.started_at:
                    return True
            except FileNotFoundError:
                pass
        return False

    def run(self, once: bool) -> None:
        """主迴圈外層：記錄 pid，結束時收拾。"""
        self.started_at = time.time()
        self.pid_file.write_text(str(os.getpid()))
        try:
            self._loop(once)
        finally:
            self.session.close()
            self.set_presence("offline")  # 最後一個請求：之後再發請求會被視為重新上線
            self.pid_file.unlink(missing_ok=True)
            (STATE_DIR / f"{self.role}.stop").unlink(missing_ok=True)

    def _loop(self, once: bool) -> None:
        """等 mention → 過濾房間 → 處理 → 前進 cursor。"""
        cursor = self.load_cursor()
        failures = 0
        log(self.role, f"等待中（房間 {self.room}，模型 {self.model}）")
        self.set_presence("idle")
        while not self.should_stop():
            try:
                data = self.fetch_after(cursor, WAIT_SECONDS)
            except (urllib.error.URLError, TimeoutError, RuntimeError, OSError) as error:
                log(self.role, f"連不上聊天服務，10 秒後重試：{error}")
                time.sleep(10)
                continue
            if not data.get("mentions"):
                continue
            time.sleep(self.debounce)  # 併入緊接著來的 @
            try:
                more = self.fetch_after(int(data["cursor"]), 0)
                if more.get("mentions"):
                    data["mentions"] += more["mentions"]
                    data["cursor"] = more["cursor"]
            except (urllib.error.URLError, TimeoutError, RuntimeError, OSError) as error:
                log(self.role, f"合併後續 @ 失敗，先處理已收到的：{error}")

            mentions = [m for m in data["mentions"] if self.in_my_room(m)]
            if mentions:
                sender = mentions[-1].get("message", {}).get("senderName", "?")
                log(self.role, f"收到 {len(mentions)} 則 @（最後一則來自 {sender}）")
                if self.handle(mentions):
                    failures = 0
                else:
                    failures += 1
                    if failures < MAX_RETRIES:
                        time.sleep(15)  # 失敗不前進 cursor，稍後重試同一批
                        continue
                    log(self.role, f"連續失敗 {failures} 次，略過這批 @")
                    failures = 0
            cursor = int(data["cursor"])
            self.cursor_file.write_text(str(cursor))
            if once and mentions:
                return
        log(self.role, "收到停止指令，結束")


def main() -> None:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    parser = argparse.ArgumentParser(description="AI 團隊角色執行器")
    parser.add_argument("--role", required=True, help="角色 id（.agent/team/<id>.md，也是聊天室 bot 帳號）")
    parser.add_argument("--once", action="store_true", help="處理一批 mention 後結束")
    args = parser.parse_args()
    RoleRunner(args.role).run(args.once)


if __name__ == "__main__":
    main()
