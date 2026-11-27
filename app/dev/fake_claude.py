#!/usr/bin/env python3
"""Stand-in for `claude` used to test the web UI without spending usage.

    HP_CLAUDE=app/dev/fake_claude.py python3 app/server.py

It reads the prompt from stdin, pretends to run nine sub-agents, and writes a
small PANEL.md and RESUME-IMPROVED.md into .hiring-panel/<today>-fake-run/.
"""
import json
import os
import sys
import time

if "--version" in sys.argv:
    print("0.0.0 (fake claude)")
    sys.exit(0)

prompt = sys.stdin.read()
delay = float(os.environ.get("FAKE_DELAY", "0.3"))


def emit(obj):
    print(json.dumps(obj, ensure_ascii=False), flush=True)


emit({"type": "system", "subtype": "init"})
names = ["Automated screen", "Hiring manager", "Team lead", "Another applicant", "CEO", "Recruiter", "Teammate",
         "Screen re-check", "Hiring manager re-check"]
for i, n in enumerate(names):
    tid = "toolu_%d" % i
    emit({"type": "assistant", "parent_tool_use_id": None,
          "message": {"content": [{"type": "tool_use", "id": tid, "name": "Task", "input": {"description": n}}]}})
    emit({"type": "assistant", "parent_tool_use_id": tid,
          "message": {"content": [{"type": "tool_use", "id": "sub%d" % i, "name": "Read", "input": {"file_path": "x"}}]}})
    time.sleep(delay)
    emit({"type": "user", "parent_tool_use_id": None,
          "message": {"content": [{"type": "tool_result", "tool_use_id": tid, "content": "ok"}]}})
    if i == 6:
        time.sleep(delay)

root = os.getcwd()
d = os.path.join(root, ".hiring-panel", time.strftime("%Y-%m-%d") + "-fake-run")
os.makedirs(d, exist_ok=True)
facts = "facts" in prompt.lower() or "FACTS" in prompt
with open(os.path.join(d, "PANEL.md"), "w", encoding="utf-8") as f:
    f.write("# Hiring Panel — fake run\n\n## 1. 일곱 명의 판정\n\n| 리뷰어 | 판정 |\n|---|---|\n| 자동 스크린 | **REJECT** |\n"
            "| 채용 매니저 | **INTERVIEW** |\n\n## 2. 실수 목록\n\n1. **숫자 없음** — \"Led a team\"\n   - 왜: 규모가 없음\n   - 지적: S, HM\n\n"
            "프롬프트 첫 줄: `%s`\n\n사실 반영: %s\n" % (prompt.splitlines()[0], "yes" if facts else "no"))
emit({"type": "assistant", "parent_tool_use_id": None,
      "message": {"content": [{"type": "tool_use", "id": "w1", "name": "Write",
                               "input": {"file_path": os.path.join(d, "PANEL.md")}}]}})
with open(os.path.join(d, "RESUME-IMPROVED.md"), "w", encoding="utf-8") as f:
    f.write("# Jane Doe\n\n- Led a team of [ADD: 팀 인원] people\n- Cut costs by [ADD: 절감액]\n")
emit({"type": "result", "subtype": "success", "is_error": False, "total_cost_usd": 0,
      "result": "- 자동 스크린: REJECT → PASS\n- 채용 매니저: INTERVIEW → INTERVIEW\n- 파일: `.hiring-panel/…-fake-run/`"})
