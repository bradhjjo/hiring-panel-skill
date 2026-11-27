# Hiring Panel 웹 화면

`/hiring-panel` 스킬을 브라우저 화면으로 쓰는 도구입니다. 화면은 하나이고, 어디서 여느냐에 따라 실행 방식이 바뀝니다.

| | 로컬 모드 | Claude 앱 모드 |
|---|---|---|
| 여는 곳 | `python3 app/server.py` → http://127.0.0.1:8787 | Claude 사이드바에 고정한 페이지 |
| 심사하는 것 | 이 폴더의 스킬 (`.claude/skills/hiring-panel/SKILL.md`)을 Claude Code가 그대로 실행 | 페이지 안에 옮겨 둔 같은 지시문으로 Claude를 직접 호출 |
| 결과 위치 | `.hiring-panel/<날짜>-<직무>/` (터미널에서 돌린 것과 같음) | 페이지 안 (나만 보임), 파일로 저장 가능 |
| 서식 유지 | .docx·LaTeX·Markdown은 원래 형식 그대로 | 개선본은 항상 Markdown |
| 필요한 것 | Python 3.8+, Claude Code (`claude`) 로그인 | 없음 |

두 모드 모두 사용량은 본인 Claude 플랜에서 나갑니다. 한 번 심사하면 Claude를 9~10번 부릅니다.

## 로컬 모드 실행

```bash
cd hiring-panel-v3
python3 app/server.py
```

브라우저에서 http://127.0.0.1:8787 을 엽니다. 추가 설치는 없습니다(표준 라이브러리만 사용).

서버는 업로드한 파일을 `app/.uploads/`에 두고, 이 폴더에서 다음과 같이 Claude Code를 헤드리스로 실행합니다.

```
claude -p --output-format stream-json --verbose --permission-mode acceptEdits \
       --allowedTools "Read,Write,Edit,Glob,Grep,Task,Agent,TodoWrite,Bash(pdftotext:*),..."
```

프롬프트는 `/hiring-panel <이력서 경로>  job posting: <공고 경로> · role: <직무>` 형태로 넘어갑니다. 화면의 진행 표시는 Claude Code가 띄우는 하위 에이전트 수를 세서 보여줍니다.

환경 변수:

- `HP_PORT` (기본 8787), `HP_HOST` (기본 127.0.0.1, 다른 기기에서 접속하게 열지 마세요)
- `HP_CLAUDE`: `claude` 실행 파일 경로
- `HP_ALLOWED_TOOLS`: 허용 도구 목록 (쉼표 구분)
- `HP_CLAUDE_ARGS`: 추가 인자 (예: `--model claude-opus-5-5`)

사용량을 쓰지 않고 화면만 시험하려면:

```bash
HP_CLAUDE=app/dev/fake_claude.py python3 app/server.py
```

## Claude 앱 모드

같은 `app/static/index.html`을 Claude 페이지로 올려 사이드바에 고정해 두었습니다. 페이지는 Claude 앱 안에서 열리면 스스로 앱 모드로 바뀝니다. PDF·DOCX는 브라우저에서 글자를 뽑아 읽고, 스캔본처럼 글자가 없으면 텍스트를 붙여넣으라고 안내합니다.

스킬(`SKILL.md`)을 고치면 로컬 모드에는 바로 반영됩니다. 앱 모드에는 `index.html` 안의 지시문(`screenPrompt`, `hmPrompt`, `readerPrompt`, 정리·재작성 프롬프트)을 같이 고쳐서 다시 올려야 합니다.

## 참고

이 결과는 언어모델이 만든 구조화된 2차 의견입니다. 면접이나 합격을 보장하지 않습니다. 스킬 원작자: Alex Chen (@nocodealex) · chen.media
