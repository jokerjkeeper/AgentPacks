"""AI 團隊（研討會）管理：檢查環境、建立房間、啟動 / 停止角色執行器、管理角色 bot。

用法（在專案根目錄）：
    python .agent/capabilities/skills/ai-team/team.py check                 # 檢查聊天服務、token、MCP、claude、角色檔
    python .agent/capabilities/skills/ai-team/team.py room [--roles a b]    # 建立（或找到）房間，把角色 bot 加進去
    python .agent/capabilities/skills/ai-team/team.py start [--roles a b]   # 開「AI 團隊」視窗：控制台＋每個角色一個窗格
    python .agent/capabilities/skills/ai-team/team.py watch                 # 控制台：房間有新 bot 加入就開它的窗格，被移出就停掉
    python .agent/capabilities/skills/ai-team/team.py stop [--roles a b]    # 停止（不帶角色 = 全部）
    python .agent/capabilities/skills/ai-team/team.py status                # 列出角色：角色檔、token、在房間、執行中

    python .agent/capabilities/skills/ai-team/team.py bot-create <id> --display <名稱>   # 建 bot 帳號＋token，加進 roles
    python .agent/capabilities/skills/ai-team/team.py bot-add <id>                       # 把 bot 加進房間並啟動
    python .agent/capabilities/skills/ai-team/team.py bot-remove <id>                    # 停止、移出房間、從 roles 拿掉

視窗：Windows 有 Windows Terminal（wt）時，全部角色放在同一個視窗的分割窗格；沒有 wt 時每個角色一個主控台視窗；
其他平台背景執行並寫 log（狀態目錄 <角色>.log）。設定在 `.agent/ai-team.json`；只用 Python 標準庫。
"""
from __future__ import annotations

import argparse
import json
import math
import os
import shutil
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime
from pathlib import Path

HERE = Path(__file__).resolve().parent
PROJECT_ROOT = HERE.parents[3]
CONFIG_FILE = PROJECT_ROOT / ".agent" / "ai-team.json"
TEAM_DIR = PROJECT_ROOT / ".agent" / "team"
STATE_DIR = Path(os.environ.get("AI_TEAM_STATE_DIR", Path(tempfile.gettempdir()) / "ai-team" / PROJECT_ROOT.name))
STOP_FLAG = STATE_DIR / "stop.flag"
WATCH_PID = STATE_DIR / "watch.pid"
WATCH_INTERVAL = 10  # 控制台檢查房間成員的間隔（秒）
WINDOW_NAME = f"ai-team-{PROJECT_ROOT.name}"
ROLE_ID_CHARS = set("abcdefghijklmnopqrstuvwxyz0123456789-_")


# ── 設定與聊天服務 ────────────────────────────────────────────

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


def save_roles(roles: list[str]) -> None:
    """只改 ai-team.json 的 roles，其他鍵與順序保留。"""
    raw = json.loads(CONFIG_FILE.read_text(encoding="utf-8"))
    raw["roles"] = roles
    CONFIG_FILE.write_text(json.dumps(raw, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def token_path(config: dict, role: str) -> Path:
    return Path(config.get("chat_token_dir", "")) / f"{role}.token"


def read_token(config: dict, role: str) -> str | None:
    """讀角色的 bot token；沒有檔案回傳 None。"""
    path = token_path(config, role)
    return path.read_text(encoding="utf-8").strip() if path.is_file() else None


def api(config: dict, token: str, method: str, path: str, body: dict | None = None) -> dict | list:
    """呼叫聊天服務 REST，回傳 data。"""
    data = json.dumps(body or {}).encode("utf-8") if method != "GET" else None
    request = urllib.request.Request(
        config["chat_base_url"].rstrip("/") + path, data=data, method=method,
        headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(request, timeout=15) as response:
            payload = json.loads(response.read().decode("utf-8"))
    except urllib.error.HTTPError as error:
        payload = json.loads(error.read().decode("utf-8") or "{}")
    if not payload.get("success"):
        raise RuntimeError(payload.get("error"))
    return payload.get("data")


def host_token(config: dict) -> str:
    token = read_token(config, config["host"])
    if not token:
        sys.exit(f"缺少主持人 {config['host']} 的 token（{token_path(config, config['host'])}）")
    return token


def find_room(config: dict, token: str) -> dict | None:
    """在 token 所屬帳號的頻道裡找本專案房間（名稱或 id）。"""
    channels = api(config, token, "GET", "/api/channels")
    channels = channels if isinstance(channels, list) else channels.get("channels", [])
    return next((c for c in channels if config["room"] in (c.get("name"), c.get("id"))), None)


def room_members(config: dict, token: str, room_id: str) -> list[dict]:
    detail = api(config, token, "GET", f"/api/channels/{urllib.parse.quote(room_id)}")
    return detail.get("members", [])


def join_room(config: dict, role: str, room_id: str) -> bool:
    """把 bot 加進房間：優先由主持人用成員 API 加（網頁成員清單會即時更新），舊版聊天服務退回 bot 自己 join。"""
    room_path = f"/api/channels/{urllib.parse.quote(room_id)}"
    if role != config["host"]:
        try:
            api(config, host_token(config), "POST", f"{room_path}/members", {"usernames": [role]})
            return True
        except RuntimeError as error:
            if "NOT_FOUND" not in str(error) and "404" not in str(error):
                print(f"  ⚠ 用成員 API 加入 {role} 失敗，改由 bot 自己加入：{error}")
    token = read_token(config, role)
    if not token:
        print(f"  ❌ {role} 沒有 token，無法加入房間")
        return False
    try:
        api(config, token, "POST", f"{room_path}/join")
    except RuntimeError as error:
        if "CONFLICT" not in str(error) and "already" not in str(error).lower():
            print(f"  ❌ {role} 加入房間失敗：{error}")
            return False
    return True


def leave_room(config: dict, role: str, room_id: str) -> None:
    """把 bot 移出房間：優先用成員 API（網頁即時更新），失敗退回 bot 自己 leave。"""
    room_path = f"/api/channels/{urllib.parse.quote(room_id)}"
    token = host_token(config)
    try:
        member = next((m for m in room_members(config, token, room_id) if m.get("username") == role), None)
        if member is None:
            return
        api(config, token, "DELETE", f"{room_path}/members/{urllib.parse.quote(member['userId'])}")
        return
    except RuntimeError as error:
        print(f"  ⚠ 用成員 API 移除 {role} 失敗，改由 bot 自己離開：{error}")
    bot_token = read_token(config, role)
    if bot_token:
        api(config, bot_token, "POST", f"{room_path}/leave")


# ── 執行器程序 ────────────────────────────────────────────────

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


def running_pid(name: str) -> int | None:
    """讀 <name>.pid（執行器自己寫的）；程序還在才回傳。"""
    pid_file = STATE_DIR / f"{name}.pid"
    if not pid_file.is_file():
        return None
    try:
        pid = int(pid_file.read_text().strip())
    except ValueError:
        return None
    return pid if is_alive(pid) else None


def recently_started(role: str, seconds: int = 30) -> bool:
    """剛被 launch 過（執行器可能還沒寫 pid），避免控制台與 bot-add 重複啟動。"""
    marker = STATE_DIR / f"{role}.starting"
    return marker.is_file() and time.time() - marker.stat().st_mtime < seconds


def terminal_mode(config: dict) -> str:
    """wt（Windows Terminal 分割窗格）、console（每個角色一個視窗）或 background。"""
    wanted = config.get("terminal", "auto")
    if wanted != "auto":
        return wanted
    if os.name != "nt":
        return "background"
    return "wt" if shutil.which("wt") else "console"


def loop_command(role: str) -> list[str]:
    return [sys.executable, "-X", "utf8", str(HERE / "agent_loop.py"), "--role", role]


def watch_command() -> list[str]:
    return [sys.executable, "-X", "utf8", str(HERE / "team.py"), "watch"]


def wt_pane(title: str, command: list[str]) -> list[str]:
    """wt 子命令的共用參數：起始目錄、標題、命令。"""
    return ["-d", str(PROJECT_ROOT), "--title", title, "--suppressApplicationTitle", *command]


LAYOUT_FILE = STATE_DIR / "layout.json"  # wt 視窗裡各窗格的 id 與位置（相對比例），加窗格時挑最大的切
PANE_ASPECT = 2.0  # 窗格寬高比換算（字元格高約為寬的兩倍）


def split_rect(rect: dict, direction: str, size: float) -> tuple[dict, dict]:
    """模擬 wt 的 split-pane：回傳（原窗格剩下的、新窗格）。-V 新窗格在右，-H 新窗格在下。"""
    x, y, w, h = rect["x"], rect["y"], rect["w"], rect["h"]
    if direction == "-V":
        return dict(rect, w=w * (1 - size)), {"x": x + w * (1 - size), "y": y, "w": w * size, "h": h}
    return dict(rect, h=h * (1 - size)), {"x": x, "y": y + h * (1 - size), "w": w, "h": h * size}


def wt_split_args(target: int, direction: str, size: float, title: str, command: list[str]) -> list[str]:
    """先 focus 指定 id 的窗格再切（不依賴 wt 切完後焦點落在哪）。"""
    return [";", "focus-pane", "-t", str(target), ";", "sp", direction, "-s", f"{size:.3f}", *wt_pane(title, command)]


def wt_layout(panes: list[tuple[str, list[str]]]) -> list[str]:
    """開新分頁，把窗格排成格狀（3 格以內一排，以上兩排、上排較多），並記下版面。"""
    count = len(panes)
    rows = [panes] if count <= 3 else [panes[:math.ceil(count / 2)], panes[math.ceil(count / 2):]]
    args = ["wt", "-w", WINDOW_NAME, "nt", "--tabColor", "#3a6ea5", *wt_pane(*panes[0])]
    layout = [{"id": 0, "title": panes[0][0], "x": 0.0, "y": 0.0, "w": 1.0, "h": 1.0}]

    def add(target: int, direction: str, size: float, pane: tuple[str, list[str]]) -> int:
        keep, new = split_rect(layout[target], direction, size)
        layout[target].update(keep)
        new_id = len(layout)
        layout.append({"id": new_id, "title": pane[0], **new})
        args.extend(wt_split_args(target, direction, size, *pane))
        return new_id

    row_heads = [0]
    if len(rows) == 2:
        row_heads.append(add(0, "-H", 0.5, rows[1][0]))
    for head, row in zip(row_heads, rows):
        current = head
        for index in range(1, len(row)):
            remaining = len(row) - index  # 新窗格拿走剩下的 n/(n+1)，最後每格一樣寬
            current = add(current, "-V", remaining / (remaining + 1), row[index])
    LAYOUT_FILE.write_text(json.dumps(layout, ensure_ascii=False, indent=1), encoding="utf-8")
    return args


def wt_add_pane(title: str, command: list[str]) -> list[str]:
    """在已開著的視窗加一格：切開目前最大的窗格（寬的左右切、高的上下切）。"""
    layout = json.loads(LAYOUT_FILE.read_text(encoding="utf-8")) if LAYOUT_FILE.is_file() else []
    if not layout:
        return ["wt", "-w", WINDOW_NAME, "sp", "-V", *wt_pane(title, command)]
    # 最大的窗格；一樣大時切最後開的那格，控制台不切
    candidates = [pane for pane in layout if pane["title"] != "控制台"] or layout
    target = max(candidates, key=lambda pane: (round(pane["w"] * pane["h"], 4), pane["id"]))
    direction = "-V" if target["w"] * PANE_ASPECT >= target["h"] else "-H"
    keep, new = split_rect(target, direction, 0.5)
    target.update(keep)
    layout.append({"id": len(layout), "title": title, **new})
    LAYOUT_FILE.write_text(json.dumps(layout, ensure_ascii=False, indent=1), encoding="utf-8")
    return ["wt", "-w", WINDOW_NAME, *wt_split_args(target["id"], direction, 0.5, title, command)[1:]]


def launch(config: dict, roles: list[str], with_watch: bool) -> None:
    """啟動指定角色（已在跑的略過）；wt 模式第一次啟動時連同控制台一起開。"""
    STATE_DIR.mkdir(parents=True, exist_ok=True)
    STOP_FLAG.unlink(missing_ok=True)
    pending = []
    for role in roles:
        pid = running_pid(role)
        if pid or recently_started(role):
            print(f"  {role} 已在執行{f'（pid {pid}）' if pid else '（剛啟動）'}")
        else:
            (STATE_DIR / f"{role}.stop").unlink(missing_ok=True)
            (STATE_DIR / f"{role}.starting").write_text(str(time.time()))
            pending.append(role)
    mode = terminal_mode(config)
    env = dict(os.environ, PYTHONIOENCODING="utf-8")

    if mode == "wt":
        panes = [(role, loop_command(role)) for role in pending]
        if with_watch and not running_pid("watch"):
            panes.insert(0, ("控制台", watch_command()))
        if not panes:
            return
        if running_pid("watch"):  # 視窗已開著：逐一切開最大的窗格
            for pane in panes:
                subprocess.run(wt_add_pane(*pane), cwd=PROJECT_ROOT, env=env)
                time.sleep(1)
            print(f"  已在 Windows Terminal 視窗「{WINDOW_NAME}」加開：{', '.join(title for title, _ in panes)}")
            return
        args = wt_layout(panes)
        subprocess.Popen(args, cwd=PROJECT_ROOT, env=env)
        print(f"  已在 Windows Terminal 視窗「{WINDOW_NAME}」開啟：{', '.join(title for title, _ in panes)}")
        return

    for role in pending:
        if mode == "console":
            subprocess.Popen(loop_command(role), cwd=PROJECT_ROOT, env=env,
                             creationflags=subprocess.CREATE_NEW_CONSOLE)
        else:
            log_file = open(STATE_DIR / f"{role}.log", "a", encoding="utf-8")
            subprocess.Popen(loop_command(role), cwd=PROJECT_ROOT, env=env, stdout=log_file,
                             stderr=subprocess.STDOUT, start_new_session=True)
        print(f"  已啟動 {role}")


def stop_roles(roles: list[str] | None, wait_seconds: int = 40) -> None:
    """請執行器自行結束（寫停止旗標，等它處理完手上的事）；逾時才強制結束。"""
    STATE_DIR.mkdir(parents=True, exist_ok=True)
    if roles is None:
        STOP_FLAG.write_text("stop")
        names = [p.stem for p in STATE_DIR.glob("*.pid")]
    else:
        for role in roles:
            (STATE_DIR / f"{role}.stop").write_text("stop")
        names = roles
    targets = {name: pid for name in names if (pid := running_pid(name))}
    if not targets:
        print("沒有執行中的角色")
        return
    print(f"通知停止：{', '.join(targets)}（最多等 {wait_seconds} 秒，正在發言的會先講完）")
    deadline = time.time() + wait_seconds
    while time.time() < deadline and any(is_alive(pid) for pid in targets.values()):
        time.sleep(2)
    for name, pid in targets.items():
        if is_alive(pid):
            if os.name == "nt":
                subprocess.run(["taskkill", "/PID", str(pid), "/T", "/F"], capture_output=True)
            else:
                os.kill(pid, 15)
            (STATE_DIR / f"{name}.pid").unlink(missing_ok=True)
            print(f"  強制結束 {name}（pid {pid}）")
        else:
            print(f"  已停止 {name}")


# ── 指令 ──────────────────────────────────────────────────────

def cmd_check(config: dict) -> int:
    """逐項檢查，回傳問題數。"""
    problems = 0

    def report(ok: bool, text: str) -> None:
        nonlocal problems
        problems += 0 if ok else 1
        print(("  ✅ " if ok else "  ❌ ") + text)

    print(f"專案：{PROJECT_ROOT}　房間：{config.get('room')}　視窗：{terminal_mode(config)}")
    report(bool(shutil.which(os.environ.get("CLAUDE_BIN", "claude"))), "claude 執行檔")
    report(Path(config.get("chat_mcp_js", "")).is_file(), f"chat MCP：{config.get('chat_mcp_js')}")
    report(bool(config["roles"]), f"角色清單：{', '.join(config['roles']) or '（空）'}")
    for role in config["roles"]:
        report((TEAM_DIR / f"{role}.md").is_file(), f"角色檔 .agent/team/{role}.md")
        token = read_token(config, role)
        if not token:
            report(False, f"{role} 沒有 bot 帳號 / token（/bot create {role}）")
            continue
        try:
            me = api(config, token, "GET", "/api/auth/me")
            report(True, f"bot {role} 可登入（{me.get('displayName') or me.get('username')}）")
        except (urllib.error.URLError, RuntimeError, OSError) as error:
            report(False, f"bot {role} 無法登入聊天服務 {config.get('chat_base_url')}：{error}")
    print("全部通過" if problems == 0 else f"{problems} 個問題")
    return problems


def cmd_room(config: dict, roles: list[str]) -> None:
    """找同名房間，沒有就由主持人建立；確保指定角色都在房間內。"""
    token = host_token(config)
    if config["host"] not in roles:
        roles = [config["host"], *roles]
    room = find_room(config, token)
    if room is None:
        room = api(config, token, "POST", "/api/channels",
                   {"name": config["room"], "description": f"{PROJECT_ROOT.name} AI 團隊", "members": roles})
        print(f"已建立房間 {config['room']}（{room['id']}），成員：{', '.join(roles)}")
    else:
        print(f"房間已存在：{config['room']}（{room['id']}）")
        for role in roles:
            join_room(config, role, room["id"])
    print("真人請在聊天網頁的「探索頻道」加入這個房間，再 @" + config["host"] + " 開題。")


def cmd_watch(config: dict) -> None:
    """控制台：每隔幾秒看房間成員；有角色檔的 bot 進房就啟動，被移出就停止。"""
    WATCH_PID.parent.mkdir(parents=True, exist_ok=True)
    WATCH_PID.write_text(str(os.getpid()))
    token = host_token(config)
    print(f"AI 團隊控制台　專案 {PROJECT_ROOT.name}　房間 {config['room']}")
    print("房間有新 bot（且有 .agent/team/<id>.md）加入會自動開窗格；bot 被移出房間會停掉它。關閉：team.py stop")
    known: set[str] | None = None
    try:
        started_at = time.time()
        while not (STOP_FLAG.exists() and STOP_FLAG.stat().st_mtime >= started_at):
            try:
                room = find_room(config, token)
                members = room_members(config, token, room["id"]) if room else []
            except (urllib.error.URLError, RuntimeError, OSError) as error:
                print(f"{datetime.now():%H:%M:%S} 連不上聊天服務：{error}", flush=True)
                time.sleep(WATCH_INTERVAL)
                continue
            bots = {m["username"] for m in members if m.get("isBot") and (TEAM_DIR / f"{m['username']}.md").is_file()}
            if known is not None:
                joined = sorted(bots - known)
                for role in joined:
                    print(f"{datetime.now():%H:%M:%S} {role} 進入房間", flush=True)
                for role in sorted(known - bots):
                    print(f"{datetime.now():%H:%M:%S} {role} 離開房間，停止它", flush=True)
                    (STATE_DIR / f"{role}.stop").write_text("stop")
                # 只啟動「新進房」的 bot：啟動失敗或被手動停掉的不會一直被重開
                to_start = [role for role in joined
                            if read_token(config, role) and not running_pid(role) and not recently_started(role)]
                if to_start:
                    launch(config, to_start, with_watch=False)
            known = bots
            time.sleep(WATCH_INTERVAL)
    finally:
        WATCH_PID.unlink(missing_ok=True)


def cmd_status(config: dict) -> None:
    """列出 roles 與房間內 bot 的狀態。"""
    in_room: set[str] = set()
    try:
        token = host_token(config)
        room = find_room(config, token)
        if room:
            in_room = {m["username"] for m in room_members(config, token, room["id"])}
    except (urllib.error.URLError, RuntimeError, OSError, SystemExit) as error:
        print(f"（讀不到房間成員：{error}）")
    watch = running_pid("watch")
    print(f"房間 {config['room']}　控制台：{'執行中' if watch else '未執行'}")
    names = list(dict.fromkeys([*config["roles"], *sorted(p.stem for p in TEAM_DIR.glob('*.md') if p.stem != 'README')]))
    print(f"  {'角色':<18}{'在 roles':<10}{'角色檔':<8}{'token':<8}{'在房間':<8}執行")
    for name in names:
        pid = running_pid(name)
        flags = ["✓" if name in config["roles"] else "", "✓" if (TEAM_DIR / f"{name}.md").is_file() else "✗",
                 "✓" if token_path(config, name).is_file() else "✗", "✓" if name in in_room else ""]
        print(f"  {name:<18}{flags[0]:<10}{flags[1]:<8}{flags[2]:<8}{flags[3]:<8}{f'pid {pid}' if pid else ''}")


def chat_repo(config: dict) -> Path:
    """聊天服務 repo 根目錄：設定 chat_repo，或從 token 目錄（<repo>/apps/backend/data/bot-tokens）推回。"""
    if config.get("chat_repo"):
        return Path(config["chat_repo"])
    token_dir = Path(config.get("chat_token_dir", ""))
    if token_dir.parts[-4:] == ("apps", "backend", "data", "bot-tokens"):
        return token_dir.parents[3]
    sys.exit("找不到聊天服務 repo：請在 .agent/ai-team.json 設定 chat_repo")


def check_role_id(role: str) -> None:
    if not role or not set(role) <= ROLE_ID_CHARS:
        sys.exit(f"角色 id 只能用小寫英數、- 和 _：{role}")


def cmd_bot_create(config: dict, role: str, display: str) -> None:
    """在聊天服務建 bot 帳號並寫 token，再把角色加進 roles。"""
    check_role_id(role)
    if not (TEAM_DIR / f"{role}.md").is_file():
        print(f"  ⚠ 還沒有角色檔 .agent/team/{role}.md（執行器需要它）")
    if token_path(config, role).is_file():
        print(f"  {role} 已有 token，略過建立帳號")
    else:
        pnpm = shutil.which("pnpm")
        if not pnpm:
            sys.exit("找不到 pnpm（建立 bot 要在聊天服務 repo 執行 pnpm bot create）")
        command = [pnpm, "bot", "create", "--username", role, "--display", display or role, "--role", role,
                   "--out", str(token_path(config, role))]
        result = subprocess.run(command, cwd=chat_repo(config), capture_output=True, text=True,
                                encoding="utf-8", errors="replace")
        if result.returncode != 0 or not token_path(config, role).is_file():
            sys.exit(f"建立 bot 失敗：{(result.stderr or result.stdout).strip()[-600:]}")
        print(f"  已建立 bot {role}（{display or role}），token：{token_path(config, role)}")
    if role not in config["roles"]:
        save_roles([*config["roles"], role])
        print(f"  已加進 .agent/ai-team.json 的 roles")


def cmd_bot_add(config: dict, role: str) -> None:
    """把 bot 加進房間；控制台在跑就交給它開窗格，否則直接啟動。"""
    check_role_id(role)
    for need, text in (((TEAM_DIR / f"{role}.md").is_file(), f"角色檔 .agent/team/{role}.md"),
                       (token_path(config, role).is_file(), f"bot 帳號（/bot create {role}）")):
        if not need:
            sys.exit(f"缺少{text}")
    room = find_room(config, host_token(config))
    if room is None:
        sys.exit(f"房間 {config['room']} 還不存在，先跑 room")
    if join_room(config, role, room["id"]):
        print(f"  {role} 已在房間 {config['room']}")
    if role not in config["roles"]:
        save_roles([*config["roles"], role])
    launch(config, [role], with_watch=False)


def cmd_bot_remove(config: dict, role: str) -> None:
    """停止角色、讓 bot 離開房間、從 roles 拿掉（帳號與角色檔保留）。"""
    stop_roles([role])
    room = find_room(config, host_token(config))
    if room:
        try:
            leave_room(config, role, room["id"])
            print(f"  {role} 已離開房間")
        except (urllib.error.URLError, RuntimeError, OSError) as error:
            print(f"  {role} 離開房間失敗：{error}")
    if role in config["roles"]:
        save_roles([r for r in config["roles"] if r != role])
        print("  已從 roles 拿掉（bot 帳號與角色檔保留）")


def main() -> None:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    parser = argparse.ArgumentParser(description="AI 團隊（研討會）管理")
    parser.add_argument("command", choices=["check", "room", "start", "watch", "stop", "status",
                                            "bot-create", "bot-add", "bot-remove"])
    parser.add_argument("role", nargs="?", help="bot-* 指令的角色 id")
    parser.add_argument("--roles", nargs="*", help="只操作指定角色（預設 ai-team.json 的 roles）")
    parser.add_argument("--display", default="", help="bot-create：聊天室顯示名稱")
    args = parser.parse_args()
    config = load_config()
    roles = args.roles or config["roles"]
    if args.command.startswith("bot-") and not args.role:
        sys.exit(f"{args.command} 需要角色 id")

    if args.command == "check":
        sys.exit(1 if cmd_check(config) else 0)
    elif args.command == "room":
        cmd_room(config, roles)
    elif args.command == "start":
        launch(config, roles, with_watch=True)
    elif args.command == "watch":
        cmd_watch(config)
    elif args.command == "stop":
        stop_roles(args.roles or None)
    elif args.command == "status":
        cmd_status(config)
    elif args.command == "bot-create":
        cmd_bot_create(config, args.role, args.display)
    elif args.command == "bot-add":
        cmd_bot_add(config, args.role)
    else:
        cmd_bot_remove(config, args.role)


if __name__ == "__main__":
    main()
