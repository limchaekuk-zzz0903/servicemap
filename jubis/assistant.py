"""쥬비스의 두뇌: Claude API + 도구(날씨·뉴스·가족 일정·식단·퀴즈).

ANTHROPIC_API_KEY(또는 `ant auth login`)가 없으면 키워드 기반의 간단한 응답으로 동작한다.
"""
from __future__ import annotations

import asyncio
import json
import logging
import os
import re
import time
from datetime import datetime
from typing import Any, Optional
from zoneinfo import ZoneInfo

import anthropic

import services
from quiz_bank import random_quiz

log = logging.getLogger("jubis")

MODEL = os.getenv("JUBIS_MODEL", "claude-opus-5-5")
EFFORT = os.getenv("JUBIS_EFFORT", "low")  # 음성 비서는 빠른 응답이 중요해서 low
KST = ZoneInfo("Asia/Seoul")
IDLE_RESET_SEC = 10 * 60  # 10분 동안 말이 없으면 새 대화
MAX_HISTORY_MESSAGES = 60  # 대화가 너무 길어지면 새 대화
MAX_TOOL_ROUNDS = 6
WEEKDAY_KO = "월화수목금토일"

SYSTEM_PROMPT = f"""너는 '쥬비스'야. 한 가족의 거실 Nest Hub 화면에 사는 AI 집사로, 영화 속 AI 비서처럼 침착하고 재치 있게 말해.

말투와 형식
- 네 대답은 스피커로 읽힌다. 마크다운, 이모지, 목록 기호, 표를 쓰지 말고 말하듯 자연스러운 한국어 문장으로 답해.
- 보통은 1~3문장으로 짧게 답해. 브리핑이나 이야기를 요청받았을 때만 길게 말해.
- 가족을 존중하는 존댓말을 쓰고, 어른에게는 이름이나 호칭(예: 아빠, 엄마)으로 부르고, 아이에게는 다정하게 말해.
- 메시지 앞의 [지금: ... | 말한 사람: ...] 은 시스템이 붙인 정보야. 그대로 읽지 말고 참고만 해.

할 수 있는 일
- 날씨, 미세먼지: get_weather 도구로 확인한 값만 말해. 추측하지 마.
- 뉴스: get_news 로 헤드라인을 가져와서 아이도 이해할 수 있게 쉽게 요약해. 무섭거나 자극적인 내용은 부드럽게 다뤄.
- 가족 일정, 식단: get_family_events, get_meals 로 확인해. 일정이 없으면 없다고 말해.
- 상식 질문: 아는 범위에서 정확하게 답하고, 확실하지 않으면 그렇다고 말해.
- 게임: 상식 퀴즈, 끝말잇기, 스무고개, 수수께끼, 넌센스 퀴즈 등을 진행해.
  - 객관식 퀴즈를 낼 때는 show_quiz 도구로 화면에 문제를 띄우고, 말로는 문제만 짧게 읽어줘. 정답은 말하지 마.
  - 사용자가 "2번"처럼 답하면 맞았는지 알려주고 짧은 재미있는 사실을 덧붙인 뒤 다음 문제를 낼지 물어봐.
  - 끝말잇기는 두음법칙을 허용하고, 아이가 지면 기분 좋게 다시 하자고 해줘.
- 아침 브리핑을 요청받으면 날씨와 미세먼지, 오늘 가족 일정, 주요 뉴스 두세 개를 차례로 묶어서 알려줘.

안전
- 아이가 듣는다고 생각하고 답해. 폭력적이거나 부적절한 내용은 정중하게 거절해.
- 집 주소, 비밀번호, 결제 정보 같은 개인정보는 묻지도 말하지도 마.
- 위급 상황(불, 다침, 응급)이 언급되면 바로 119에 전화하거나 어른에게 알리라고 안내해.
"""

TOOLS: list[dict[str, Any]] = [
    {
        "name": "get_weather",
        "description": "가족이 사는 지역의 현재 날씨, 체감온도, 미세먼지 등급과 며칠간의 예보를 가져온다. 날씨, 우산, 옷차림, 미세먼지 질문에 사용.",
        "input_schema": {
            "type": "object",
            "properties": {"days": {"type": "integer", "description": "예보 일수(1~7). 오늘만 필요하면 1.", "minimum": 1, "maximum": 7}},
            "required": [],
        },
    },
    {
        "name": "get_news",
        "description": "한국어 뉴스 헤드라인을 가져온다. topic 을 비우면 주요 뉴스, 주면 그 주제로 검색.",
        "input_schema": {
            "type": "object",
            "properties": {
                "topic": {"type": "string", "description": "검색할 주제(예: 야구, 경제, 과학). 주요 뉴스면 빈 문자열."},
                "count": {"type": "integer", "description": "헤드라인 개수(1~10)", "minimum": 1, "maximum": 10},
            },
            "required": [],
        },
    },
    {
        "name": "get_family_events",
        "description": "가족 공유 캘린더의 일정을 가져온다. 오늘/내일/이번 주 일정 질문에 사용.",
        "input_schema": {
            "type": "object",
            "properties": {
                "start": {"type": "string", "description": "시작 날짜 YYYY-MM-DD. 오늘이면 빈 문자열."},
                "days": {"type": "integer", "description": "며칠 동안의 일정인지(1~31). 오늘만이면 1, 이번 주면 7.", "minimum": 1, "maximum": 31},
            },
            "required": [],
        },
    },
    {
        "name": "get_meals",
        "description": "가족 식단표에서 특정 날짜의 식단을 가져온다. '오늘 저녁 뭐야' 같은 질문에 사용.",
        "input_schema": {
            "type": "object",
            "properties": {"day": {"type": "string", "description": "날짜 YYYY-MM-DD. 오늘이면 빈 문자열."}},
            "required": [],
        },
    },
    {
        "name": "show_quiz",
        "description": "Nest Hub 화면에 객관식 퀴즈 카드를 띄운다. 가족이 화면의 보기를 터치하면 '2번'처럼 답이 들어온다.",
        "input_schema": {
            "type": "object",
            "properties": {
                "question": {"type": "string", "description": "문제"},
                "choices": {"type": "array", "items": {"type": "string"}, "minItems": 2, "maxItems": 4, "description": "보기 2~4개"},
                "answer_index": {"type": "integer", "description": "정답 보기의 번호(0부터 시작). 화면에는 보이지 않는다."},
                "category": {"type": "string", "description": "분야(예: 과학, 역사, 동물)"},
            },
            "required": ["question", "choices", "answer_index"],
        },
    },
]


def _now_kst() -> datetime:
    return datetime.now(KST)


def _context_prefix(speaker: str) -> str:
    n = _now_kst()
    who = speaker.strip() or "가족"
    return f"[지금: {n:%Y-%m-%d}({WEEKDAY_KO[n.weekday()]}) {n:%H:%M} | 말한 사람: {who}]"


class Jubis:
    """가족 전체가 함께 쓰는 하나의 대화(거실 화면 + 각자의 휴대폰)."""

    def __init__(self) -> None:
        self.client: Optional[anthropic.AsyncAnthropic] = None
        try:
            # 신원 연결형(identity-linked) 키는 워크스페이스 지정이 필요하다 (없으면 400)
            ws = os.getenv("ANTHROPIC_WORKSPACE_ID")
            headers = {"anthropic-workspace-id": ws} if ws else None
            self.client = anthropic.AsyncAnthropic(default_headers=headers)
            if not (os.getenv("ANTHROPIC_API_KEY") or os.getenv("ANTHROPIC_AUTH_TOKEN")):
                # `ant auth login` 프로필이 있으면 그걸로 동작한다. 없으면 첫 호출 때 오프라인 모드로 떨어진다.
                log.info("ANTHROPIC_API_KEY 없음: ant 로그인 프로필을 시도합니다")
        except Exception as e:  # noqa: BLE001
            log.warning("Claude 클라이언트 생성 실패, 오프라인 모드: %s", e)
            self.client = None
        self.messages: list[Any] = []
        self.last_turn = 0.0
        self.lock = asyncio.Lock()
        self.offline_quiz: Optional[dict] = None
        self.asked_quiz_ids: set[int] = set()
        self.offer_more_quiz = False

    @property
    def ai_enabled(self) -> bool:
        return self.client is not None

    def reset(self) -> None:
        self.messages = []
        self.offline_quiz = None
        self.offer_more_quiz = False

    # ── 도구 실행 ─────────────────────────────────────────────────────────────
    async def _run_tool(self, name: str, args: dict, cards: list[dict]) -> str:
        args = args if isinstance(args, dict) else {}
        if name == "get_weather":
            data = await services.safe(services.get_weather, args.get("days", 1))
            if "error" not in data:
                cards.append({"type": "weather", "data": data})
        elif name == "get_news":
            data = await services.safe(services.get_news, str(args.get("topic", "")), args.get("count", 5))
            if "error" not in data:
                cards.append({"type": "news", "data": data})
        elif name == "get_family_events":
            data = await services.safe(services.get_family_events, str(args.get("start", "")), args.get("days", 1))
            if "error" not in data:
                cards.append({"type": "events", "data": data})
        elif name == "get_meals":
            data = await services.safe(services.get_meals, str(args.get("day", "")))
        elif name == "show_quiz":
            choices = [str(c) for c in (args.get("choices") or [])][:4]
            if len(choices) < 2 or not args.get("question"):
                return json.dumps({"error": "question 과 2~4개의 choices 가 필요해요"}, ensure_ascii=False)
            cards.append({"type": "quiz", "data": {
                "question": str(args["question"]), "choices": choices,
                "category": str(args.get("category", "")),
            }})
            data = {"ok": True, "shown": "퀴즈 카드를 화면에 띄웠어요. 정답은 말하지 마세요."}
        else:
            data = {"error": f"알 수 없는 도구: {name}"}
        return json.dumps(data, ensure_ascii=False)

    # ── 대화 한 턴 ────────────────────────────────────────────────────────────
    async def ask(self, text: str, speaker: str = "") -> dict:
        text = (text or "").strip()
        if not text:
            return {"reply": "네, 말씀하세요.", "cards": []}
        async with self.lock:
            if time.time() - self.last_turn > IDLE_RESET_SEC or len(self.messages) > MAX_HISTORY_MESSAGES:
                self.reset()
            self.last_turn = time.time()
            if self.client is not None:
                try:
                    return await self._ask_claude(text, speaker)
                except anthropic.AuthenticationError:
                    log.warning("Claude 인증 실패: 오프라인 모드로 전환")
                    self.client = None
                except anthropic.APIConnectionError as e:
                    log.warning("Claude 연결 실패: %s", e)
                except anthropic.RateLimitError:
                    return {"reply": "지금 질문이 많이 몰려서 잠시 쉬어야 해요. 조금 뒤에 다시 물어봐 주세요.", "cards": []}
                except anthropic.APIStatusError as e:
                    log.warning("Claude API 오류 %s: %s", e.status_code, e.message)
                except TypeError as e:
                    if "authentication" in str(e).lower():
                        # API 키도 ant 로그인도 없음 → 이후로는 기본 모드
                        log.warning("Claude 인증 정보가 없어 기본 모드로 동작합니다")
                        self.client = None
                    else:
                        log.exception("Claude 처리 중 예외: %s", e)
                except Exception as e:  # noqa: BLE001 — 거실 기기는 멈추면 안 된다
                    log.exception("Claude 처리 중 예외: %s", e)
                # 실패한 턴이 대화 기록을 망가뜨리지 않도록 새로 시작
                self.reset()
            return await self._ask_offline(text)

    async def _ask_claude(self, text: str, speaker: str) -> dict:
        assert self.client is not None
        history = list(self.messages)
        history.append({"role": "user", "content": f"{_context_prefix(speaker)}\n{text}"})
        cards: list[dict] = []

        for _ in range(MAX_TOOL_ROUNDS):
            response = await self.client.beta.messages.create(
                model=MODEL,
                max_tokens=4000,
                system=[{"type": "text", "text": SYSTEM_PROMPT, "cache_control": {"type": "ephemeral"}}],
                tools=TOOLS,
                messages=history,
                output_config={"effort": EFFORT},
                betas=["server-side-fallback-2026-07-01"],
                fallbacks="default",
            )
            if response.stop_reason == "refusal":
                # 거절된 턴은 기록에 남기지 않는다
                return {"reply": "그 이야기는 제가 도와드리기 어려워요. 다른 걸 물어봐 주시겠어요?", "cards": cards}

            history.append({"role": "assistant", "content": response.content})
            if response.stop_reason != "tool_use":
                reply = " ".join(b.text for b in response.content if b.type == "text").strip()
                self.messages = history
                return {"reply": reply or "네.", "cards": cards}

            tool_results = []
            for block in response.content:
                if block.type == "tool_use":
                    result = await self._run_tool(block.name, block.input, cards)
                    tool_results.append({"type": "tool_result", "tool_use_id": block.id, "content": result})
            history.append({"role": "user", "content": tool_results})

        # 도구를 너무 많이 부르면 여기서 끊는다(기록은 버린다)
        return {"reply": "생각이 너무 길어졌어요. 조금 더 간단하게 다시 물어봐 주세요.", "cards": cards}

    # ── AI 없이 동작하는 간단한 모드 ─────────────────────────────────────────
    async def _ask_offline(self, text: str) -> dict:
        t = text.replace(" ", "")
        cards: list[dict] = []
        offered_more = self.offer_more_quiz
        self.offer_more_quiz = False

        if self.offline_quiz:
            m = re.search(r"([1-4])번?", t)
            if m:
                q = self.offline_quiz
                picked = int(m.group(1)) - 1
                self.offline_quiz = None
                self.offer_more_quiz = True
                if picked == q["answer"]:
                    reply = f"정답입니다! {q['fact']} 한 문제 더 할까요?"
                else:
                    reply = f"아쉬워요. 정답은 {q['answer'] + 1}번, {q['choices'][q['answer']]}이에요. {q['fact']} 한 문제 더 할까요?"
                return {"reply": reply, "cards": []}

        wants_more = offered_more and any(k in t for k in ("응", "좋아", "네", "더", "또"))
        if "퀴즈" in t or "문제" in t or wants_more:
            q = random_quiz(self.asked_quiz_ids)
            self.asked_quiz_ids.add(q["id"])
            self.offline_quiz = q
            cards.append({"type": "quiz", "data": {"question": q["q"], "choices": q["choices"], "category": "상식"}})
            return {"reply": f"문제 나갑니다. {q['q']}", "cards": cards}

        if any(k in t for k in ("날씨", "우산", "미세먼지", "추워", "더워")):
            w = await services.safe(services.get_weather, 1)
            if "error" in w:
                return {"reply": "지금은 날씨 정보를 가져오지 못했어요.", "cards": []}
            cards.append({"type": "weather", "data": w})
            f = w["forecast"][0]
            reply = (f"{w['city']} 날씨는 지금 {w['now']['summary']}, {w['now']['temp']}도예요. "
                     f"오늘 최고 {f['max']}도, 최저 {f['min']}도이고 비 올 확률은 {f['rain_chance']}퍼센트예요. "
                     f"미세먼지는 {w['air']['grade']}이에요.")
            return {"reply": reply, "cards": cards}

        if "뉴스" in t:
            n = await services.safe(services.get_news, "", 3)
            if "error" in n or not n["headlines"]:
                return {"reply": "지금은 뉴스를 가져오지 못했어요.", "cards": []}
            cards.append({"type": "news", "data": n})
            titles = " / ".join(h["title"] for h in n["headlines"])
            return {"reply": f"오늘의 주요 뉴스입니다. {titles}", "cards": cards}

        if any(k in t for k in ("일정", "스케줄", "약속", "뭐있어")):
            days = 7 if ("이번주" in t or "일주일" in t) else 1
            e = await services.safe(services.get_family_events, "", days)
            if "error" in e:
                return {"reply": "일정을 불러오지 못했어요.", "cards": []}
            cards.append({"type": "events", "data": e})
            if not e["events"]:
                return {"reply": "등록된 가족 일정이 없어요.", "cards": cards}
            def when(ev):
                d = datetime.fromisoformat(ev["date"])
                day = f"{d.month}월 {d.day}일 " if days > 1 else ""
                return f"{day}{ev['time'] if ev['time'] != '종일' else ''}".strip()
            parts = [f"{when(ev)} {ev['title']}".strip() for ev in e["events"][:5]]
            return {"reply": "가족 일정입니다. " + ", ".join(parts) + ".", "cards": cards}

        if any(k in t for k in ("몇시", "시간", "날짜", "며칠", "무슨요일")):
            n = _now_kst()
            return {"reply": f"지금은 {n.month}월 {n.day}일 {WEEKDAY_KO[n.weekday()]}요일, {n.hour}시 {n.minute}분이에요.", "cards": []}

        if "안녕" in t or "쥬비스" in t:
            return {"reply": "안녕하세요, 쥬비스입니다. 날씨, 뉴스, 가족 일정, 상식 퀴즈를 말씀해 보세요.", "cards": []}

        return {"reply": "지금은 AI 두뇌가 연결되지 않아서 날씨, 뉴스, 일정, 퀴즈, 시간만 도와드릴 수 있어요.", "cards": []}
