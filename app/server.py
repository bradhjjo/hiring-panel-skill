#!/usr/bin/env python3
"""Local web UI for the /hiring-panel skill.

Runs Claude Code headless (`claude -p`) in the repository folder, so the
skill in .claude/skills/hiring-panel is the one that does the work, and
results land in .hiring-panel/ exactly as they do from the terminal.

Standard library only. Python 3.8+.
    python3 app/server.py          ->  http://127.0.0.1:8787
"""
import base64
import json
import os
import re
import shlex
import shutil
import subprocess
import sys
import threading
import time
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import unquote, urlparse

APP = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(APP)
STATIC = os.path.join(APP, "static")
UPLOADS = os.path.join(APP, ".uploads")
RUNS = os.path.join(ROOT, ".hiring-panel")

HOST = os.environ.get("HP_HOST", "127.0.0.1")
PORT = int(os.environ.get("HP_PORT", "8787"))
CLAUDE = os.environ.get("HP_CLAUDE") or shutil.which("claude")
ALLOWED_TOOLS = os.environ.get(
    "HP_ALLOWED_TOOLS",
    "Read,Write,Edit,Glob,Grep,Task,Agent,TodoWrite,"
    "Bash(pdftotext:*),Bash(mkdir:*),Bash(date:*),Bash(ls:*),Bash(file:*)",
)
EXTRA_ARGS = shlex.split(os.environ.get("HP_CLAUDE_ARGS", ""))
MAX_UPLOAD = 20 * 1024 * 1024
SAFE_NAME = re.compile(r"^(?!\.+$)[\w.\-]+$", re.UNICODE)  # no "." or ".."
# Host header values this server answers to; anything else (e.g. DNS rebinding) gets 403.
ALLOWED_HOSTS = {"%s:%d" % (h, PORT) for h in ("127.0.0.1", "localhost", "[::1]", HOST)}

JOBS = {}
JOBS_LOCK = threading.Lock()


def safe_filename(name, fallback):
    name = os.path.basename(name or "").strip()
    name = re.sub(r"[^\w.\-]", "_", name, flags=re.UNICODE)[:120].lstrip(".")
    return name or fallback


def rel(path):
    return os.path.relpath(path, ROOT)


def list_runs():
    out = []
    if not os.path.isdir(RUNS):
        return out
    for name in os.listdir(RUNS):
        d = os.path.join(RUNS, name)
        if not os.path.isdir(d) or not SAFE_NAME.match(name):
            continue
        files = sorted(f for f in os.listdir(d) if os.path.isfile(os.path.join(d, f)))
        panel = os.path.join(d, "PANEL.md")
        mtime = os.path.getmtime(panel) if os.path.exists(panel) else os.path.getmtime(d)
        out.append({"name": name, "files": files, "hasPanel": "PANEL.md" in files, "mtime": mtime})
    out.sort(key=lambda r: r["mtime"], reverse=True)
    return out


def read_run(name):
    if not SAFE_NAME.match(name):
        return None
    d = os.path.join(RUNS, name)
    if not os.path.isdir(d):
        return None
    files = sorted(f for f in os.listdir(d) if os.path.isfile(os.path.join(d, f)))
    data = {"name": name, "files": files, "panel": None, "resumeName": None, "resume": None}
    if "PANEL.md" in files:
        with open(os.path.join(d, "PANEL.md"), encoding="utf-8", errors="replace") as f:
            data["panel"] = f.read()
    for f in files:
        if f.startswith("RESUME-IMPROVED"):
            data["resumeName"] = f
            if os.path.splitext(f)[1].lower() in (".md", ".txt", ".tex", ".markdown"):
                with open(os.path.join(d, f), encoding="utf-8", errors="replace") as fh:
                    data["resume"] = fh.read()
            break
    return data


def build_prompt(resume_rel, role, jd_rel, lang, facts):
    job = []
    if jd_rel:
        job.append("job posting: " + jd_rel)
    if role:
        job.append("role: " + role)
    prompt = "/hiring-panel " + resume_rel + ("  " + " · ".join(job) if job else "")
    notes = [
        "",
        "",
        "This run comes from a local web UI and nobody can answer questions mid-run. "
        "Do not stop to ask: if something is unclear, make the most reasonable choice and label it \"assumed\".",
        "Never overwrite an earlier run: if the .hiring-panel/<date>-<role>/ folder already exists, "
        "add -2, -3, ... to the folder name and write there.",
    ]
    if lang == "ko":
        notes.append("Write PANEL.md and the chat summary in Korean (keep quoted resume lines as they are).")
    if facts:
        notes.append(
            "The user answered some [ADD] questions. These are facts the user told you; use them in the rebuild:"
        )
        notes.extend("- " + f for f in facts)
    return prompt + "\n".join(notes)


class Job:
    def __init__(self, jid, prompt):
        self.id = jid
        self.prompt = prompt
        self.status = "running"  # running | done | error | cancelled
        self.started = time.time()
        self.ended = None
        self.agents_started = 0
        self.agents_done = 0
        self.agent_names = []
        self.agent_done = []  # same order as agent_names: True once that sub-agent returned
        self.events = []
        self.result = None
        self.error = None
        self.cost = None
        self.run_dir = None
        self.proc = None
        self.stderr = []
        self.lock = threading.Lock()

    def log(self, kind, text):
        with self.lock:
            self.events.append({"t": round(time.time() - self.started, 1), "kind": kind, "text": text[:400]})
            if len(self.events) > 300:
                self.events = self.events[-300:]

    def view(self, since=0):
        with self.lock:
            return {
                "id": self.id,
                "status": self.status,
                "elapsed": round((self.ended or time.time()) - self.started),
                "agentsStarted": self.agents_started,
                "agentsDone": self.agents_done,
                "agentNames": list(self.agent_names),
                "agents": [{"name": n, "done": d} for n, d in zip(self.agent_names, self.agent_done)],
                "events": self.events[since:],
                "eventCount": len(self.events),
                "result": self.result,
                "error": self.error,
                "cost": self.cost,
                "runDir": self.run_dir,
            }


def handle_stream_line(job, line, pending_agents):
    try:
        ev = json.loads(line)
    except ValueError:
        return
    t = ev.get("type")
    top = ev.get("parent_tool_use_id") is None
    if t == "assistant":
        for block in (ev.get("message") or {}).get("content") or []:
            if block.get("type") == "tool_use":
                name = block.get("name", "")
                inp = block.get("input") or {}
                if top and name in ("Task", "Agent"):
                    desc = inp.get("description") or inp.get("subagent_type") or "심사관"
                    with job.lock:
                        pending_agents[block.get("id")] = len(job.agent_names)
                        job.agents_started += 1
                        job.agent_names.append(desc)
                        job.agent_done.append(False)
                    job.log("agent", desc)
                elif top and name in ("Write", "Edit"):
                    p = inp.get("file_path", "")
                    job.log("write", p)
                    m = re.search(r"\.hiring-panel/([\w.\-]+)/", p.replace("\\", "/"))
                    if m:
                        job.run_dir = m.group(1)
                elif top and name == "Read":
                    job.log("read", inp.get("file_path", ""))
            elif block.get("type") == "text" and top:
                txt = (block.get("text") or "").strip()
                if txt:
                    job.log("text", txt.splitlines()[0])
    elif t == "user":
        for block in (ev.get("message") or {}).get("content") or []:
            if isinstance(block, dict) and block.get("type") == "tool_result":
                if block.get("tool_use_id") in pending_agents:
                    idx = pending_agents.pop(block.get("tool_use_id"))
                    with job.lock:
                        job.agents_done += 1
                        job.agent_done[idx] = True
    elif t == "result":
        with job.lock:
            job.result = ev.get("result")
            job.cost = ev.get("total_cost_usd")
            if ev.get("is_error"):
                job.error = ev.get("result") or "Claude Code가 오류로 끝났습니다."


def run_job(job):
    before = {r["name"]: r["mtime"] for r in list_runs()}
    cmd = [
        CLAUDE, "-p",
        "--output-format", "stream-json", "--verbose",
        "--permission-mode", "acceptEdits",
        "--allowedTools", ALLOWED_TOOLS,
    ] + EXTRA_ARGS
    job.log("text", "Claude Code 시작")
    try:
        proc = subprocess.Popen(
            cmd, cwd=ROOT, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            text=True, encoding="utf-8", errors="replace", bufsize=1,
        )
    except OSError as e:
        with job.lock:
            job.status, job.error, job.ended = "error", "claude 실행 실패: %s" % e, time.time()
        return
    job.proc = proc

    def drain_err():
        for l in proc.stderr:
            job.stderr.append(l.rstrip())
            del job.stderr[:-50]

    threading.Thread(target=drain_err, daemon=True).start()
    try:
        proc.stdin.write(job.prompt)
        proc.stdin.close()
    except OSError:
        pass
    pending = {}  # tool_use_id -> index in job.agent_names
    for line in proc.stdout:
        line = line.strip()
        if line:
            handle_stream_line(job, line, pending)
    code = proc.wait()

    if not job.run_dir:
        for r in list_runs():
            if r["hasPanel"] and r["mtime"] > before.get(r["name"], 0) and r["mtime"] >= job.started - 1:
                job.run_dir = r["name"]
                break
    with job.lock:
        job.ended = time.time()
        if job.status == "cancelled":
            return
        if code != 0 and not job.error:
            tail = "\n".join(job.stderr[-8:]) or "종료 코드 %d" % code
            job.error = "Claude Code가 비정상 종료했습니다.\n" + tail
        if job.error:
            job.status = "error"
        elif not job.run_dir:
            job.status = "error"
            job.error = "심사는 끝났지만 .hiring-panel/ 아래에서 결과 폴더를 찾지 못했습니다."
        else:
            job.status = "done"


def decode_upload(obj, label):
    if not isinstance(obj, dict) or not obj.get("data"):
        return None, None
    try:
        raw = base64.b64decode(obj["data"].split(",")[-1], validate=False)
    except (ValueError, TypeError):
        raise ValueError("%s 파일을 읽을 수 없습니다." % label)
    if len(raw) > MAX_UPLOAD:
        raise ValueError("%s 파일이 20MB를 넘습니다." % label)
    return safe_filename(obj.get("name"), label + ".bin"), raw


def create_job(body):
    with JOBS_LOCK:
        if any(j.status == "running" for j in JOBS.values()):
            raise ValueError("이미 심사가 돌고 있습니다. 끝난 뒤 다시 시도하세요.")
    if not CLAUDE:
        raise ValueError("claude 명령을 찾지 못했습니다. Claude Code를 설치하거나 HP_CLAUDE로 경로를 지정하세요.")
    role = (body.get("role") or "").strip()[:200]
    jd_text = (body.get("jdText") or "").strip()
    resume_text = (body.get("resumeText") or "").strip()
    lang = "ko" if body.get("lang", "ko") == "ko" else "en"
    facts = [str(f).strip()[:500] for f in (body.get("facts") or []) if str(f).strip()][:30]

    has_resume = bool((body.get("resume") or {}).get("data")) or bool(resume_text)
    has_jd = bool((body.get("jd") or {}).get("data")) or bool(jd_text)
    if not has_resume:
        raise ValueError("이력서 파일이나 텍스트를 넣어 주세요.")
    if not role and not has_jd:
        raise ValueError("지원 직무명이나 채용 공고 중 하나는 넣어 주세요.")

    jid = time.strftime("%Y%m%d-%H%M%S") + "-" + uuid.uuid4().hex[:6]
    up = os.path.join(UPLOADS, jid)
    os.makedirs(up, exist_ok=True)

    name, raw = decode_upload(body.get("resume"), "resume")
    if raw is not None:
        resume_path = os.path.join(up, name)
        with open(resume_path, "wb") as f:
            f.write(raw)
    elif resume_text:
        resume_path = os.path.join(up, "resume.txt")
        with open(resume_path, "w", encoding="utf-8") as f:
            f.write(resume_text)
    else:
        raise ValueError("이력서 파일이나 텍스트를 넣어 주세요.")

    jd_rel = None
    jname, jraw = decode_upload(body.get("jd"), "jd")
    if jraw is not None:
        p = os.path.join(up, jname)
        with open(p, "wb") as f:
            f.write(jraw)
        jd_rel = rel(p)
    elif jd_text:
        p = os.path.join(up, "job-posting.md")
        with open(p, "w", encoding="utf-8") as f:
            f.write(jd_text)
        jd_rel = rel(p)
    if not role and not jd_rel:
        raise ValueError("지원 직무명이나 채용 공고 중 하나는 넣어 주세요.")

    job = Job(jid, build_prompt(rel(resume_path), role, jd_rel, lang, facts))
    with JOBS_LOCK:
        JOBS[jid] = job
    threading.Thread(target=run_job, args=(job,), daemon=True).start()
    return job


class Handler(BaseHTTPRequestHandler):
    server_version = "HiringPanel/1.0"

    def log_message(self, fmt, *args):
        if os.environ.get("HP_DEBUG"):
            sys.stderr.write("%s - %s\n" % (self.address_string(), fmt % args))

    def send_json(self, obj, code=200):
        data = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(data)

    def send_file(self, path, ctype, download_name=None):
        with open(path, "rb") as f:
            data = f.read()
        self.send_response(200)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        if download_name:
            self.send_header("Content-Disposition", "attachment; filename*=UTF-8''%s" % download_name)
        self.end_headers()
        self.wfile.write(data)

    def host_ok(self):
        return self.headers.get("Host", "").lower() in ALLOWED_HOSTS

    def same_origin(self):
        origin = self.headers.get("Origin")
        if not origin:
            return True
        host = self.headers.get("Host", "")
        return urlparse(origin).netloc == host

    def do_GET(self):
        if not self.host_ok():
            return self.send_json({"error": "forbidden"}, 403)
        path = unquote(urlparse(self.path).path)
        if path in ("/", "/index.html"):
            return self.send_file(os.path.join(STATIC, "index.html"), "text/html; charset=utf-8")
        if path == "/api/health":
            version = None
            if CLAUDE:
                try:
                    version = subprocess.run([CLAUDE, "--version"], capture_output=True, text=True,
                                             timeout=15).stdout.strip()
                except (OSError, subprocess.SubprocessError):
                    version = None
            skill = os.path.exists(os.path.join(ROOT, ".claude", "skills", "hiring-panel", "SKILL.md"))
            return self.send_json({"claude": CLAUDE, "version": version, "skill": skill, "root": ROOT})
        if path == "/api/runs":
            return self.send_json({"runs": list_runs()})
        m = re.match(r"^/api/runs/([^/]+)/files/([^/]+)$", path)
        if m:
            name, fname = m.group(1), m.group(2)
            p = os.path.join(RUNS, name, fname)
            if SAFE_NAME.match(name) and SAFE_NAME.match(fname) and os.path.isfile(p):
                return self.send_file(p, "application/octet-stream", fname)
            return self.send_json({"error": "없는 파일입니다."}, 404)
        m = re.match(r"^/api/runs/([^/]+)$", path)
        if m:
            data = read_run(m.group(1))
            return self.send_json(data) if data else self.send_json({"error": "없는 심사입니다."}, 404)
        m = re.match(r"^/api/jobs/([\w\-]+)$", path)
        if m:
            job = JOBS.get(m.group(1))
            if not job:
                return self.send_json({"error": "없는 작업입니다."}, 404)
            qs = urlparse(self.path).query
            since = int(re.search(r"since=(\d+)", qs).group(1)) if "since=" in qs else 0
            return self.send_json(job.view(since))
        if path == "/api/jobs":
            running = [j.view(0) for j in JOBS.values() if j.status == "running"]
            return self.send_json({"running": running[0] if running else None})
        self.send_json({"error": "not found"}, 404)

    def do_POST(self):
        if not self.host_ok() or not self.same_origin():
            return self.send_json({"error": "forbidden"}, 403)
        path = urlparse(self.path).path
        length = int(self.headers.get("Content-Length") or 0)
        if length > MAX_UPLOAD * 3:
            return self.send_json({"error": "요청이 너무 큽니다."}, 413)
        try:
            body = json.loads(self.rfile.read(length) or b"{}")
        except ValueError:
            return self.send_json({"error": "잘못된 요청입니다."}, 400)
        if path == "/api/jobs":
            try:
                job = create_job(body)
            except ValueError as e:
                return self.send_json({"error": str(e)}, 400)
            return self.send_json({"id": job.id})
        m = re.match(r"^/api/jobs/([\w\-]+)/cancel$", path)
        if m:
            job = JOBS.get(m.group(1))
            if job and job.status == "running" and job.proc:
                with job.lock:
                    job.status = "cancelled"
                job.proc.terminate()
            return self.send_json({"ok": True})
        self.send_json({"error": "not found"}, 404)


def main():
    os.makedirs(UPLOADS, exist_ok=True)
    srv = ThreadingHTTPServer((HOST, PORT), Handler)
    print("Hiring Panel UI  →  http://%s:%d" % (HOST, PORT))
    print("repo: %s" % ROOT)
    print("claude: %s" % (CLAUDE or "찾을 수 없음 (HP_CLAUDE로 지정)"))
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        for j in JOBS.values():
            if j.status == "running" and j.proc:
                j.proc.terminate()


if __name__ == "__main__":
    main()
