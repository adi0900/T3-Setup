#!/usr/bin/env python3
"""cswitch: automatic Claude account rotation for T3 Code (macOS + Windows).

Each Claude account keeps its own login (own CLAUDE_CONFIG_DIR + credentials) and its own
T3 provider ("Claude 1", "Claude 2", ...). While T3 is open, cswitch checks usage every 2 minutes.
When the account in use passes 90% of its 5-hour limit (or 95% weekly), new threads AND open
threads move to the account with the most room. When a limit resets, that account rejoins.

Commands
  init                   register the Claude account you're already logged in to as Claude 1
  login <name> [email]   add another Claude account (opens a private browser window on macOS)
  connect                let cswitch move open T3 threads (approve once in T3; lasts 30 days)
  status                 usage of every account
  auto                   run one check now
  watch                  what the background job runs while T3 is open
  use <name>             make <name> T3's default for new threads
  remove <name>          forget an account
  uninstall              stop and remove cswitch (your logins and threads are untouched)

Settings (environment variables): CSWITCH_AT=90  CSWITCH_TARGET_MAX=75  CSWITCH_WEEKLY_MAX=95  CSWITCH_EVERY=120

Credentials are read-only: on macOS from the Keychain ("Claude Code-credentials"), on Windows
from Claude Code's own .credentials.json inside each account's config directory. Nothing is
copied or sent anywhere.
"""
import json, os, subprocess, sys, time, urllib.request, urllib.error
from datetime import datetime, timezone
from pathlib import Path

HOME = Path.home()
IS_WIN = os.name == "nt"
IS_MAC = sys.platform == "darwin"

if IS_WIN:
    APP = Path(os.environ.get("APPDATA", HOME / "AppData/Roaming")) / "ClaudeSwitch"
else:
    APP = HOME / "Library/Application Support/ClaudeSwitch"
STATE = APP / "state.json"          # account registry + last numbers, no tokens
LOG = APP / "switch.log"
T3_SETTINGS = HOME / ".t3/userdata/settings.json"
CC_SERVICE = "Claude Code-credentials"
USAGE_URL = "https://api.anthropic.com/api/oauth/usage"
DEFAULT_MODEL = "claude-opus-5-5"

if IS_WIN:                       # Windows consoles default to a legacy codepage (cp932 etc.)
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
        sys.stderr.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass

HARD_AT = float(os.environ.get("CSWITCH_HARD_AT", 92))          # move a thread even with a running job past this (96 was too late: T3's usage reading lags)
SWITCH_AT = float(os.environ.get("CSWITCH_AT", 90))              # 5h used % that triggers a move (10% left)
TARGET_MAX_5H = float(os.environ.get("CSWITCH_TARGET_MAX", 75))  # only move to an account below this
WEEKLY_MAX = float(os.environ.get("CSWITCH_WEEKLY_MAX", 95))     # weekly >= this counts as exhausted


# ---------- credentials (read-only for Claude logins) ----------
def kc_get(service):
    r = subprocess.run(["security", "find-generic-password", "-s", service, "-w"],
                       capture_output=True, text=True)
    if r.returncode != 0 or not r.stdout.strip():
        return None
    try:
        return json.loads(r.stdout)
    except json.JSONDecodeError:
        raise RuntimeError(f"keychain item '{service}' is corrupted")


def cc_blob(home):
    """Claude Code's credential blob for a config directory.

    macOS keeps it in the Keychain under CC_SERVICE; Windows and Linux keep it in
    <config dir>/.credentials.json. Read-only either way.
    """
    if IS_MAC:
        return kc_get(CC_SERVICE) or {}
    try:
        return json.loads((Path(home) / ".credentials.json").read_text(encoding="utf-8"))
    except Exception:
        return {}


def kc_services(prefix):
    out = subprocess.run(["security", "dump-keychain"], capture_output=True, text=True).stdout
    found = set()
    for line in out.splitlines():
        if '"svce"<blob>="' in line:
            s = line.split('="', 1)[1].rstrip('"')
            if s.startswith(prefix):
                found.add(s)
    return sorted(found)


# ---------- state / log ----------
def load_state():
    try:
        return json.loads(STATE.read_text(encoding="utf-8"))
    except Exception:
        return {"accounts": {}}


def save_state(st):
    APP.mkdir(parents=True, exist_ok=True)
    tmp = STATE.with_suffix(".tmp")
    tmp.write_text(json.dumps(st, indent=2), encoding="utf-8")
    tmp.replace(STATE)


def log(msg):
    try:
        if LOG.stat().st_size > 512_000:          # keep the log small: last ~2000 lines
            LOG.write_text("\n".join(LOG.read_text(encoding="utf-8").splitlines()[-2000:]) + "\n", encoding="utf-8")
    except OSError:
        pass
    line = f"{datetime.now().strftime('%Y-%m-%d %H:%M:%S')}  {msg}"
    with open(LOG, "a", encoding="utf-8") as f:
        f.write(line + "\n")
    print(line)


QUIET = {"Claude account switched", "Claude threads moved", "Claude account refreshed"}


def notify(title, msg):
    if title in QUIET:      # routine events go to switch.log only, no popup
        return
    try:
        if IS_WIN:
            ps = ("Add-Type -AssemblyName System.Windows.Forms; Add-Type -AssemblyName System.Drawing;"
                  "$n = New-Object System.Windows.Forms.NotifyIcon;"
                  "$n.Icon = [System.Drawing.SystemIcons]::Information; $n.Visible = $true;"
                  "$n.ShowBalloonTip(5000, " + json.dumps(title) + ", " + json.dumps(msg) + ", 'Info');"
                  "Start-Sleep -Seconds 6; $n.Dispose()")
            subprocess.run(["powershell", "-NoProfile", "-WindowStyle", "Hidden", "-Command", ps],
                           capture_output=True, timeout=15)
        else:
            subprocess.run(["osascript", "-e",
                            f'display notification {json.dumps(msg)} with title {json.dumps(title)}'],
                           capture_output=True)
    except Exception:
        pass                     # notifications are best-effort; the log always has the message


def open_url(url):
    if IS_WIN:
        os.startfile(url)        # noqa: attribute exists on Windows only
    else:
        subprocess.run(["open", url])


# ---------- http ----------
def http_json(url, headers=None):
    h = {"User-Agent": "claude-switch/2.0"}
    h.update(headers or {})
    with urllib.request.urlopen(urllib.request.Request(url, headers=h), timeout=30) as r:
        return json.loads(r.read())


def _passed(iso):
    try:
        return bool(iso) and datetime.fromisoformat(iso) <= datetime.now(timezone.utc)
    except Exception:
        return False


def apply_resets(r):
    """A limit whose reset time has passed is back to 0, even if we only have cached numbers."""
    if r.get("error"):
        return r
    r = dict(r)
    if _passed(r.get("five_hour_resets")):
        r["five_hour"], r["five_hour_resets"], r["refreshed"] = 0, None, True
    if _passed(r.get("weekly_resets")):
        r["weekly"], r["weekly_resets"], r["refreshed"] = 0, None, True
    return r


T3_CACHE = HOME / ".t3/caches"
CACHE_FRESH_S = 10 * 60


def t3_cached_usage(acct, max_age=CACHE_FRESH_S):
    """Usage numbers T3 already fetched for this account's provider (no network call, no rate limit)."""
    for inst in acct.get("t3_instances", []):
        try:
            d = json.loads((T3_CACHE / f"{inst}.json").read_text(encoding="utf-8"))
            u = d.get("usageLimits") or {}
            age = time.time() - datetime.fromisoformat(u["checkedAt"].replace("Z", "+00:00")).timestamp()
            if age > max_age or (d.get("auth") or {}).get("status") != "authenticated":
                continue
            w = {x["id"]: x for x in u.get("windows", [])}
            fh, wk = w.get("five_hour") or {}, w.get("seven_day") or {}
            if "usedPercent" not in fh:
                continue
            return {"five_hour": fh.get("usedPercent") or 0, "five_hour_resets": fh.get("resetsAt"),
                    "weekly": wk.get("usedPercent") or 0, "weekly_resets": wk.get("resetsAt"), "source": "t3"}
        except Exception:
            continue
    return None


def claude_usage(acct):
    r = t3_cached_usage(acct)                      # 1) T3's own fresh numbers
    if r is None:
        r = _claude_usage(acct)                    # 2) ask Anthropic
        if r.get("error") or r.get("stale"):
            r = t3_cached_usage(acct, 6 * 3600) or r   # 3) older T3 numbers beat an error
    return apply_resets(r)


def _claude_usage(acct):
    item = cc_blob(acct["home"])
    oauth = item.get("claudeAiOauth")
    if not oauth:
        return {"error": "logged out — run: cswitch login " + acct["name"]}
    if oauth.get("expiresAt", 0) < time.time() * 1000:
        # Never refresh it ourselves (a second refresher can log the account out).
        # An expired token means the account has been idle for hours, so it has room.
        return {"idle": True, "five_hour": 0, "weekly": (acct.get("last") or {}).get("weekly")}
    try:
        u = http_json(USAGE_URL, {"Authorization": f"Bearer {oauth['accessToken']}",
                                  "anthropic-beta": "oauth-2025-04-20"})
    except urllib.error.HTTPError as e:
        if e.code == 429:
            last = dict(acct.get("last") or {})
            if last.get("five_hour") is not None:
                return last | {"stale": True}
            return {"error": "usage check rate-limited, retry in a minute"}
        return {"error": f"HTTP {e.code}" + (" (re-login needed)" if e.code == 401 else "")}
    except Exception as e:
        return {"error": str(e)[:100]}
    fh, wk, ex = u.get("five_hour") or {}, u.get("seven_day") or {}, u.get("extra_usage") or {}
    return {"five_hour": fh.get("utilization") or 0, "five_hour_resets": fh.get("resets_at"),
            "weekly": wk.get("utilization") or 0, "weekly_resets": wk.get("resets_at"),
            "monthly_used": ex.get("used_credits"), "monthly_limit": ex.get("monthly_limit"),
            "monthly_enabled": ex.get("is_enabled")}


def codex_usage():
    try:
        t = json.loads((HOME / ".codex/auth.json").read_text(encoding="utf-8"))["tokens"]
        u = http_json("https://chatgpt.com/backend-api/wham/usage", {
            "Authorization": f"Bearer {t['access_token']}", "ChatGPT-Account-Id": t.get("account_id", ""),
            "User-Agent": "codex_cli_rs/0.166.0"})
        rl = u.get("rate_limit") or {}
        p, w = rl.get("primary_window") or {}, rl.get("secondary_window") or {}
        iso = lambda ts: datetime.fromtimestamp(ts, timezone.utc).isoformat() if ts else None
        return {"five_hour": p.get("used_percent", 0), "five_hour_resets": iso(p.get("reset_at")),
                "weekly": w.get("used_percent", 0), "weekly_resets": iso(w.get("reset_at")),
                "plan": f"ChatGPT {u.get('plan_type', '?')}"}
    except urllib.error.HTTPError as e:
        return {"error": f"HTTP {e.code} (open Codex once to refresh its login)"}
    except Exception as e:
        return {"error": str(e)[:100]}


# ---------- T3 ----------
def t3_read():
    return json.loads(T3_SETTINGS.read_text(encoding="utf-8"))


def t3_write(d):
    tmp = T3_SETTINGS.with_name("settings.json.cswitch.tmp")
    tmp.write_text(json.dumps(d, indent=2), encoding="utf-8")
    tmp.replace(T3_SETTINGS)


def t3_default_instance():
    sel = t3_read().get("defaultModelSelection") or {}
    return sel.get("instanceId") or sel.get("provider") or "claudeAgent"


def t3_set_default(instance):
    d = t3_read()
    sel = d.get("defaultModelSelection") or {}
    model = sel.get("model") if str(sel.get("instanceId", "")).startswith("claudeAgent") else None
    new = {"instanceId": instance, "model": model or DEFAULT_MODEL}
    if sel.get("options") and model:
        new["options"] = sel["options"]
    d["defaultModelSelection"] = new
    t3_write(d)


def t3_register(name, home, label):
    d = t3_read()
    inst = f"claudeAgent_{name}"
    d.setdefault("providerInstances", {})[inst] = {
        "driver": "claudeAgent", "displayName": label, "enabled": True, "config": {"homePath": str(home)}}
    t3_write(d)
    return inst


# ---------- T3 threads (move existing threads off a full account) ----------
T3_CLI = HOME / (".t3/bin/t3.cmd" if IS_WIN else ".t3/bin/t3")
BUSY = {"preparing", "queued", "starting", "running", "waiting"}


T3_KC = "claude-switch-t3"   # macOS keychain item / Windows file holding the 30-day T3 tool token
T3_TOKEN_FILE = APP / "t3token.json"


def t3_token_get():
    if IS_MAC:
        return kc_get(T3_KC)
    try:
        return json.loads(T3_TOKEN_FILE.read_text(encoding="utf-8"))
    except Exception:
        return {}


def t3_token_set(item):
    if IS_MAC:
        subprocess.run(["security", "add-generic-password", "-U", "-a", "cswitch", "-s", T3_KC, "-w", item], check=True)
    else:
        APP.mkdir(parents=True, exist_ok=True)
        T3_TOKEN_FILE.write_text(item, encoding="utf-8")


class T3NotConnected(Exception):
    pass


class T3Mcp:
    """Talks to T3's local tool endpoint with the full-access token saved by `cswitch connect`."""
    def __enter__(self):
        item = t3_token_get() or {}
        if not item.get("token") or item.get("expires", 0) < time.time() + 60:
            raise T3NotConnected("no valid T3 token — run: cswitch connect")
        self.tok = item["token"]
        self.origin = json.loads((HOME / ".t3/userdata/server-runtime.json").read_text(encoding="utf-8"))["origin"]
        self.sid, self.n = None, 0
        try:
            self._rpc("initialize", {"protocolVersion": "2025-06-18", "capabilities": {},
                                     "clientInfo": {"name": "cswitch", "version": "3"}})
        except urllib.error.HTTPError as e:
            if e.code == 401:
                raise T3NotConnected("T3 token rejected — run: cswitch connect")
            raise
        self._rpc("notifications/initialized", {}, notify=True)
        return self

    def __exit__(self, *a):
        pass

    def _rpc(self, method, params, notify=False):
        h = {"Authorization": "Bearer " + self.tok, "Content-Type": "application/json",
             "Accept": "application/json, text/event-stream", "MCP-Protocol-Version": "2025-06-18"}
        if self.sid:
            h["Mcp-Session-Id"] = self.sid
        body = {"jsonrpc": "2.0", "method": method, "params": params}
        if not notify:
            self.n += 1
            body["id"] = self.n
        with urllib.request.urlopen(urllib.request.Request(self.origin + "/mcp", data=json.dumps(body).encode(),
                                                           headers=h), timeout=60) as r:
            self.sid = r.headers.get("Mcp-Session-Id") or self.sid
            t = r.read().decode()
        if not t.strip():
            return None
        if not t.lstrip().startswith("{"):
            t = [l[5:] for l in t.splitlines() if l.startswith("data:")][-1]
        return json.loads(t)

    def call(self, name, args):
        res = (self._rpc("tools/call", {"name": name, "arguments": args}) or {}).get("result") or {}
        if res.get("isError"):
            raise RuntimeError(json.dumps(res.get("content"))[:200])
        return res.get("structuredContent") or json.loads(res["content"][0]["text"])

    def threads(self):
        out, cur = [], 0
        while cur is not None:
            page = self.call("t3_thread_list", {"allProjects": True, "includeSubagents": True, "limit": 100, "cursor": cur})
            out += page.get("threads", [])
            cur = page.get("nextCursor")
        return out


def threads_with_jobs():
    """Thread IDs that still own a running process (render, build, server...).
    T3 tags every process a thread starts with T3CODE_THREAD_ID; moving such a thread
    makes T3 stop its old Claude session, which kills those jobs. Apps opened via LaunchServices
    on macOS (own process group, parent launchd) survive a session stop, so they don't count.

    On Windows this needs psutil to read other processes' environment (`pip install psutil`).
    Without it, job detection is skipped and threads are moved based on T3's status alone.
    """
    if IS_MAC:
        out = subprocess.run(["ps", "-axEww", "-o", "pid=,pgid=,ppid=,command="], capture_output=True, text=True).stdout
        busy = {}
        for line in out.splitlines():
            if "T3CODE_THREAD_ID=" not in line:
                continue
            parts = line.split(None, 3)
            if len(parts) < 4:
                continue
            pid, pgid, ppid, cmd = parts
            if "--output-format stream-json" in cmd or " t3-claude " in cmd or "codex app-server" in cmd:
                continue                         # the session process itself, not a job
            if ppid == "1" and pid == pgid:
                continue                         # detached (own process group, parent launchd): survives a session stop
            if "blender_mcp" in cmd or "blender-mcp" in cmd or "mcp-server" in cmd:
                continue                         # idle MCP servers restart on demand; never a reason to strand a thread
            tid = cmd.split("T3CODE_THREAD_ID=", 1)[1].split()[0]
            busy.setdefault(tid, []).append(os.path.basename(cmd.split(" ")[0]))
        return busy
    try:
        import psutil
    except ImportError:
        return {}
    busy = {}
    for p in psutil.process_iter(["cmdline"]):
        try:
            env = p.environ()
        except Exception:
            continue                             # access denied (other user/session) or gone
        tid = env.get("T3CODE_THREAD_ID")
        if not tid:
            continue
        cl = p.info["cmdline"] or []
        cmd = " ".join(cl)
        if "--output-format stream-json" in cmd or " t3-claude " in cmd or "codex app-server" in cmd:
            continue                             # the session process itself, not a job
        if "blender_mcp" in cmd or "blender-mcp" in cmd or "mcp-server" in cmd:
            continue                             # idle MCP servers restart on demand
        busy.setdefault(tid, []).append(os.path.basename(cl[0]) if cl else "?")
    return busy


def move_threads(st, full_names, target):
    """Point every idle/failed thread on a full account at `target`. Busy ones are moved next tick."""
    src = {i for n in full_names for i in st["accounts"][n].get("t3_instances", [])}
    dst = st["accounts"][target]["t3_instances"][0]
    moved, waiting, failed = [], 0, []
    jobs = threads_with_jobs()
    held = st.setdefault("held_for_jobs", {})
    with T3Mcp() as t3:
        for th in t3.threads():
            if th.get("providerInstanceId") not in src:
                continue
            if th.get("status") in BUSY:
                waiting += 1
                continue
            src_name = name_for_instance(st, th.get("providerInstanceId"))
            src_used = ((st["accounts"].get(src_name) or {}).get("last") or {}).get("five_hour") or 0
            if th["threadId"] in jobs and src_used >= HARD_AT:
                # the account is about to hit its wall: a dead thread is worse than a restarted (resumable) job
                log(f"  moving '{th.get('title')}' despite its job ({src_name} 5h {src_used:.0f}% >= {HARD_AT:.0f}%)")
                jobs.pop(th["threadId"], None)
            if th["threadId"] in jobs:
                waiting += 1
                if th["threadId"] not in held:
                    what = ", ".join(sorted(set(jobs[th["threadId"]])))[:60]
                    log(f"  holding '{th.get('title')}' on its account: background job still running ({what})")
                    held[th["threadId"]] = time.time()
                continue
            held.pop(th["threadId"], None)
            try:
                t3.call("t3_thread_configure", {"threadId": th["threadId"], "modelSelection": {
                    "instanceId": dst, "model": th.get("model") or DEFAULT_MODEL}})
                moved.append(th)
                if th.get("status") == "failed":
                    failed.append(th.get("title") or th["threadId"][:8])
            except Exception as e:
                log(f"  could not move '{th.get('title')}': {str(e)[:160]}")
                if "runtime_mode_escalation_denied" in str(e):
                    raise T3NotConnected("T3 token lacks full access — run: cswitch connect and pick Full access")
    if moved:
        log(f"moved {len(moved)} thread(s) {','.join(full_names)} → {target}" + (f"; {waiting} busy, next tick" if waiting else ""))
        notify("Claude threads moved", f"{len(moved)} open thread(s) now on {st['accounts'][target].get('email') or target}.")
    return moved, waiting


# ---------- polling ----------
def poll(st):
    res = {}
    for name, a in st["accounts"].items():
        r = claude_usage(a | {"name": name})
        if not r.get("error") and not r.get("idle"):
            a["last"] = {k: r.get(k) for k in ("five_hour", "weekly", "five_hour_resets", "weekly_resets")}
            # watch for an account coming back after its limit resets
            full = (r.get("five_hour") or 0) >= SWITCH_AT or (r.get("weekly") or 0) >= WEEKLY_MAX
            if a.get("was_full") and not full:
                log(f"{name} refreshed: 5h {r.get('five_hour', 0):.0f}%, weekly {r.get('weekly', 0):.0f}% — back in rotation")
                notify("Claude account refreshed", f"{a.get('email') or name} has room again and is back in rotation.")
            a["was_full"] = full
        res[name] = r
    save_state(st)
    return res


def name_for_instance(st, inst):
    for n, a in st["accounts"].items():
        if inst in a.get("t3_instances", []):
            return n
    return None


def fmt_reset(iso):
    if not iso:
        return "-"
    return datetime.fromisoformat(iso).astimezone().strftime("%a %H:%M")


# ---------- commands ----------
def cmd_status():
    st = load_state()
    res = poll(st)
    cur = name_for_instance(st, t3_default_instance())
    print(f"{'':2}{'account':8}{'email':24}{'5h used':>8}  {'resets':10}{'weekly':>7}  {'resets':10}{'monthly extra':>16}")
    for name, r in res.items():
        a = st["accounts"][name]
        mark = "▶ " if name == cur else "  "
        head = f"{mark}{name:8}{(a.get('email') or '')[:23]:24}"
        if r.get("error"):
            print(f"{head}{r['error']}")
            continue
        if r.get("idle"):
            print(f"{head}{'idle':>8}  (not used for hours, has room)")
            continue
        m = "-"
        if r.get("monthly_limit"):
            m = f"${(r['monthly_used'] or 0)/100:.2f}/${r['monthly_limit']/100:.0f}" + ("" if r.get("monthly_enabled") else " off")
        print(f"{head}{r['five_hour']:>7.0f}%  {fmt_reset(r.get('five_hour_resets')):10}"
              f"{(r.get('weekly') or 0):>6.0f}%  {fmt_reset(r.get('weekly_resets')):10}{m:>16}"
              + ("  (cached)" if r.get("stale") else "") + ("  (from T3)" if r.get("source") == "t3" else ""))
    if not (HOME / ".codex/auth.json").exists():
        return print_footer()
    cx = codex_usage()
    head = f"  {'codex':8}{'(Codex)':24}"
    if cx.get("error"):
        print(f"{head}{cx['error']}")
    else:
        print(f"{head}{cx['five_hour']:>7.0f}%  {fmt_reset(cx['five_hour_resets']):10}"
              f"{cx['weekly']:>6.0f}%  {fmt_reset(cx['weekly_resets']):10}{cx['plan']:>16}")
    print_footer()


def print_footer():
    print(f"\n▶ = T3 default for new threads; idle threads on a full account follow it. Auto moves it at {SWITCH_AT:.0f}% of 5h "
          f"to an account under {TARGET_MAX_5H:.0f}% (weekly < {WEEKLY_MAX:.0f}%).")


def find_service_for(acct_uuid, exclude=()):
    if not IS_MAC:
        return None
    for svc in [CC_SERVICE] + kc_services(CC_SERVICE + "-"):
        if svc in exclude:
            continue
        tok = ((kc_get(svc) or {}).get("claudeAiOauth") or {}).get("accessToken")
        if not tok:
            continue
        try:
            u = http_json("https://api.anthropic.com/api/oauth/profile",
                          {"Authorization": f"Bearer {tok}", "anthropic-beta": "oauth-2025-04-20"})
        except Exception:
            continue
        if u.get("account", {}).get("uuid") == acct_uuid:
            return svc
    return None


def share_from_main_config(name, d):
    """Share rules/skills/plugins with the main config. Symlinks on macOS, junctions/copies
    on Windows (symlinks there need Developer Mode)."""
    for f in ("CLAUDE.md", "settings.json", "skills", "plugins", "scheduled-tasks", "agents", "commands", "projects"):
        src, dst = HOME / ".claude" / f, d / f
        if src.exists() and not dst.exists() and not dst.is_symlink():
            try:
                dst.symlink_to(src)
                continue
            except OSError:
                pass
            if IS_WIN and src.is_dir():
                r = subprocess.run(["cmd", "/c", "mklink", "/J", str(dst), str(src)], capture_output=True)
                if r.returncode == 0:
                    continue
            import shutil
            if src.is_dir():
                shutil.copytree(src, dst)
            else:
                shutil.copy2(src, dst)


def cmd_login(name, email=None):
    st = load_state()
    d = HOME / f".claude-{name}"
    d.mkdir(parents=True, exist_ok=True)
    share_from_main_config(name, d)
    print("A private browser window will open. Sign in with the account you want to ADD, click Authorize,\n"
          "and if a code appears, paste it here.\n")
    env = dict(os.environ, CLAUDE_CONFIG_DIR=str(d))
    if IS_MAC:
        env["BROWSER"] = str(APP / "open_private.sh")
    if subprocess.run(["claude", "auth", "login", "--claudeai"] + (["--email", email] if email else []), env=env).returncode:
        sys.exit("Login didn't finish.")
    acct = json.loads((d / ".claude.json").read_text(encoding="utf-8")).get("oauthAccount") or {}
    for n, a in st["accounts"].items():
        if a["uuid"] == acct.get("accountUuid") and n != name:
            subprocess.run(["claude", "auth", "logout"], env=env, capture_output=True)
            sys.exit(f"\n✗ That was {acct.get('emailAddress')}, which is already '{n}'. Logged it back out, try again with the other account.")
    svc = find_service_for(acct["accountUuid"], exclude=(CC_SERVICE,))
    if IS_MAC and not svc:
        sys.exit("Couldn't find the new login in the keychain.")
    if not IS_MAC:
        svc = str(d / ".credentials.json")
    inst = t3_register(name, d, f"Claude {len(st['accounts']) + 1}")
    st["accounts"][name] = {"uuid": acct["accountUuid"], "email": acct.get("emailAddress"),
                            "service": svc, "home": str(d), "t3_instances": [inst]}
    save_state(st)
    log(f"added '{name}' = {acct.get('emailAddress')} (T3 provider {inst})")
    print(f"\n✓ Done. {acct.get('emailAddress')} is in T3 as its own Claude provider.")


def cmd_use(name, reason="(manual)"):
    st = load_state()
    a = st["accounts"].get(name) or sys.exit(f"No account '{name}'.")
    before = name_for_instance(st, t3_default_instance())
    t3_set_default(a["t3_instances"][0])
    log(f"T3 default {before or '?'} → {name} {reason}")
    notify("Claude account switched", f"New T3 threads now use {a.get('email') or name} {reason}".strip())


def is_full(r):
    return bool(r) and not r.get("error") and ((r.get("five_hour") or 0) >= SWITCH_AT or (r.get("weekly") or 0) >= WEEKLY_MAX)


def has_room(r):
    return bool(r) and not r.get("error") and (r.get("five_hour") or 0) < TARGET_MAX_5H and (r.get("weekly") or 0) < WEEKLY_MAX


def warn_token_expiry(st):
    exp = (t3_token_get() or {}).get("expires", 0)
    left = exp - time.time()
    if 0 < left < 3 * 86400 and time.time() - st.get("last_expiry_note", 0) > 86400:
        notify("cswitch approval expires soon", f"Run: cswitch connect  (expires in {left / 86400:.1f} days)")
        st["last_expiry_note"] = time.time()
        save_state(st)


def cmd_auto():
    st = load_state()
    try:
        warn_token_expiry(st)
    except Exception:
        pass
    if len(st["accounts"]) < 2:
        return
    res = poll(st)
    cur = name_for_instance(st, t3_default_instance())
    r = res.get(cur) or {}
    # 1) new threads: move T3's default if its account is full
    if cur is None or is_full(r):
        ok = sorted(((x.get("five_hour") or 0), (x.get("weekly") or 0), n) for n, x in res.items()
                    if n != cur and has_room(x))
        if ok:
            cur = ok[0][2]
            cmd_use(cur, f"({name_for_instance(st, t3_default_instance()) or '?'} 5h {r.get('five_hour', '?')}% → {cur} {ok[0][0]:.0f}%)")
        elif time.time() - st.get("last_all_full_note", 0) > 3600:
            notify("All Claude accounts near limit", "No account has room right now.")
            log(f"auto: {cur} at {r.get('five_hour')}% and no account has room")
            st["last_all_full_note"] = time.time()
            save_state(st)
            return
    # 2) existing threads: move idle/failed threads off every full account onto the default
    full = [n for n, x in res.items() if n != cur and is_full(x)]
    if full and has_room(res.get(cur) or {"five_hour": 0}):
        try:
            move_threads(st, full, cur)
        except T3NotConnected as e:
            if time.time() - st.get("last_connect_note", 0) > 6 * 3600:
                notify("cswitch can't move open threads", str(e))
                log(f"auto: {e}")
                st["last_connect_note"] = time.time()
                save_state(st)
        except Exception as e:
            log(f"auto: thread move skipped ({str(e)[:120]})")


def cmd_connect():
    """One-time (every 30 days) approval so the 2-minute job may move threads between accounts."""
    import base64, hashlib, secrets, http.server, urllib.parse, threading
    origin = json.loads((HOME / ".t3/userdata/server-runtime.json").read_text(encoding="utf-8"))["origin"]
    port = 8765
    redirect = f"http://127.0.0.1:{port}/cb"
    post = lambda url, data, ctype: json.loads(urllib.request.urlopen(urllib.request.Request(
        url, data=data, headers={"Content-Type": ctype}), timeout=30).read())
    client = post(origin + "/oauth/mcp/register", json.dumps({
        "client_name": "cswitch (Claude account rotation)", "redirect_uris": [redirect],
        "grant_types": ["authorization_code"], "response_types": ["code"],
        "token_endpoint_auth_method": "none"}).encode(), "application/json")
    verifier = secrets.token_urlsafe(48)
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
    state = secrets.token_urlsafe(16)
    q = urllib.parse.urlencode({"response_type": "code", "client_id": client["client_id"], "redirect_uri": redirect,
                                "code_challenge": challenge, "code_challenge_method": "S256", "state": state,
                                "scope": "orchestration:read orchestration:operate", "resource": origin + "/mcp"})
    got = {}

    class H(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            qs = urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query)
            if qs.get("state", [""])[0] == state:
                got.update({k: v[0] for k, v in qs.items()})
            self.send_response(200); self.send_header("Content-Type", "text/html"); self.end_headers()
            self.wfile.write(b"<h2>cswitch is connected to T3. You can close this tab.</h2>")

        def log_message(self, *a):
            pass

    srv = http.server.HTTPServer(("127.0.0.1", port), H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    # sign this browser in to the local T3 first, then open the approval page
    pr = subprocess.run([str(T3_CLI), "auth", "pairing", "create", "--ttl", "10m", "--label", "cswitch connect",
                         "--base-url", origin, "--json"], capture_output=True,
                        text=True, encoding="utf-8", errors="replace")
    try:
        pair_url = json.loads(pr.stdout).get("pairUrl")
    except Exception:
        pair_url = None
    if pair_url:
        open_url(pair_url); time.sleep(5)
    open_url(f"{origin}/oauth/mcp/authorize?{q}")
    print("Approve 'cswitch' in the browser tab that just opened (choose Full access). Waiting up to 5 min…")
    for _ in range(300):
        if got:
            break
        time.sleep(1)
    srv.shutdown()
    if not got.get("code"):
        sys.exit("No approval received." + (f" ({got.get('error')})" if got.get("error") else ""))
    tok = post(origin + "/oauth/mcp/token", urllib.parse.urlencode({
        "grant_type": "authorization_code", "code": got["code"], "redirect_uri": redirect,
        "client_id": client["client_id"], "code_verifier": verifier, "resource": origin + "/mcp"}).encode(),
        "application/x-www-form-urlencoded")
    t3_token_set(json.dumps({"token": tok["access_token"], "expires": time.time() + int(tok.get("expires_in", 0))}))
    days = int(tok.get("expires_in", 0)) // 86400
    log(f"connected to T3 (token valid {days} days, scope {tok.get('scope')})")
    with T3Mcp() as t3:
        n = len(t3.threads())
    print(f"✓ Connected. cswitch can see {n} threads and will move them when an account fills up.")


T3_RUNTIME = Path(os.environ.get("CSWITCH_T3_RUNTIME", HOME / ".t3/userdata/server-runtime.json"))
EVERY = int(os.environ.get("CSWITCH_EVERY", 120))


def t3_pid():
    """PID of the running T3 app (from its runtime file), or None if T3 is closed."""
    try:
        pid = int(json.loads(T3_RUNTIME.read_text(encoding="utf-8"))["pid"])
        return pid if process_alive(pid) else None
    except Exception:
        return None


def process_alive(pid):
    if IS_WIN:
        import ctypes
        k = ctypes.windll.kernel32
        h = k.OpenProcess(0x1000, False, pid)     # PROCESS_QUERY_LIMITED_INFORMATION
        if not h:
            return False
        code = ctypes.c_ulong()
        ok = k.GetExitCodeProcess(h, ctypes.byref(code))
        k.CloseHandle(h)
        return bool(ok) and code.value == 259     # STILL_ACTIVE
    try:
        os.kill(pid, 0)
        return True
    except OSError:
        return False


def wait_exit(pid, seconds):
    """Sleep up to `seconds`; return True as soon as `pid` exits."""
    if IS_WIN:
        import ctypes
        k = ctypes.windll.kernel32
        h = k.OpenProcess(0x00200000, False, pid)  # SYNCHRONIZE
        if not h:
            return True
        try:
            return k.WaitForSingleObject(h, int(seconds * 1000)) == 0
        finally:
            k.CloseHandle(h)
    import select
    kq = select.kqueue()
    try:
        ev = select.kevent(pid, filter=select.KQ_FILTER_PROC, flags=select.KQ_EV_ADD | select.KQ_EV_ONESHOT,
                           fflags=select.KQ_NOTE_EXIT)
        return bool(kq.control([ev], 1, seconds))
    except OSError:
        return True                  # already gone
    finally:
        kq.close()


def _watch_lock():
    f = open(APP / "watch.lock", "w")
    try:
        if IS_WIN:
            import msvcrt
            msvcrt.locking(f.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl
            fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
        return f
    except OSError:
        f.close()
        return None                  # another watcher is already running


def cmd_watch():
    """Started by launchd (macOS) or the scheduled task (Windows); checks every EVERY s."""
    lock = _watch_lock()
    if lock is None:
        return
    if not t3_pid():
        if IS_MAC:
            return                   # launchd restarts us (WatchPaths) when T3 opens
        log("watch: T3 not open yet, waiting for it")
    else:
        log("watch: T3 open, rotation running")
    while True:
        if t3_pid() is None:
            if IS_MAC:
                log("watch: T3 closed, rotation stopped")
                return
            time.sleep(30)           # Windows: the task runs at logon, so idle-wait for T3
            continue
        try:
            cmd_auto()
        except Exception as e:
            log(f"watch: check failed ({str(e)[:120]}), retrying next round")
        pid = t3_pid()
        if pid is None or wait_exit(pid, EVERY):
            time.sleep(2)            # T3 restarting? give it a moment to write its new runtime file


LABEL = "com.cswitch.watch"


def cmd_init():
    """Register the Claude account Claude Code is already logged in to as Claude 1."""
    if not T3_SETTINGS.exists():
        sys.exit("T3 Code hasn't been opened yet. Open T3 once, then run: cswitch init")
    try:
        acct = json.loads((HOME / ".claude.json").read_text(encoding="utf-8")).get("oauthAccount") or {}
    except Exception:
        acct = {}
    if not acct.get("accountUuid") or not cc_blob(HOME / ".claude"):
        sys.exit("Claude Code isn't logged in yet. Run:  claude auth login   then:  cswitch init")
    st = load_state()
    # pick up Claude instances that already existed in T3 (e.g. added by hand) and point at
    # the same config dir, so threads sitting on them also get rotated
    extra = []
    for inst, cfg in (t3_read().get("providerInstances") or {}).items():
        if inst == "claudeAgent" or cfg.get("driver") != "claudeAgent":
            continue
        home = ((cfg.get("config") or {}).get("homePath") or HOME / ".claude")
        if str(home) == str(HOME / ".claude"):
            extra.append(inst)
    st["accounts"]["main"] = {"uuid": acct["accountUuid"], "email": acct.get("emailAddress"), "service": CC_SERVICE,
                              "home": str(HOME / ".claude"), "t3_instances": ["claudeAgent"] + extra,
                              **{k: v for k, v in (st["accounts"].get("main") or {}).items() if k in ("last", "was_full")}}
    save_state(st)
    d = t3_read()
    inst = d.setdefault("providerInstances", {}).setdefault("claudeAgent", {"driver": "claudeAgent", "enabled": True})
    inst["displayName"] = "Claude 1"
    t3_write(d)
    log(f"init: Claude 1 = {acct.get('emailAddress')}")
    print(f"✓ Claude 1 = {acct.get('emailAddress')}")


def cmd_uninstall():
    if IS_WIN:
        subprocess.run(["schtasks", "/End", "/TN", "cswitch"], capture_output=True)
        subprocess.run(["schtasks", "/Delete", "/TN", "cswitch", "/F"], capture_output=True)
        (APP / "cswitch.cmd").unlink(missing_ok=True)
        T3_TOKEN_FILE.unlink(missing_ok=True)
    else:
        subprocess.run(["launchctl", "bootout", f"gui/{os.getuid()}",
                        str(HOME / f"Library/LaunchAgents/{LABEL}.plist")], capture_output=True)
        (HOME / f"Library/LaunchAgents/{LABEL}.plist").unlink(missing_ok=True)
        (HOME / ".local/bin/cswitch").unlink(missing_ok=True)
        if IS_MAC:
            subprocess.run(["security", "delete-generic-password", "-s", T3_KC], capture_output=True)
    print("✓ cswitch stopped and removed. Your Claude logins, T3 providers and threads were not touched.\n"
          f"  To also delete its files:  rm -rf \"{APP}\"")


def cmd_remove(name):
    st = load_state()
    st["accounts"].pop(name, None)
    save_state(st)
    log(f"removed '{name}' from cswitch (its login and T3 provider are untouched)")


def main(a):
    if a[:1] == ["status"]:
        cmd_status()
    elif a[:1] == ["auto"]:
        cmd_auto()
    elif a[:1] == ["login"] and len(a) >= 2:
        cmd_login(a[1], a[2] if len(a) > 2 else None)
    elif a[:1] == ["use"] and len(a) == 2:
        cmd_use(a[1])
    elif a[:1] == ["init"]:
        cmd_init()
    elif a[:1] == ["uninstall"]:
        cmd_uninstall()
    elif a[:1] == ["watch"]:
        cmd_watch()
    elif a[:1] == ["connect"]:
        cmd_connect()
    elif a[:1] == ["remove"] and len(a) == 2:
        cmd_remove(a[1])
    else:
        print(__doc__)


if __name__ == "__main__":
    main(sys.argv[1:])
