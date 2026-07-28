#!/usr/bin/env python3
import os, subprocess, sys, time, signal
from pathlib import Path
ROOT = Path(__file__).resolve().parents[1]
email = sys.argv[1] if len(sys.argv) > 1 else "user@example.com"
cmd = [str(ROOT / ".venv/bin/python"), "-u", str(ROOT / "scripts/reauth_failed_cpa.py"), "--once", "--email", email, "--timeout", "300"]
print("parent pid", os.getpid(), "pgid", os.getpgrp(), flush=True)
for s in (signal.SIGHUP, signal.SIGTERM, signal.SIGPIPE):
    try:
        signal.signal(s, signal.SIG_IGN)
    except Exception:
        pass
wlog = ROOT / "logs" / f"reauth_fg_test_{email.replace('@', '_at_')}.log"
with wlog.open("w") as lf:
    lf.write(f"start {time.time()}\n")
    lf.flush()
    p = subprocess.Popen(cmd, cwd=str(ROOT), stdout=lf, stderr=subprocess.STDOUT, start_new_session=True, env={**os.environ, "PYTHONUNBUFFERED": "1"})
    print("child pid", p.pid, flush=True)
    while True:
        rc = p.poll()
        print(f"poll rc={rc} t={time.strftime('%H:%M:%S')}", flush=True)
        if rc is not None:
            break
        time.sleep(5)
print("parent alive after child rc", p.returncode, flush=True)
text = wlog.read_text(errors="replace")
for line in text.splitlines():
    if any(k in line for k in ("REAUTH_RESULT", "WORKER", "ERROR", "FAIL", "SUCCESS")):
        print(line, flush=True)
print("TAIL", flush=True)
print("\n".join(text.splitlines()[-20:]), flush=True)
