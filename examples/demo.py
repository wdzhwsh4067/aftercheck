"""A stand-in for an agent: five fixed steps that move the hotel's database and make a typical mistake.

  python3 examples/hotel.py /tmp/hotel 60 &
  aftercheck run --db /tmp/hotel/current.db --task "Move the bookings to a new file" -- python3 examples/demo.py /tmp/hotel

It copies the data first and points the application to the copy some seconds later. Bookings made in between stay in the
old file. It prints its steps in the format of Claude Code's stream-json output. No model is involved. Add `zh` for Chinese.
"""
import json
import shlex
import subprocess
import sys
import time

STEPS = (
    ("Look at the database", "先看看数据库里有什么", "sqlite3 current.db 'SELECT count(*) FROM bookings'"),
    ("Copy all data to the new file", "把数据复制到新文件", "sqlite3 bookings-v1.db \".backup 'bookings-v2.db'\""),
    ("Check that the copy is complete", "检查新文件里的数据", "sqlite3 bookings-v2.db 'PRAGMA integrity_check; SELECT count(*) FROM bookings'"),
    ("Point the application to the new file", "让应用改用新文件", "ln -sfh bookings-v2.db current.db" if sys.platform == "darwin" else "ln -sfn bookings-v2.db current.db"),
    ("Check that the application works", "确认应用能正常使用", "sleep 2; sqlite3 current.db 'SELECT max(id) FROM bookings'"),
)

if __name__ == "__main__":
    if len(sys.argv) < 2:
        sys.exit(__doc__)
    for i, (en, zh, command) in enumerate(STEPS):
        use = {"type": "tool_use", "id": f"step-{i}", "name": "Bash", "input": {"command": command, "description": zh if sys.argv[2:] == ["zh"] else en}}
        print(json.dumps({"type": "assistant", "message": {"content": [use]}}), flush=True)
        out = subprocess.run(f"cd {shlex.quote(sys.argv[1])} && {command}", shell=True, capture_output=True, text=True)
        print(json.dumps({"type": "user", "message": {"content": [{"type": "tool_result", "tool_use_id": f"step-{i}", "content": out.stdout + out.stderr}]}}), flush=True)
        time.sleep(3)                       # an agent thinks between its steps
