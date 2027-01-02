"""Allow only the platform guest thread guard in Codex for the given folders, without the BB interface.

The installing owner runs it (setup.py --allow-guest-guard). It uses Codex's own app-server API, the same
calls the BB "Codex hooks" card makes, and touches no other hook. The guard must be allowed in Codex:
code 1 names the folders where it is still to be put or allowed, code 4 (not with --check) a folder Codex has not met yet. One allowed entry is enough: a code
worktree has its own copy of the project's entry next to the account's.
Usage: approve-guest-guard.py [--check] <project folder with the guard> [<folder>...]   --check only looks and writes nothing"""
import json, shutil, subprocess, sys, time
args=sys.argv[1:]; check="--check" in args; folders=[a for a in args if a!="--check"]; bad=[]; unread=[]
SUFFIX="/.bb/hooks/guest-thread-guard.py"; COMMAND="python3 "+folders[0]+SUFFIX
def ours(h):
    """This project's guard, or the same guard of another project folder of the account; the same release and the same BB."""
    c=h.get("command","")
    if c==COMMAND: return True
    if not (c.startswith("python3 /") and c.endswith(SUFFIX)): return False
    base=lambda path: json.load(open(path[:-3]+".json",encoding="utf-8"))["dataDir"]   # the same BB, not only the same file
    try: return open(c[8:],"rb").read()==open(COMMAND[8:],"rb").read() and base(c[8:])==base(COMMAND[8:])
    except (OSError,ValueError,KeyError,TypeError): return False
def works(h):
    """Allowed, switched on and called before every tool."""
    return (h["trustStatus"] in ("trusted","managed") and h.get("enabled") is not False
            and h.get("eventName")=="preToolUse" and h.get("matcher") in (None,"","*"))
if not shutil.which("codex"): print("Codex is not installed: nothing to allow"); sys.exit(0)
p=subprocess.Popen(["codex","app-server"],stdin=subprocess.PIPE,stdout=subprocess.PIPE,stderr=subprocess.DEVNULL,text=True,bufsize=1)
n=0
def req(method,params):
    global n; n+=1; i=n
    p.stdin.write(json.dumps({"jsonrpc":"2.0","id":i,"method":method,"params":params})+"\n"); p.stdin.flush()
    while True:
        line=p.stdout.readline()
        if not line: raise SystemExit("app-server closed")
        try: r=json.loads(line)
        except ValueError: continue
        if r.get("id")==i:
            if "error" in r: raise SystemExit(f"{method}: {r['error'].get('message')}")
            return r["result"]
req("initialize",{"clientInfo":{"name":"platform-guest-guard","version":"1"}})
p.stdin.write(json.dumps({"jsonrpc":"2.0","method":"initialized"})+"\n"); p.stdin.flush()
for cwd in folders:
    data=req("hooks/list",{"cwds":[cwd]})["data"]
    entry=next((d for d in data if d.get("cwd")==cwd),data[0] if data else {})
    hooks=[h for h in entry.get("hooks",[]) if h.get("command","")==COMMAND]
    others=[h for h in entry.get("hooks",[]) if h not in hooks and h.get("trustStatus")!="trusted"]
    layers=req("config/read",{"cwd":cwd,"includeLayers":True})["layers"]
    user=next(l for l in layers if l["name"].get("type")=="user" and not l["name"].get("profile") and l["name"].get("file"))
    todo=[] if check else [h for h in hooks if h["trustStatus"] not in ("trusted","managed")]
    if todo:
        res=req("config/batchWrite",{"edits":[{"keyPath":"hooks.state."+json.dumps(h["key"])+".trusted_hash","value":h["currentHash"],"mergeStrategy":"replace"} for h in todo],
            "filePath":user["name"]["file"],"expectedVersion":user["version"],"reloadUserConfig":True})
        if res.get("status")!="ok": raise SystemExit(f"write status {res}")
        try: open(folders[0]+"/.bb/hooks/guard-since","w").write(str(int(time.time()*1000)))   # the acceptance: was BB started after that
        except FileNotFoundError: pass   # no guard of its own in this folder
    after=req("hooks/list",{"cwds":[cwd]})["data"]
    after=next((d for d in after if d.get("cwd")==cwd),after[0] if after else {})
    now=[h for h in after.get("hooks",[]) if ours(h)]
    st=[(h["key"][-60:],h["trustStatus"]+("" if h.get("enabled") is not False else ", switched off")
         +("" if h.get("eventName")=="preToolUse" and h.get("matcher") in (None,"","*") else f", only {h.get('eventName')} {h.get('matcher') or ''}".rstrip())) for h in now]
    if not any(works(h) for h in now):
        bad.append(cwd)
        trust=(((user.get("config") or {}).get("projects") or {}).get(cwd) or {}).get("trust_level")
        if not now and trust!="trusted": unread.append((cwd,trust))
    print(cwd,"guard:",st or "not installed","| other untrusted hooks left as is:",len(others))
p.stdin.close(); p.terminate()
for cwd,trust in sorted(unread,key=lambda one: not one[1]):   # Codex reads the hooks of a folder only when it trusts the folder; trust is not given here
    if trust: raise SystemExit(f"Codex marks this folder untrusted and does not read its guard: {cwd}. Remove the mark in its config.toml, then run this again.")
    print(f"Codex does not know this folder yet: {cwd}. Have the first conversation with the agent, then run this again.",file=sys.stderr)
    sys.exit(4 if len(bad)==len(unread) and not check else 1)
if bad: raise SystemExit("The guest guard must be allowed in Codex (setup.py guest-guard --workspace <project folder>), folders: "+", ".join(bad))
