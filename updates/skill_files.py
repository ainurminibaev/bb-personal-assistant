"""What a plugin's folder is made of and what the plugin keeps in BB. Runs as the installation's account: imported by the
installer, given as text to `python3 -I -c` by the update executor (updates/skills.py). Reads only.

    python3 -I -c <this file> '{"folder": "...", "data": "<BB data folder>", "id": "<plugin>"}'
    → {"more": why it is not only skills | null, "skills": [names], "keeps": what it keeps | null}
"""
import json
import os
import re
import sqlite3
import sys
from pathlib import Path

MANIFEST = {"name", "description", "branding", "server", "skills"}
PACKAGE = {"name", "version", "description", "type", "private", "license", "author", "repository", "homepage", "keywords",
           "engines", "bb", "scripts"}
SCRIPTS = {"test", "check"}   # the others are run by npm itself at one moment or another
TOP = re.compile(r"package\.json|package-lock\.json|server\.ts|skills|tests?|\.gitignore|(README|CHANGELOG|LICENSE|NOTICE)[\w.-]*")
# BB requires a server entry. The only one accepted is a function that does nothing.
# Comments before it end where JavaScript ends them: at U+2028 and U+2029 too, what follows is code.
NOTHING = re.compile(r"\s*(?://[^\n\r\u2028\u2029]*[\n\r]\s*)*export default function \w*\(\s*_\w*\s*(?::\s*unknown\s*)?\)\s*(?::\s*void\s*)?\{\s*\}\s*;?\s*", re.ASCII)
FRONT = {"name", "description", "license", "metadata", "compatibility", "version"}   # no hooks, no permissions of its own
TABLES = ("plugin_kv", "plugin_settings", "plugin_schedules", "plugin_state_snapshots", "thread_plugin_metadata")


def only_skills(folder, built=True):
    """(why the plugin is more than skills or None, the names of its skills). By what is inside, not by the name.
    `built`: the folder BB has built its own files in; a tag that brings such files itself is refused."""
    folder = Path(folder)
    try:
        for place, folders, files in os.walk(folder):
            for name in folders + files:
                if os.path.islink(os.path.join(place, name)):
                    return f"a link: {name}", []
        for entry in sorted(p.name for p in folder.iterdir()):
            if not (built and entry in ("dist", "node_modules")) and not TOP.fullmatch(entry):
                return f"{entry} in the package", []
        package = json.loads((folder / "package.json").read_text(encoding="utf-8"))
        if set(package) - PACKAGE:
            return f"{sorted(set(package) - PACKAGE)[0]} in package.json", []
        if set(package.get("scripts") or {}) - SCRIPTS:
            return "scripts in package.json", []
        manifest = package["bb"]
        if set(manifest) - MANIFEST:
            return f"{sorted(set(manifest) - MANIFEST)[0]} in the manifest", []
        if manifest["server"] != "./server.ts" or manifest["skills"] != ["skills"]:
            return "another entry in the manifest", []
        if not NOTHING.fullmatch((folder / "server.ts").read_bytes().decode("utf-8")):
            return "server.ts does something", []
        names = []
        for path in sorted(p for p in (folder / "skills").rglob("*") if p.name.lower() == "skill.md"):
            why, name = _skill(path)
            if why:
                return f"{path.relative_to(folder)}: {why}", []
            names.append(name)
        for path in (folder / "skills").rglob("*"):
            if path.name.lower() in ("openai.yaml", "openai.yml") and _needs(path):
                return f"{path.relative_to(folder)}: dependencies", []   # Codex is asked to connect them
    except (OSError, ValueError, KeyError, TypeError, AttributeError) as error:
        return f"not read: {type(error).__name__}", []
    return (None, names) if names else ("no skills", [])


def _skill(path):
    import yaml
    text = path.read_text(encoding="utf-8")
    parts = re.match(r"---\r?\n(.*?)\r?\n---\r?\n", text, re.S)
    try:
        front = yaml.safe_load(parts[1]) if parts else None
    except yaml.YAMLError:
        front = None
    if not isinstance(front, dict) or not isinstance(front.get("name"), str):
        return "no heading", None
    if set(map(str, front)) - FRONT:
        return f"{sorted(set(map(str, front)) - FRONT)[0]} in the heading", None
    if "!`" in text or "```!" in text:   # wherever in a line it stands
        return "a command that runs when the skill is opened", None
    return None, front["name"]


def _needs(path):
    import yaml
    try:
        said = yaml.safe_load(path.read_text(encoding="utf-8"))
    except yaml.YAMLError:
        return True
    return not isinstance(said, dict) or bool(said.get("dependencies"))


def keeps(data, plugin):
    """What BB keeps for the plugin and would delete together with it, or None."""
    data = Path(data)
    base = sqlite3.connect(f"file:{data / 'bb.db'}?mode=ro", uri=True, timeout=10)
    try:
        for table in TABLES:
            if base.execute(f"select 1 from {table} where plugin_id = ? limit 1", (plugin,)).fetchone():
                return table
    except sqlite3.Error:
        return "not known: BB keeps it otherwise"
    finally:
        base.close()
    if any(name != "plugin.log" for _, _, files in os.walk(data / "plugins" / plugin) for name in files):
        return "files"
    secrets = data / "plugins" / "secrets"
    if secrets.is_dir() and any(p.name == plugin or p.name.startswith(plugin + ".") for p in secrets.iterdir()):
        return "secrets"
    return None


if __name__ == "__main__":
    asked = json.loads(sys.argv[1])
    answer = {}
    if asked.get("folder"):
        answer["more"], answer["skills"] = only_skills(asked["folder"], asked.get("built", True))
    if asked.get("id"):
        answer["keeps"] = keeps(asked["data"], asked["id"])
    print(json.dumps(answer))
