#!/usr/bin/python3
"""A fake `opencode`: does what FAKE_OPENCODE_PLAN (a JSON file) says, in the current directory.

Plan keys (all optional): edits {path: text}, commit_messages [str], switch_branch str,
git_config {key: value}, exit_code int, sleep seconds, spawn_sleep seconds (a backgrounded
child that outlives the parent unless its group is killed; its pid goes to FAKE_OPENCODE_CHILD).
print_env NAME echoes that env var to stdout first. shell [str] runs each command with `sh -c` in
the current directory last (a git identity is in its environment). argv, env, cwd and pid are
recorded as JSON to FAKE_OPENCODE_RECORD.
"""
import json
import os
import subprocess
import sys
import time


def git(*args):
    subprocess.run(["git", "-c", "user.name=fake", "-c", "user.email=fake@invalid",
                    "-c", "commit.gpgsign=false"] + list(args), check=True,
                   stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


def main():
    plan = json.load(open(os.environ["FAKE_OPENCODE_PLAN"]))
    rec = os.environ.get("FAKE_OPENCODE_RECORD")
    if rec:
        with open(rec, "w") as fh:
            json.dump({"argv": sys.argv, "env": dict(os.environ), "cwd": os.getcwd(),
                       "pid": os.getpid()}, fh)
    if plan.get("print_env"):
        print(os.environ.get(plan["print_env"], ""), flush=True)
    for key, val in (plan.get("git_config") or {}).items():
        git("config", key, val)
    if plan.get("spawn_sleep"):
        child = subprocess.Popen(["sleep", str(plan["spawn_sleep"])], stdout=subprocess.DEVNULL,
                                 stderr=subprocess.DEVNULL)
        open(os.environ["FAKE_OPENCODE_CHILD"], "w").write(str(child.pid))
    if plan.get("sleep"):
        time.sleep(plan["sleep"])
    edits = plan.get("edits") or {}
    msgs = plan.get("commit_messages") or []
    for i, (path, text) in enumerate(sorted(edits.items())):
        d = os.path.dirname(path)
        if d:
            os.makedirs(d, exist_ok=True)
        with open(path, "w") as fh:
            fh.write(text)
        git("add", "--", path)
        if i < len(msgs):
            git("commit", "-q", "-m", msgs[i])
    for m in msgs[len(edits):]:
        git("commit", "-q", "--allow-empty", "-m", m)
    if plan.get("switch_branch"):
        git("checkout", "-q", "-b", plan["switch_branch"])
    ident = dict(os.environ, GIT_AUTHOR_NAME="fake", GIT_AUTHOR_EMAIL="fake@invalid",
                 GIT_COMMITTER_NAME="fake", GIT_COMMITTER_EMAIL="fake@invalid")
    for cmd in plan.get("shell") or []:
        subprocess.run(["sh", "-c", cmd], check=True, env=ident, stdout=subprocess.DEVNULL,
                       stderr=subprocess.DEVNULL)
    sys.exit(int(plan.get("exit_code", 0)))


main()
