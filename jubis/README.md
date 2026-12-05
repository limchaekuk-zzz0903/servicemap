# 쥬비스 (JUBIS) — 우리 가족 AI 비서

Google Nest Hub(1세대 포함) 화면에 사는 가족 AI 비서.
가족 일정, 날씨·미세먼지, 뉴스, 상식 질문, 퀴즈·끝말잇기·스무고개를 할 수 있다.

```
 가족 휴대폰 (/remote)          쥬비스 서버 (app.py)                Nest Hub (/hub)
 ┌──────────────┐  질문   ┌──────────────────────────┐  방송   ┌─────────────────┐
 │ 🎙️ 음성 인식  │ ──────▶ │ Claude + 도구             │ ──────▶ │ HUD 화면 + 목소리 │
 │ 누가 말했는지 │         │  날씨(Open-Meteo)         │  (WS)   │ 터치: 브리핑/퀴즈 │
 └──────────────┘         │  뉴스(Google 뉴스 RSS)    │ ◀────── │ 보기 터치로 답하기 │
                          │  일정·식단(오늘우리집)     │  터치   └─────────────────┘
                          │  음성 합성(edge-tts)      │
                          └──────────────────────────┘
```

## 왜 이런 구조인가

- 구글은 Nest에 직접 음성 앱을 올리는 기능(Conversational Actions)을 2023년에 종료했다.
  그래서 "OK Google, 쥬비스" 같은 호출은 만들 수 없다.
- 대신 **Cast**로 Nest Hub 화면에 웹페이지(`/hub`)를 띄운다. Hub는 이 화면을 터치로 조작하고, 소리도 낸다.
- Cast로 띄운 페이지는 Hub의 마이크를 쓸 수 없다. 그래서 **말은 휴대폰(`/remote`)으로 하고, 대답은 거실 Hub가 한다.**

## 할 수 있는 것

| 기능 | 예시 |
|---|---|
| 브리핑 | "아침 브리핑 해줘" → 날씨, 미세먼지, 오늘 일정, 뉴스를 차례로 |
| 날씨 | "내일 우산 필요해?", "이번 주 날씨" (화면에 5일 예보) |
| 뉴스 | "주요 뉴스", "야구 뉴스 알려줘" (아이도 알아듣게 요약) |
| 가족 일정 | "오늘 일정", "이번 주 일정" (오늘우리집 앱 일정과 연동) |
| 식단 | "오늘 저녁 뭐야?" (오늘우리집 연동 시) |
| 상식 | "공룡은 왜 멸종했어?" |
| 게임 | 상식 퀴즈(화면 보기 터치), 끝말잇기, 스무고개, 수수께끼 |

AI 키가 없으면 **기본 모드**로 동작한다: 날씨, 뉴스, 일정, 시간, 기본 상식 퀴즈 20문제.

## 현재 배포

- Railway `jarvis` 프로젝트의 `jubis` 서비스 (Root Directory `jubis`, 이 저장소의 브랜치에서 자동 배포)
- 주소: `https://jubis-production.up.railway.app` (`/hub`, `/remote`에 `?key=<JUBIS_ACCESS_TOKEN>` 필요)
- Claude 키는 같은 프로젝트 `api` 서비스의 `ANTHROPIC_API_KEY`·`ANTHROPIC_WORKSPACE_ID`를 참조 변수로 공유한다.

## 1. 실행하기 (내 PC에서 먼저 테스트)

```bash
cd jubis
python3 -m venv venv && source venv/bin/activate
pip install -r requirements.txt
cp .env.example .env          # 열어서 값 채우기 (아래 참고)
uvicorn app:app --host 0.0.0.0 --port 8000
```

- 브라우저에서 `http://localhost:8000/hub` → Hub 화면 미리보기 (창 크기 1024×600이 실제 Hub와 같다)
- 휴대폰에서 `http://<PC의 IP>:8000/remote` → 리모컨

### AI 두뇌 연결 (Claude)

`ant auth login`을 한 번 실행하면(브라우저 로그인, 키 복사 불필요) 바로 동작한다.
서버(Railway 등)에 올릴 때는 [Claude Console](https://platform.claude.com)에서 API 키를 만들어 `.env`의 `ANTHROPIC_API_KEY`에 넣는다.

- 기본 모델은 `claude-opus-5-5`, 응답 속도를 위해 `effort=low`로 설정했다.
- 더 빠르고 저렴하게 쓰려면 `.env`에 `JUBIS_MODEL=claude-haiku-5-5`.
- 거절(refusal)이 나면 서버 쪽 자동 대체 모델(fallback)로 다시 시도하도록 켜 두었다.

### 우리 집 위치

`.env`의 `JUBIS_LAT`, `JUBIS_LON`, `JUBIS_CITY`를 우리 동네로 바꾼다. (지도 앱에서 우리 집을 길게 누르면 좌표가 나온다)

## 2. 휴대폰 음성 인식은 https가 필요하다

휴대폰 브라우저는 **https 주소에서만** 마이크를 허용한다(`localhost` 제외).
그리고 Nest Hub의 DashCast도 https 페이지를 안정적으로 띄운다. 그래서 실사용은 아래 중 하나를 추천한다.

- **Railway에 배포** (오늘우리집 서버와 같은 방식): 이 폴더를 새 서비스로 올리면 `https://xxx.up.railway.app` 주소가 생긴다.
  환경변수에 `.env` 값들을 넣고, **`JUBIS_ACCESS_TOKEN`을 꼭 설정**해서 가족만 쓰게 한다. 접속은 `https://.../hub?key=값`.
- 또는 집 PC에서 실행하고 Cloudflare Tunnel이나 Tailscale Funnel로 https 주소를 붙인다.

## 3. Nest Hub에 화면 띄우기

집 와이파이에 연결된 PC(또는 라즈베리파이)에서:

```bash
pip install -r requirements-cast.txt
python cast_to_hub.py --scan                                   # Hub 이름 확인
python cast_to_hub.py "거실 디스플레이" "https://xxx.up.railway.app/hub?key=값" --keep
```

- `--keep`: Hub가 대기 화면으로 돌아가면 1분 안에 쥬비스를 다시 띄운다. 가족이 유튜브 같은 다른 걸 틀고 있을 때는 건드리지 않는다.
- 처음 한 번은 Hub 화면을 터치해야 소리가 날 수 있다. ("화면을 한 번 터치하면…" 안내가 뜬다)
- DashCast는 구글 공식 앱이 아니라서 펌웨어 업데이트로 동작이 바뀔 수 있다. 그때는 Google Cast 개발자 등록(1회 5달러) 후 전용 수신 앱으로 바꾸면 된다.

## 4. 가족 일정 연결 (오늘우리집)

1. 오늘우리집 앱에서 가족 초대 코드(숫자 6자리)를 만든다.
2. 리모컨 오른쪽 위 **설정**(또는 `/setup?key=...`)에서 코드를 입력한다.
3. 쥬비스가 자기 전용 계정을 만들고 **"거실 쥬비스"**라는 이름으로 가족에 합류한다.
   가족 구성원의 비밀번호나 기기 정보는 쓰지 않고, 승인된 일정·식단을 읽기만 한다.

- 연결 정보는 `JUBIS_DATA_DIR`(Railway에서는 볼륨 `/data`)의 `toh.json`에 저장돼서, 다시 배포해도 유지된다.
- 연결을 끊으려면 앱의 가족 구성원에서 "거실 쥬비스"를 내보낸다.
- 환경변수 `TOH_DEVICE_ID`/`TOH_DEVICE_SECRET`을 직접 넣어도 된다(파일보다 우선).
- 연결 전에는 `family_events.json`(없으면 예시 일정)을 보여준다. 날짜 대신 `"day_offset": 0`, `"time": "16:00"`처럼 쓸 수 있다.

## 파일

| 파일 | 역할 |
|---|---|
| `app.py` | FastAPI 서버: 페이지, `/api/ask`, `/api/tts`, `/api/dashboard`, WebSocket 방송 |
| `assistant.py` | 쥬비스 두뇌: Claude 도구 호출 루프, 성격(시스템 프롬프트), 기본 모드 |
| `services.py` | 날씨·미세먼지, 뉴스, 가족 일정·식단 |
| `quiz_bank.py` | AI 없이도 되는 상식 퀴즈 20문제 |
| `static/hub.html` | Nest Hub 화면 (1024×600 HUD, 터치 조작) |
| `static/remote.html` | 휴대폰 리모컨 (음성 인식, 누가 말했는지, 대화 기록) |
| `static/setup.html` | 오늘우리집 초대 코드로 가족 합류 |
| `cast_to_hub.py` | Nest Hub에 화면 띄우기 (집 안에서 실행) |

## 다음에 해볼 것

- 오늘우리집 알림 연동: 집안일 완료, 포인트 지급, 일정 30분 전에 Hub가 먼저 말하기
- 아침 7시 자동 브리핑 (Hub가 켜져 있으면 스스로 말하기)
- Home Assistant의 "Hey Jarvis" 호출어 + 마이크를 붙여서 휴대폰 없이 말로 부르기
