# 배드민턴 리그전 대진표 (웹앱)

별무리학교 배드민턴 리그전용 단일 화면 웹앱입니다. 링크만 있으면 피클 앱 없이 어떤 브라우저에서든
대진표를 보고 점수를 입력할 수 있고, 5초마다 자동으로 동기화됩니다.

- 한 주소에 **리그전 1개**만 운영합니다.
- **잠금 없음**: 링크를 아는 사람은 누구나 설정·선수 이름·점수·초기화를 할 수 있습니다.
- 점수는 **경기별 API**(`PUT /api/matches/{idx}/score`)로 저장해, 서로 다른 코트에서 동시에 입력해도
  서로의 기록을 덮어쓰지 않습니다.
- 선수 이름은 모두 `textContent`로만 그려서 XSS가 통하지 않습니다.

## 구성

| 파일 | 역할 |
|---|---|
| `app.py` | FastAPI 라우트, 정적 파일 서빙 |
| `store.py` | SQLite 영속화, `version` 증가, 경기별 점수 저장 |
| `league.py` | 균등 배정 대진표 생성, 순위 계산 (순수 함수) |
| `static/index.html` | 화면 2단계(설정 → 진행 보드) + 5초 폴링 |
| `tests/` | 대진표 균등 배정, 동시 점수 입력 API, 순위 계산 테스트 |

## API

| 메서드 | 경로 | 설명 |
|---|---|---|
| GET | `/api/state` | 현재 리그 전체 상태 (`version`, `settings`, `matches`, `scores`) |
| POST | `/api/start` | 설정 저장 + 대진표 생성 (`regenerate: true`면 새 조합) |
| PUT | `/api/matches/{idx}/score` | 경기 하나의 점수만 저장 (`{"s1": 11}` 처럼 한쪽만 보내도 됨) |
| POST | `/api/scores/reset` | 모든 점수 비우기 (대진표는 유지) |
| POST | `/api/restore` | 브라우저에 저장된 기록으로 리그 복구 (서버가 비어 있을 때만) |
| GET | `/api/health` | 헬스체크 |

`version`은 모든 쓰기마다 1씩 증가합니다. 화면은 5초마다 `/api/state`를 받아 version이 바뀐 경우에만
DOM을 갱신하고, 입력 중인 칸(`document.activeElement`)은 건드리지 않습니다.

## 로컬 실행

```bash
pip install -r requirements-dev.txt
uvicorn app:app --reload --port 8000
# http://127.0.0.1:8000
python -m pytest -q
```

## Render 배포

`render.yaml` 블루프린트(무료 Web Service, Singapore)가 들어 있습니다. 대시보드에서 저장소를 고르고
`python` 런타임 / Build `pip install -r requirements.txt` /
Start `uvicorn app:app --host 0.0.0.0 --port $PORT` 로도 만들 수 있습니다.

**무료 플랜 주의**: 인스턴스가 15분 이상 놀면 잠들고, 다시 깨어날 때 첫 응답이 50초쯤 걸립니다.
무료 플랜은 디스크가 휘발성이라 재시작·재배포 때 `data/league.db`(SQLite)가 초기화됩니다.
리그 당일에는 여러 기기가 5초마다 접속하므로 잠들지 않지만, 오래 비워 두면 기록이 사라질 수 있습니다.

**그래서 기록 사본이 브라우저에도 남습니다**: 리그를 보고 있는 기기는 마지막 상태를 `localStorage`에 저장하고,
서버가 빈 상태로 돌아오면 화면 위에 `⚠️ 서버 기록이 비어 있습니다 — 이 기기의 기록으로 복구` 카드를 띄웁니다.
버튼 한 번이면 서버에 다시 기록됩니다(진행 중인 리그가 있으면 덮어쓰지 않고 409로 거절).
