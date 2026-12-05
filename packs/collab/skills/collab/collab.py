#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""TaskHub 協作動態 — collab skill 的腳本（hook + CLI + 背景守護）。

母版在 AgentPacks `packs/collab/skills/collab/`；各專案放在 `.agent/capabilities/skills/collab/`，
git pull 就能用，不需要每人安裝。只用標準庫（Python 3.8+）。

**回報的是「這次要做什麼」，不是本機 git 狀態**：
  - 範圍（scope）由 AI 理解需求後宣告：feature「模組/功能」或模組名，取自專案的受控詞表
    （HSLR：agent/state/features.json，程式 wiki 與 wiki-game 共用同一套 key；模組層＝.agent/spec/modules.json）
  - 另外只記這個 session 裡 Claude 實際改過的檔（用 modules.json 的 path_hints 歸到模組），
    兩邊改到同一個檔才會在改之前跳確認。

**主動開啟制**：
  - skill 的 hook 寫在 SKILL.md frontmatter，只有該 session 呼叫過 /collab 才會掛上；
  - 掛上後還要 `start` 建立本機狀態才會回報（`end` 之後又回到休眠）。
  - `start` 會在背景起一個守護程序盯著 Claude 主程序（CLAUDE_PID），Claude 關掉就自動 end。

連線設定：環境變數 COLLAB_URL、COLLAB_TOKEN，或 <repo>/.claude/api.conf 的 WEPAGES_URL、WEPAGES_TOKEN。
身分：TaskHub 帳號（token）+ git config user.name；身份別（程式/企劃…）取自 AGENT_ROLE 或 .agent/role.local。
COLLAB_ON_CONFLICT：ask（同檔衝突時跳確認，預設）/ deny（直接擋下）/ warn（只提醒 AI）

用法（在 repo 內執行）：
  python collab.py start [--summary "一句話"] [--feature 模組/功能 ...] [--module 模組 ...]
  python collab.py scope --summary "一句話" --feature 模組/功能 [--feature ...] [--add]
  python collab.py features [關鍵詞 ...]      ← 列出可用的 feature（宣告範圍前先查）
  python collab.py end
  python collab.py register                ← 只登記 repo 與功能清單到 TaskHub（不開啟）
  python collab.py status
  python collab.py check [--feature 模組/功能] [路徑 ...]
  python collab.py claim "標題" --feature 模組/功能 [--module 模組] [--path 路徑] [--task 123]
  python collab.py hook                     ← skill hook 用（stdin 為事件 JSON）
  python collab.py watch <session> <pid>    ← start 自動起的背景守護

任何錯誤（伺服器沒開、沒網路、不在 git repo）在 hook 模式都安靜放行，絕不卡住工作。
"""
import json
import os
import re
import shlex
import socket
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request

HTTP_TIMEOUT = 3
HEARTBEAT = 180          # 秒：背景守護回報「還在」的間隔
WATCH_POLL = 15          # 秒：背景守護檢查 Claude 是否還在的間隔
PENDING_TTL = 3600       # 秒：拿不到 session id 時，start 的暫存狀態等 hook 認領的期限
EDIT_TOOLS = ('Edit', 'Write', 'MultiEdit', 'NotebookEdit')
TAG = '【協作動態】'
DEBUG = bool(os.environ.get('COLLAB_DEBUG'))
STATE_DIR = os.path.join(os.path.expanduser('~'), '.claude', 'collab', 'sessions')
SCRIPT = os.path.abspath(__file__)
MODULES_JSON = os.path.join('.agent', 'spec', 'modules.json')
FEATURES_JSON = os.path.join('agent', 'state', 'features.json')
INDEX_MD = os.path.join('wiki-game', '_INDEX.md')
ROLES_JSON = os.path.join('.agent', 'roles.json')
CMD = 'python .agent/capabilities/skills/collab/collab.py'


def log(msg):
    if DEBUG:
        sys.stderr.write(f'[collab] {msg}\n')


def _read_json(path):
    try:
        with open(path, encoding='utf-8') as f:
            return json.load(f)
    except (OSError, ValueError, TypeError):
        return None


# ==================== git / 專案 ====================

def git(cwd, *args):
    try:
        r = subprocess.run(['git', '-C', cwd, *args], capture_output=True, timeout=10,
                           creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
    except (OSError, subprocess.TimeoutExpired):
        return None
    if r.returncode != 0:
        return None
    return r.stdout.decode('utf-8', errors='replace')


def _project_root(start, git_top):
    """專案根目錄：從 start 往上找到 git 根為止，第一個有 .agent/ 或 .claude/api.conf 的目錄；
    都沒有就用 git 根。monorepo 子專案（例如 Program/wepages）因此讀得到自己的 api.conf 與詞表。"""
    g = os.path.normcase(os.path.normpath(git_top))
    d = os.path.normpath(os.path.abspath(start))
    if not (os.path.normcase(d) == g or os.path.normcase(d).startswith(g.rstrip('\\/') + os.sep)):
        return os.path.normpath(git_top)
    while True:
        if os.path.isdir(os.path.join(d, '.agent')) or os.path.isfile(os.path.join(d, '.claude', 'api.conf')):
            return d
        if os.path.normcase(d) == g:
            return d
        parent = os.path.dirname(d)
        if parent == d:
            return os.path.normpath(git_top)
        d = parent


def repo_info(cwd):
    """top = 專案根目錄（讀設定、詞表、算相對路徑都用它）；git_top = git 根。
    子專案的 repo 身分 = remote + 子目錄（例如 github.com/x/prg/wepages），不跟同 repo 其他子專案混在一起。"""
    git_top = git(cwd, 'rev-parse', '--show-toplevel')
    if not git_top:
        return None
    git_top = os.path.normpath(git_top.strip())
    top = _project_root(cwd, git_top)
    remote = (git(git_top, 'remote', 'get-url', 'origin') or '').strip()
    if not remote:
        remotes = (git(git_top, 'remote') or '').split()
        if remotes:
            remote = (git(git_top, 'remote', 'get-url', remotes[0]) or '').strip()
    sub = os.path.relpath(top, git_top).replace('\\', '/')
    if sub not in ('', '.') and remote:
        remote = re.sub(r'\.git/?$', '', remote.rstrip('/')) + '/' + sub
    return {'top': top, 'git_top': git_top, 'remote': remote, 'name': os.path.basename(top.rstrip('/\\'))}


def repo_ref(info):
    """給 API 的 repo 參數：有 remote 用 remote，否則 local/<資料夾名>（與伺服器正規化一致）。"""
    return info['remote'] or ('local/' + info['name'])


def actor_of(top):
    return ((git(top, 'config', 'user.name') or '').strip()
            or os.environ.get('USERNAME') or os.environ.get('USER') or '')[:60]


def role_of(top):
    """身份別名稱（程式/企劃…）：AGENT_ROLE ＞ .agent/role.local，對照 .agent/roles.json。"""
    rid = os.environ.get('AGENT_ROLE', '').strip()
    if not rid:
        try:
            with open(os.path.join(top, '.agent', 'role.local'), encoding='utf-8') as f:
                rid = f.read().strip()
        except OSError:
            rid = ''
    roles = ((_read_json(os.path.join(top, ROLES_JSON)) or {}).get('roles') or {})
    return (roles.get(rid) or {}).get('name') or rid


def rel_path(top, path):
    """工具給的絕對路徑 → repo 相對路徑（Windows 不分大小寫、統一 /）。不在 repo 內回 None。"""
    if not path:
        return None
    p = os.path.normpath(path if os.path.isabs(path) else os.path.join(top, path))
    t = os.path.normpath(top)
    pc, tc = os.path.normcase(p), os.path.normcase(t)
    if pc != tc and not pc.startswith(tc.rstrip('\\/') + os.sep):
        return None
    return os.path.relpath(p, t).replace('\\', '/')


# ==================== 受控詞表：模組 / feature ====================

def load_modules(top):
    d = _read_json(os.path.join(top, MODULES_JSON)) or {}
    return d.get('modules') or [], (d.get('fallback') or {}).get('name') or '其他'


def module_for(top, path):
    """檔案路徑 → 模組名（modules.json）。沒有詞表的專案回 None（交給伺服器的模塊規則）。"""
    mods, fallback = load_modules(top)
    if not mods:
        return None
    low = '/' + path.lower()
    parts = path.split('/')
    if len(parts) > 2 and parts[0] == 'wiki-game':          # wiki-game/<模組 key>/...
        for m in mods:
            if m.get('key') == parts[1]:
                return m['name']
    base = parts[-1]
    if base.startswith('主題-'):                            # wiki/主題-<模組>[-功能].md
        head = base[3:].rsplit('.', 1)[0]
        for m in mods:
            if head == m['name'] or head.startswith(m['name'] + '-'):
                return m['name']
    for m in mods:                                          # path_hints：陣列順序＝優先序
        if any(h and h.lower() in low for h in m.get('path_hints') or []):
            return m['name']
    return fallback


def _index_features(top):
    """wiki-game/_INDEX.md（sind design 產生的模組樹）→ [(模組, 功能 or None, 別名)]。
    第一層縮排＝模組、第二層＝功能（全形空白縮排）；更深的層級略過。"""
    try:
        with open(os.path.join(top, INDEX_MD), encoding='utf-8') as f:
            lines = f.read().splitlines()
    except OSError:
        return []
    out, cur = [], None
    for line in lines:
        cols = [c for c in line.split('|')]
        if len(cols) < 4 or not line.startswith('|') or cols[1].strip() in ('id', '---', ''):
            continue
        raw = cols[2].strip(' 	')
        depth = len(raw) - len(raw.lstrip('　'))
        name = raw.strip().strip('　').strip()
        aliases = [a.strip() for a in re.split(r'[、,，]', cols[3]) if a.strip()]
        if depth == 1:
            cur = name
            out.append((cur, None, aliases))
        elif depth == 2 and cur:
            out.append((cur, name, aliases))
    return out


def load_features(top):
    """{模組: [功能, ...]}, {模組: [別名]}。
    來源取聯集：.agent/spec/modules.json（模組）、agent/state/features.json（程式 wiki）、
    wiki-game/_INDEX.md（設計模組樹，與程式 wiki 同一套「模組/功能」名稱）。"""
    mods, _ = load_modules(top)
    out = {m['name']: [] for m in mods}
    aliases = {m['name']: list(m.get('aliases') or []) for m in mods}
    keys = list(((_read_json(os.path.join(top, FEATURES_JSON)) or {}).get('features') or {}))
    for key in keys:
        mod, _, name = key.partition('/')
        if name:
            out.setdefault(mod, []).append(name)
    for mod, name, als in _index_features(top):
        out.setdefault(mod, [])
        if name and name not in out[mod]:
            out[mod].append(name)
        if not name:
            aliases.setdefault(mod, [])
            aliases[mod] += [a for a in als if a not in aliases[mod]]
    return out, aliases


def normalize_scope(top, items):
    """宣告的範圍對照詞表：完全相符保留；模組名大小寫/別名修正；不認得的回報給 AI。"""
    feats, aliases = load_features(top)
    if not feats:
        return [x for x in items if x], []
    all_feats = {f'{m}/{n}' for m, ns in feats.items() for n in ns}
    by_alias = {a.lower(): m for m, als in aliases.items() for a in als}
    by_alias.update({m.lower(): m for m in feats})
    ok, unknown = [], []
    for x in items:
        x = x.strip()
        if not x:
            continue
        if '/' in x:
            mod, _, name = x.partition('/')
            mod = by_alias.get(mod.lower(), mod)
            x = f'{mod}/{name}'
            if x in all_feats or (mod in feats and not feats[mod]):
                ok.append(x)
            elif mod in feats:
                ok.append(mod)  # 模組對、功能不在索引 → 先退到模組層，並提醒
                unknown.append(x)
            else:
                unknown.append(x)
        elif x.lower() in by_alias:
            ok.append(by_alias[x.lower()])
        else:
            unknown.append(x)
    return list(dict.fromkeys(ok)), unknown


# ==================== 設定 ====================

def load_config(top):
    cfg = {}
    try:
        with open(os.path.join(top, '.claude', 'api.conf'), encoding='utf-8') as f:
            for line in f:
                k, sep, v = line.partition('=')
                if sep and not k.strip().startswith('#'):
                    cfg[k.strip()] = v.strip()
    except OSError:
        pass
    return {'url': (os.environ.get('COLLAB_URL') or cfg.get('WEPAGES_URL') or '').rstrip('/'),
            'token': os.environ.get('COLLAB_TOKEN') or cfg.get('WEPAGES_TOKEN') or '',
            'on_conflict': os.environ.get('COLLAB_ON_CONFLICT') or 'ask'}


# ==================== session 狀態（有檔案＝本 session 已開啟） ====================

def _safe(name):
    return ''.join(ch for ch in (name or '') if ch.isalnum() or ch in '-_')[:64]


def state_path(session_id):
    safe = _safe(session_id)
    return os.path.join(STATE_DIR, f'{safe}.json') if safe else None


def pending_path(top):
    return os.path.join(STATE_DIR, 'pending-' + _safe(os.path.normcase(top).replace(os.sep, '_').replace(':', '')) + '.json')


def _write(p, st):
    try:
        os.makedirs(os.path.dirname(p), exist_ok=True)
        tmp = p + '.tmp'
        with open(tmp, 'w', encoding='utf-8') as f:
            json.dump(st, f, ensure_ascii=False)
        os.replace(tmp, p)
    except OSError:
        pass


def _remove(p):
    try:
        if p:
            os.remove(p)
    except OSError:
        pass


def load_state(session_id):
    p = state_path(session_id)
    return _read_json(p) if p else None


def save_state(session_id, st):
    p = state_path(session_id)
    if p:
        _write(p, st)


def clear_state(session_id):
    _remove(state_path(session_id))


def adopt_pending(session_id, cwd):
    """start 時拿不到 session id（舊版 Claude Code）→ 狀態先存成 pending，第一個 hook 事件來認領。"""
    info = repo_info(cwd) if cwd else None
    if not info or not session_id:
        return None
    p = pending_path(info['top'])
    st = _read_json(p)
    if not st or time.time() - st.get('started_at', 0) > PENDING_TTL:
        return None
    _remove(p)
    save_state(session_id, st)
    return st


# ==================== HTTP ====================

def api(cfg, method, path, payload=None, query=None):
    url = cfg['url'] + path
    if query:
        url += '?' + urllib.parse.urlencode(query)
    data = json.dumps(payload).encode('utf-8') if payload is not None else None
    req = urllib.request.Request(url, data=data, method=method, headers={
        'Authorization': 'Bearer ' + cfg['token'], 'Content-Type': 'application/json'})
    try:
        with urllib.request.urlopen(req, timeout=HTTP_TIMEOUT) as r:
            return json.loads(r.read().decode('utf-8'))
    except urllib.error.HTTPError as e:
        try:
            return json.loads(e.read().decode('utf-8'))
        except ValueError:
            return {'error': f'HTTP {e.code}'}
    except (urllib.error.URLError, OSError, ValueError) as e:
        log(f'api failed: {e}')
        return None


def report(cfg, event, sid, st, **extra):
    payload = {'event': event, 'session_id': sid, 'machine': socket.gethostname(), 'actor': st.get('actor', ''),
               'repo': {'remote': st['remote'], 'name': st['name']},
               'branch': (git(st['top'], 'rev-parse', '--abbrev-ref', 'HEAD') or '').strip()}
    if os.environ.get('COLLAB_TASK'):
        payload['task_id'] = os.environ['COLLAB_TASK']
    if event != 'end' and 'scope' in st:
        # 本機狀態才是權威：每次回報都帶上範圍，伺服器重啟/版本不同步時下一次回報就會自動補正
        payload.update(scope=st.get('scope', []), summary=st.get('summary', ''), role=st.get('role', ''))
    payload.update(extra)
    return api(cfg, 'POST', '/api/collab/report', payload)


# ==================== 背景守護：Claude 關掉 → 自動 end ====================

def pid_alive(pid):
    if not pid or pid <= 0:
        return False
    if os.name == 'nt':
        import ctypes
        k = ctypes.windll.kernel32
        h = k.OpenProcess(0x00100000 | 0x1000, False, pid)  # SYNCHRONIZE | PROCESS_QUERY_LIMITED_INFORMATION
        if not h:
            return ctypes.GetLastError() == 5  # 拒絕存取＝程序還在
        try:
            return k.WaitForSingleObject(h, 0) == 0x102  # WAIT_TIMEOUT＝還沒結束
        finally:
            k.CloseHandle(h)
    try:
        os.kill(pid, 0)
    except PermissionError:
        return True
    except OSError:
        return False
    return True


def spawn_watcher(sid, pid):
    """起一個脫離 Claude 的背景程序；Claude 結束時它負責 end。回傳 pid 或 None。"""
    args = [sys.executable, SCRIPT, 'watch', sid, str(pid)]
    kw = dict(stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, close_fds=True)
    if os.name == 'nt':
        base = 0x00000200 | 0x08000000  # CREATE_NEW_PROCESS_GROUP | CREATE_NO_WINDOW
        for flags in (base | 0x01000000, base):  # 先試 CREATE_BREAKAWAY_FROM_JOB（不被 Claude 一起收掉）
            try:
                return subprocess.Popen(args, creationflags=flags, **kw).pid
            except OSError:
                continue
        return None
    try:
        return subprocess.Popen(args, start_new_session=True, **kw).pid
    except OSError:
        return None


def run_watch(sid, pid):
    me = os.getpid()
    last = time.time()
    while True:
        time.sleep(WATCH_POLL)
        st = load_state(sid)
        if not st or st.get('watcher') != me:
            return 0  # 已 end，或被新的守護取代
        cfg = load_config(st['top'])
        if not pid_alive(pid):
            report(cfg, 'end', sid, st, close_since=st.get('started_at', 0))
            clear_state(sid)
            return 0
        if time.time() - last >= HEARTBEAT:  # 人在 Unity/Excel 裡忙、沒跟 Claude 互動時，頁面仍顯示工作中
            report(cfg, 'stop', sid, st)
            last = time.time()


# ==================== 指令解析 ====================

def parse_args(toks):
    """→ dict(title, summary, features, modules, paths, task, add)。"""
    o = {'title': [], 'summary': None, 'features': [], 'modules': [], 'paths': [], 'task': None, 'add': False}
    i = 0
    while i < len(toks):
        t, nxt = toks[i], (toks[i + 1] if i + 1 < len(toks) else None)
        if t in ('--feature', '-f') and nxt is not None:
            o['features'] += [x.strip() for x in re.split(r'[,，、]', nxt) if x.strip()]
        elif t in ('--module', '-m') and nxt is not None:
            o['modules'] += [x.strip() for x in re.split(r'[,，、]', nxt) if x.strip()]
        elif t in ('--path', '-p') and nxt is not None:
            o['paths'].append(nxt)
        elif t in ('--task', '-t') and nxt is not None:
            o['task'] = nxt.lstrip('#').lower().replace('th', '')
        elif t in ('--summary', '-s') and nxt is not None:
            o['summary'] = nxt.strip().strip('「」"')
        elif t == '--add':
            o['add'] = True
            i += 1
            continue
        else:
            o['title'].append(t)
            i += 1
            continue
        i += 2
    o['title'] = ' '.join(o['title']).strip().strip('「」"')
    return o


def split_args(argv):
    """AI 可能把整串參數當成一個字串傳進來 → 再拆一次（支援引號與「」）。"""
    if len(argv) == 1 and ' ' in argv[0]:
        text = argv[0].replace('「', '"').replace('」', '"')
        try:
            return shlex.split(text, posix=True)
        except ValueError:
            return text.split()
    return argv


def scope_hint():
    return (f'理解使用者要做什麼後，先用 `{CMD} features <關鍵詞>` 找出對應的「模組/功能」，'
            f'再執行 `{CMD} scope --summary "一句話說明" --feature 模組/功能`（可多個）宣告本次範圍；'
            '工作範圍改變時再執行一次（加 --add 為追加）。')


# ==================== CLI ====================

def vocab_payload(top):
    """把專案的功能/模組詞表送上 TaskHub，頁面挑範圍時用（沒有詞表回 None）。"""
    feats, aliases = load_features(top)
    if not feats:
        return None
    return {'modules': [{'name': m, 'aliases': aliases.get(m, [])[:10], 'features': ns} for m, ns in feats.items()]}


def _declare(cfg, info, sid, st, o, event, **extra):
    """把 summary + 範圍送上去；回傳 (伺服器回應, 不認得的項目)。"""
    scope, unknown = normalize_scope(info['top'], o['features'] + o['modules'])
    if event == 'start' and not scope and st.get('scope'):
        scope = list(st['scope'])  # 已開啟的 session 再 start 一次（重新同步）：沒給新範圍就沿用
    if o['add']:
        scope = list(dict.fromkeys(st.get('scope', []) + scope))
    st['scope'] = scope
    if o['summary'] is not None or o['title']:
        st['summary'] = o['summary'] if o['summary'] is not None else o['title']
    res = report(cfg, event, sid, st, scope=scope, summary=st.get('summary', ''), role=st.get('role', ''), **extra)
    return res, unknown


def cmd_start(cfg, info, sid, argv):
    pid = int(os.environ.get('CLAUDE_PID') or 0)
    prev = load_state(sid) if sid else None
    st = prev if prev and prev.get('top') == info['top'] else {
        'top': info['top'], 'remote': info['remote'], 'name': info['name'], 'started_at': int(time.time())}
    st.update(actor=actor_of(info['top']), role=role_of(info['top']))
    o = parse_args(split_args(argv))
    res, unknown = _declare(cfg, info, sid, st, o, 'start', vocab=vocab_payload(info['top']))
    if not res or res.get('error'):
        print(TAG + f"開啟失敗：{(res or {}).get('error') or '連不上 TaskHub（' + cfg['url'] + '）'}")
        return 1
    st['digest'] = res.get('digest', '')
    watcher = None
    if sid:
        save_state(sid, st)
        watcher = spawn_watcher(sid, pid) if pid_alive(pid) else None
        if watcher:
            st['watcher'] = watcher
            save_state(sid, st)
    else:
        _write(pending_path(info['top']), st)

    who = st['actor'] + (f"（{st['role']}）" if st.get('role') else '')
    lines = [TAG + ('已在開啟中（已重新同步）' if prev else '已開啟') +
             f"：repo「{info['name']}」，以「{who or '?'}」的名義回報。"
             '/collab end 或關閉 Claude 即結束並從頁面移除。']
    if not watcher:
        lines.append('（無法偵測 Claude 何時關閉：請記得 /collab end；沒 end 的話伺服器 8 小時後自動移除）')
    if st['scope']:
        lines.append(f"本次範圍：{'、'.join(st['scope'])}" + (f"（{st.get('summary')}）" if st.get('summary') else ''))
    else:
        lines.append('還沒宣告這次要做什麼。' + scope_hint())
    if unknown:
        lines.append(f"詞表裡找不到：{'、'.join(unknown)}；請用 `{CMD} features <關鍵詞>` 查正確名稱再用 scope 修正。")
    lines.append('\n' + res['context'] if res.get('context')
                 else '目前這個 repo 沒有其他人開啟協作動態，也沒有相關認領。')
    print('\n'.join(lines))
    return 0


def cmd_scope(cfg, info, sid, argv):
    st = (load_state(sid) if sid else None) or _read_json(pending_path(info['top']))
    if not st:
        print(TAG + '本 session 尚未開啟協作動態（先 /collab start）。')
        return 1
    o = parse_args(split_args(argv))
    if not (o['features'] or o['modules'] or o['summary'] is not None or o['title']):
        print('用法：scope --summary "一句話" --feature 模組/功能 [--feature ...] [--add]')
        return 1
    res, unknown = _declare(cfg, info, sid, st, o, 'scope')
    if res and not res.get('error'):
        st['digest'] = res.get('digest', '')  # 這裡已經告訴 AI 了，下一輪 prompt 不再重複
    if sid:
        save_state(sid, st)
    else:
        _write(pending_path(info['top']), st)
    if not res or res.get('error'):
        print(TAG + f"更新失敗：{(res or {}).get('error') or '連不上 TaskHub'}")
        return 1
    print(TAG + f"已更新本次範圍：{'、'.join(st['scope']) or '（無）'}" +
          (f"（{st.get('summary')}）" if st.get('summary') else ''))
    if unknown:
        print(f"詞表裡找不到：{'、'.join(unknown)}；請用 `{CMD} features <關鍵詞>` 查正確名稱。")
    print(res.get('context') or '沒有其他人在改這些範圍。')
    return 0


def cmd_features(info, argv):
    feats, aliases = load_features(info['top'])
    if not feats:
        print(f'這個專案沒有模組詞表（{MODULES_JSON}）；範圍可直接寫自訂的模組名。')
        return 0
    kws = [k.lower() for k in split_args(argv) if k.strip()]
    shown = 0
    for mod, names in feats.items():
        hay = ' '.join([mod] + aliases.get(mod, [])).lower()
        hit_mod = not kws or any(k in hay for k in kws)
        hit_names = [n for n in names if any(k in n.lower() for k in kws)] if kws else names
        if not hit_mod and not hit_names:
            continue
        als = f"（別名：{'、'.join(aliases[mod][:6])}）" if aliases.get(mod) else ''
        print(f"{mod}{als}：{'、'.join(names if hit_mod else hit_names) or '（只有模組層）'}")
        shown += 1
    if not shown:
        print('沒有符合的模組或功能；不加關鍵詞可列出全部。')
    print('\n宣告格式：--feature 模組/功能（例：--feature ' +
          next((f'{m}/{n[0]}' for m, n in feats.items() if n), '戰場/流程') + '），整個模組用 --module 模組。')
    return 0


def cmd_end(cfg, info, sid):
    st = load_state(sid) if sid else None
    if not st:
        p = pending_path(info['top'])
        st = _read_json(p)
        _remove(p)
    if not st:
        print(TAG + '本 session 尚未開啟協作動態，無需結束。')
        return 0
    res = report(cfg, 'end', sid, st, close_since=st.get('started_at', 0))
    clear_state(sid)  # 不論伺服器是否成功都結束本機狀態；背景守護看到狀態消失會自行結束
    if not res or res.get('error'):
        print(TAG + '已在本機結束，但通知 TaskHub 失敗（伺服器 8 小時後會自動移除）。')
    else:
        n = res.get('closed_claims') or 0
        print(TAG + '已結束並從協作動態移除' + (f'，本次的 {n} 筆認領已自動結案' if n else '') + '。')
    return 0


def run_cli(argv, cwd=None):
    info = repo_info(cwd or os.getcwd())
    if not info:
        print(TAG + '目前目錄不在 git repo 內')
        return 1
    cmd, args = argv[0], argv[1:]
    if cmd == 'features':
        return cmd_features(info, args)
    cfg = load_config(info['top'])
    if not cfg['url'] or not cfg['token']:
        print(TAG + f"找不到 TaskHub 連線設定：{info['top']}/.claude/api.conf 需要 WEPAGES_URL 與 WEPAGES_TOKEN")
        return 1
    sid = os.environ.get('CLAUDE_CODE_SESSION_ID', '')
    actor = actor_of(info['top'])
    if cmd == 'start':
        return cmd_start(cfg, info, sid, args)
    if cmd == 'register':  # 只把 repo 與功能清單登記到 TaskHub（預告表單用），不開啟、不影響工作卡片
        res = report(cfg, 'register', '', {'remote': info['remote'], 'name': info['name'], 'top': info['top']},
                     vocab=vocab_payload(info['top']))
        print(TAG + ('已登記 repo 與功能清單' if res and res.get('ok') else f"登記失敗：{(res or {}).get('error') or '連不上 TaskHub'}"))
        return 0 if res and res.get('ok') else 1
    if cmd == 'scope':
        return cmd_scope(cfg, info, sid, args)
    if cmd == 'end':
        return cmd_end(cfg, info, sid)
    if cmd == 'status':
        res = api(cfg, 'GET', '/api/collab/briefing',
                  query={'repo': repo_ref(info), 'name': info['name'], 'actor': actor})
        if res is None:
            print('連不上 TaskHub：' + cfg['url'])
            return 1
        print(res.get('error') or res.get('text'))
        return 0
    if cmd == 'check':
        o = parse_args(split_args(args))
        paths = [rel_path(info['top'], p) or p for p in o['title'].split()] if o['title'] else []
        scope, _ = normalize_scope(info['top'], o['features'] + o['modules'])
        res = api(cfg, 'GET', '/api/collab/check', query={
            'repo': repo_ref(info), 'actor': actor, 'scope': ','.join(scope),
            'paths': ','.join(paths)})
        if res is None:
            print('連不上 TaskHub：' + cfg['url'])
            return 1
        print(res.get('error') or res.get('text'))
        for p in paths:
            print(f'  {p} → 模組［{module_for(info["top"], p) or (res.get("modules") or {}).get(p, "?")}］')
        return 0
    if cmd == 'claim':
        o = parse_args(split_args(args))
        scope, unknown = normalize_scope(info['top'], o['features'] + o['modules'])
        if not o['title'] or not (scope or o['paths']):
            print('用法：claim "標題" --feature 模組/功能 [--module 模組] [--path 路徑] [--task 工單號]')
            if unknown:
                print(f"詞表裡找不到：{'、'.join(unknown)}")
            return 1
        res = api(cfg, 'POST', '/api/collab/claim/create', {
            'repo': repo_ref(info), 'actor': actor, 'title': o['title'], 'modules': scope, 'paths': o['paths'],
            'task_id': o['task']})
        if res is None:
            print('連不上 TaskHub：' + cfg['url'])
            return 1
        if res.get('error'):
            print(res['error'])
            return 1
        print(f"已認領 #{res['id']}「{o['title']}」（{'、'.join(scope + o['paths'])}）")
        if res.get('overlaps'):
            print('⚠️ 這個範圍已經有人在改：\n  ' + '\n  '.join(res['overlaps']))
        return 0
    print(__doc__)
    return 1


# ==================== Hook 模式（skill frontmatter 掛上的 hook） ====================

def emit(hook, context=None, **extra):
    out = {'hookEventName': hook}
    if context:
        out['additionalContext'] = context
    out.update(extra)
    # ensure_ascii：避免 Windows 主控台編碼（cp950）把中文寫壞
    sys.stdout.write(json.dumps({'hookSpecificOutput': out}, ensure_ascii=True))
    sys.stdout.flush()


def run_hook(ev):
    hook = ev.get('hook_event_name', '')
    sid = ev.get('session_id', '')
    if hook == 'UserPromptSubmit' and re.match(r'^\s*/collab\b', ev.get('prompt') or ''):
        return  # /collab 指令交給 AI 跑 CLI（只在本機比對，不上傳 prompt）

    st = load_state(sid) or adopt_pending(sid, ev.get('cwd'))
    if not st:
        return  # 本 session 沒開啟 → 完全休眠
    cfg = load_config(st['top'])
    if not cfg['url'] or not cfg['token']:
        return

    if hook == 'Stop':
        report(cfg, 'stop', sid, st)  # 心跳：頁面顯示「工作中」
        return

    if hook == 'UserPromptSubmit':
        res = report(cfg, 'prompt', sid, st)
        notes = []
        if not st.get('scope') and not st.get('scope_nudged'):
            st['scope_nudged'] = True  # 只提醒一次，避免每輪都打擾
            notes.append(TAG + '本 session 還沒宣告這次要改的範圍。' + scope_hint())
        if res and not res.get('error'):
            digest = res.get('digest', '')
            if digest != st.get('digest', ''):  # 衝突集合有變化（新人加入/對方改了範圍）才說
                st['digest'] = digest
                if res.get('context'):
                    notes.append(res['context'])
        save_state(sid, st)
        if notes:
            emit(hook, '\n\n'.join(notes))
        return

    if hook not in ('PreToolUse', 'PostToolUse') or ev.get('tool_name') not in EDIT_TOOLS:
        return
    ti = ev.get('tool_input') or {}
    target = rel_path(st['top'], ti.get('file_path') or ti.get('notebook_path'))
    if not target:
        return  # 改的不是開啟的那個 repo
    item = [target, module_for(st['top'], target)]

    if hook == 'PreToolUse':
        res = report(cfg, 'pre_edit', sid, st, targets=[item])
        if not res or res.get('error'):
            return
        acked = st.setdefault('acked', [])
        if res.get('decision') == 'ask' and target not in acked and cfg['on_conflict'] in ('ask', 'deny'):
            acked.append(target)  # 同一檔每個 session 只攔一次
            if res.get('digest'):
                st.setdefault('warned', []).append(res['digest'])
            reason = TAG + '；'.join(
                f"{c['user_name']} 這次也改了 {target}" + ('（無法合併的檔案）' if c.get('unmergeable') else '')
                for c in res.get('conflicts', []) if c['level'] == 'file')
            save_state(sid, st)
            return emit(hook, permissionDecision=cfg['on_conflict'],
                        permissionDecisionReason=reason + '。確定要繼續改嗎？')
        save_state(sid, st)
        return

    # PostToolUse：記下改過的檔；改到宣告範圍以外的模組 → 提醒 AI 更新範圍（每個模組一次）
    res = report(cfg, 'post_edit', sid, st, touched=[item])
    notes = []
    mod = item[1]
    declared = {x.split('/', 1)[0] for x in st.get('scope', [])}
    fallback = load_modules(st['top'])[1]
    if mod and mod not in declared and mod not in ('系統', fallback) and mod not in st.setdefault('outside', []):
        st['outside'].append(mod)
        notes.append(TAG + f'剛改的 {target} 屬於［{mod}］模組，不在本次宣告的範圍內。'
                     f'如果工作範圍變了，執行 `{CMD} scope --add --feature {mod}/<功能>` 補上。')
    if res and not res.get('error'):
        digest = res.get('digest', '')
        if res.get('context') and digest and digest not in st.setdefault('warned', []):
            st['warned'].append(digest)
            notes.append(res['context'])
    save_state(sid, st)
    if notes:
        emit(hook, '\n\n'.join(notes))


def main():
    argv = sys.argv[1:]
    if not argv or argv[0] == 'hook':
        try:
            run_hook(json.loads(sys.stdin.buffer.read().decode('utf-8') or '{}'))
        except Exception as e:  # noqa: BLE001 — hook 絕不能讓 Claude Code 出錯
            log(f'hook error: {e!r}')
        return 0
    if argv[0] == 'watch':
        try:
            return run_watch(argv[1], int(argv[2]))
        except Exception as e:  # noqa: BLE001
            log(f'watch error: {e!r}')
            return 0
    try:
        sys.stdout.reconfigure(encoding='utf-8')
    except (AttributeError, ValueError):
        pass
    return run_cli(argv)


if __name__ == '__main__':
    sys.exit(main())
