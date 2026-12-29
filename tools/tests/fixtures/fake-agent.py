#!/usr/bin/env python3
"""Run a JSON array of steps. Example:
[{"state":"idle"}, {"read":true}, {"state":"working"}, {"sleep":1},
 {"run":["mgr-herdr","handoff","status"]}, {"state":"done"}, {"read":true}]
Use {"wait_file":"/path"} for a barrier. The optional second argument is
a JSONL log (default SCRIPT.jsonl). Repeat read steps for subsequent turns.
"""
import argparse
import json
import os
from pathlib import Path
import subprocess
import time

parser = argparse.ArgumentParser(allow_abbrev=False)
parser.add_argument("--no-daemon", action="store_true")
parser.add_argument("-c", "--config", action="append")
parser.add_argument("-m", "--model")
parser.add_argument("--effort")
parser.add_argument("script", type=Path)
parser.add_argument("log", type=Path, nargs="?")
args = parser.parse_args()
script = args.script
log = args.log or Path(str(script) + ".jsonl")
for step in json.loads(script.read_text()):
    event = dict(step, terminal=os.getenv("HC_TERMINAL_ID"))
    if "state" in step:
        print(f"\033]7501;state={step['state']}:app=fake\033\\", end="", flush=True)
    elif "read" in step:
        event["text"] = input()
    elif "sleep" in step:
        time.sleep(step["sleep"])
    elif "wait_file" in step:
        while not Path(step["wait_file"]).exists():
            time.sleep(.1)
    elif "run" in step:
        p = subprocess.run(step["run"], text=True, capture_output=True)
        event.update(rc=p.returncode, stdout=p.stdout, stderr=p.stderr)
    else:
        raise ValueError(step)
    with log.open("a") as f:
        print(json.dumps(event), file=f)
