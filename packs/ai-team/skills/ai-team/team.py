"""AI 團隊（研討會）管理：檢查環境、建立房間、啟動 / 停止各角色執行器。

用法（在專案根目錄）：
    python .agent/capabilities/skills/ai-team/team.py check    # 檢查聊天服務、token、MCP、claude、角色檔
    python .agent/capabilities/skills/ai-team/team.py room     # 建立（或找到）本專案的聊天室，把所有角色 bot 加進去
    python .agent/capabilities/skills/ai-team/team.py start    # 每個角色開一個視窗跑 agent_loop.py
    python .agent/capabilities/skills/ai-team/team.py stop     # 停止本專案的角色執行器
    python .agent/capabilities/skills/ai-team/team.py status   # 列出執行中的角色

設定在 `.agent/ai-team.json`；只用 Python 標準庫。
"""
from __future__ import annotations

import argparse
import json
import os
import shutil
import signal
import subprocess
import sys
import tempfile
import urllib.error
import urllib.request
from pathlib import Path

HERE = Path(__file__).resolve().parent
PROJECT_ROOT = HERE.parents[3]
CONFIG_FILE = PROJECT_ROOT / ".agent" / "ai-team.json"
TEAM_DIR = PROJECT_ROOT / ".agent" / "team"
STATE_DIR = Path(os.environ.get("AI_TEAM_STATE_DIR", Path(tempfile.gettempdir()) / "ai-team" / PROJECT_ROOT.name))
PIDS_FILE = STATE_DIR / "pids.json"


def load_config() -> dict:
    """讀 .agent/ai-team.json（環境變數同 agent_loop.py 可覆寫）。"""
    if not CONFIG_FILE.is_file():
        sys.exit(f"找不到 {CONFIG_FILE}；請先用 Agent 套件安裝 ai-team")
    config = json.loads(CONFIG_FILE.read_text(encoding="utf-8"))
    for key, env_name in (("chat_base_url", "CHAT_BASE_URL"), ("chat_token_dir", "CHAT_TOKEN_DIR"),
                          ("chat_mcp_js", "CHAT_MCP_JS"), ("room", "AI_TEAM_ROOM")):
        if os.environ.get(env_name):
            config[key] = os.environ[env_name]
    config.setdefault("roles", [])
    config.setdefault("host", "lead-designer")
    return config


def read_token(config: dict, role: str) -> str | None:
    """讀角色的 bot token；沒有檔案回傳 None。"""
    token_file = Path(config.get("chat_token_dir", "")) / f"{role}.token"
    return token_file.read_text(encoding="utf-8").strip() if token_file.is_file() else None


def api(config: dict, token: str, method: str, path: str, body: dict | None = None) -> dict:
    """呼叫聊天服務 REST，回傳 data。"""
    data = json.dumps(body or {}).encode("utf-8") if method != "GET" else None
    request = urllib.request.Request(
        config["chat_base_url"].rstrip("/") + path, data=data, method=method,
        headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json"})
    with urllib.request.urlopen(request, timeout=15) as response:
        payload = json.loads(response.read().decode("utf-8"))
    if not payload.get("success"):
        raise RuntimeError(payload.get("error"))
    return payload["data"]


def cmd_check(config: dict) -> int:
    """逐項檢查，回傳問題數。"""
    problems = 0

    def report(ok: bool, text: str) -> None:
        nonlocal problems
        problems += 0 if ok else 1
        print(("  ✅ " if ok else "  ❌ ") + text)

    print(f"專案：{PROJECT_ROOT}　房間：{config.get('room')}")
    report(bool(shutil.which(os.environ.get("CLAUDE_BIN", "claude"))), "claude 執行檔")
    report(Path(config.get("chat_mcp_js", "")).is_file(), f"chat MCP：{config.get('chat_mcp_js')}")
    report(bool(config["roles"]), f"角色清單：{', '.join(config['roles']) or '（空）'}")
    for role in config["roles"]:
        report((TEAM_DIR / f"{role}.md").is_file(), f"角色檔 .agent/team/{role}.md")
        token = read_token(config, role)
        if not token:
            report(False, f"token：{config.get('chat_token_dir')}/{role}.token 不存在"
                          f"（在聊天服務 repo 執行 pnpm bot create --username {role} --display <名稱> --role {role} "
                          f"--out data/bot-tokens/{role}.token）")
            continue
        try:
            me = api(config, token, "GET", "/api/auth/me")
            report(True, f"bot {role} 可登入（{me.get('displayName') or me.get('username')}）")
        except (urllib.error.URLError, RuntimeError) as error:
            report(False, f"bot {role} 無法登入聊天服務 {config.get('chat_base_url')}：{error}")
    print("全部通過" if problems == 0 else f"{problems} 個問題")
    return problems


def cmd_room(config: dict) -> None:
    """找同名房間，沒有就由主持人建立；確保所有角色都在房間內。"""
    host_token = read_token(config, config["host"])
    if not host_token:
        sys.exit(f"缺少主持人 {config['host']} 的 token")
    room_name = config["room"]
    channels = api(config, host_token, "GET", "/api/channels")
    channels = channels if isinstance(channels, list) else channels.get("channels", [])
    room = next((c for c in channels if c.get("name") == room_name), None)
    if room is None:
        room = api(config, host_token, "POST", "/api/channels",
                   {"name": room_name, "description": f"{PROJECT_ROOT.name} AI 團隊", "members": config["roles"]})
        print(f"已建立房間 {room_name}（{room['id']}）")
    else:
        print(f"房間已存在：{room_name}（{room['id']}）")
        for role in config["roles"]:  # 補上後來新增的角色
            token = read_token(config, role)
            if token:
                try:
                    api(config, token, "POST", f"/api/channels/{room['id']}/join")
                except (urllib.error.URLError, RuntimeError):
                    pass  # 已是成員時伺服器可能回錯誤，忽略
    print("真人請在聊天網頁的「探索頻道」加入這個房間，再 @" + config["host"] + " 開題。")


def load_pids() -> dict:
    return json.loads(PIDS_FILE.read_text(encoding="utf-8")) if PIDS_FILE.is_file() else {}


def is_alive(pid: int) -> bool:
    """跨平台檢查程序是否存在。"""
    if os.name == "nt":
        output = subprocess.run(["tasklist", "/FI", f"PID eq {pid}", "/NH"], capture_output=True, text=True).stdout
        return str(pid) in output
    try:
        os.kill(pid, 0)
        return True
    except OSError:
        return False


def cmd_start(config: dict, roles: list[str]) -> None:
    """每個角色啟動一個 agent_loop.py；Windows 開新視窗，其他平台背景執行並寫 log。"""
    STATE_DIR.mkdir(parents=True, exist_ok=True)
    pids = {role: pid for role, pid in load_pids().items() if is_alive(pid)}
    loop = HERE / "agent_loop.py"
    env = dict(os.environ, PYTHONIOENCODING="utf-8")
    for role in roles:
        if role in pids:
            print(f"  {role} 已在執行（pid {pids[role]}）")
            continue
        command = [sys.executable, str(loop), "--role", role]
        if os.name == "nt":
            process = subprocess.Popen(command, cwd=PROJECT_ROOT, env=env,
                                       creationflags=subprocess.CREATE_NEW_CONSOLE)
        else:
            log = open(STATE_DIR / f"{role}.log", "a", encoding="utf-8")
            process = subprocess.Popen(command, cwd=PROJECT_ROOT, env=env, stdout=log, stderr=subprocess.STDOUT,
                                       start_new_session=True)
        pids[role] = process.pid
        print(f"  已啟動 {role}（pid {process.pid}）")
    PIDS_FILE.write_text(json.dumps(pids, indent=2), encoding="utf-8")


def cmd_stop() -> None:
    """停止本專案記錄在 pids.json 的執行器。"""
    for role, pid in load_pids().items():
        if not is_alive(pid):
            continue
        if os.name == "nt":
            subprocess.run(["taskkill", "/PID", str(pid), "/T", "/F"], capture_output=True)
        else:
            os.kill(pid, signal.SIGTERM)
        print(f"  已停止 {role}（pid {pid}）")
    PIDS_FILE.unlink(missing_ok=True)


def cmd_status() -> None:
    pids = load_pids()
    if not pids:
        print("沒有執行中的角色")
    for role, pid in pids.items():
        print(f"  {role}：{'執行中' if is_alive(pid) else '已結束'}（pid {pid}）")


def main() -> None:
    parser = argparse.ArgumentParser(description="AI 團隊（研討會）管理")
    parser.add_argument("command", choices=["check", "room", "start", "stop", "status"])
    parser.add_argument("--roles", nargs="*", help="只操作指定角色（start 用；預設 ai-team.json 的 roles）")
    args = parser.parse_args()
    config = load_config()
    if args.command == "check":
        sys.exit(1 if cmd_check(config) else 0)
    if args.command == "room":
        cmd_room(config)
    elif args.command == "start":
        cmd_start(config, args.roles or config["roles"])
    elif args.command == "stop":
        cmd_stop()
    else:
        cmd_status()


if __name__ == "__main__":
    main()
