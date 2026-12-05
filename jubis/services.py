"""쥬비스가 쓰는 외부 정보: 날씨, 뉴스, 가족 일정, 식단.

모두 API 키 없이 동작한다.
- 날씨/미세먼지: Open-Meteo (무료, 키 불필요)
- 뉴스: Google 뉴스 RSS (한국어)
- 가족 일정/식단: 오늘우리집 서버(설정 시) 또는 로컬 family_events.json
"""
from __future__ import annotations

import json
import os
import time
import xml.etree.ElementTree as ET
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any, Optional
from urllib.parse import quote
from zoneinfo import ZoneInfo

import httpx

BASE_DIR = Path(__file__).parent
HTTP_TIMEOUT = 8.0

# 위치 기본값: 서울시청. .env 에서 바꾼다.
LAT = float(os.getenv("JUBIS_LAT", "37.5665"))
LON = float(os.getenv("JUBIS_LON", "126.9780"))
CITY = os.getenv("JUBIS_CITY", "서울")

# 오늘우리집 서버 연동
# 기기 정보는 환경변수(TOH_DEVICE_ID/SECRET)나, /setup 페이지에서 초대 코드로 합류하면
# 데이터 폴더의 toh.json 에 저장된다. 둘 다 없으면 로컬/예시 일정을 쓴다.
TOH_BASE_URL = os.getenv("TOH_BASE_URL", "").rstrip("/")
DATA_DIR = Path(os.getenv("JUBIS_DATA_DIR", BASE_DIR / "data"))
TOH_CRED_FILE = DATA_DIR / "toh.json"
LOCAL_EVENTS_FILE = Path(os.getenv("JUBIS_EVENTS_FILE", BASE_DIR / "family_events.json"))
SAMPLE_EVENTS_FILE = BASE_DIR / "family_events.sample.json"  # 실제 파일이 없을 때 보여줄 예시

KST = ZoneInfo("Asia/Seoul")


def today_kst() -> date:
    """서버(Railway 등)가 UTC로 돌아도 '오늘'은 한국 날짜 기준."""
    return datetime.now(KST).date()


# ── 간단한 메모리 캐시 ──────────────────────────────────────────────────────────
_cache: dict[str, tuple[float, Any]] = {}


async def _cached(key: str, ttl: float, fn):
    hit = _cache.get(key)
    if hit and time.time() - hit[0] < ttl:
        return hit[1]
    value = await fn()
    _cache[key] = (time.time(), value)
    return value


# ── 날씨 ──────────────────────────────────────────────────────────────────────
WMO_KO = {
    0: "맑음", 1: "대체로 맑음", 2: "구름 조금", 3: "흐림",
    45: "안개", 48: "짙은 안개",
    51: "약한 이슬비", 53: "이슬비", 55: "강한 이슬비",
    61: "약한 비", 63: "비", 65: "강한 비",
    66: "어는 비", 67: "강한 어는 비",
    71: "약한 눈", 73: "눈", 75: "강한 눈", 77: "싸락눈",
    80: "소나기", 81: "강한 소나기", 82: "매우 강한 소나기",
    85: "눈 소나기", 86: "강한 눈 소나기",
    95: "뇌우", 96: "우박 동반 뇌우", 99: "강한 우박 동반 뇌우",
}
WMO_ICON = {
    0: "☀️", 1: "🌤️", 2: "⛅", 3: "☁️", 45: "🌫️", 48: "🌫️",
    51: "🌦️", 53: "🌦️", 55: "🌧️", 61: "🌧️", 63: "🌧️", 65: "🌧️",
    66: "🌧️", 67: "🌧️", 71: "🌨️", 73: "🌨️", 75: "❄️", 77: "🌨️",
    80: "🌦️", 81: "🌧️", 82: "⛈️", 85: "🌨️", 86: "❄️", 95: "⛈️", 96: "⛈️", 99: "⛈️",
}


def _pm_grade(pm10: Optional[float], pm25: Optional[float]) -> str:
    """환경부 기준 미세먼지 등급(둘 중 나쁜 쪽)."""
    def g10(v):
        return 0 if v <= 30 else 1 if v <= 80 else 2 if v <= 150 else 3

    def g25(v):
        return 0 if v <= 15 else 1 if v <= 35 else 2 if v <= 75 else 3

    grades = []
    if pm10 is not None:
        grades.append(g10(pm10))
    if pm25 is not None:
        grades.append(g25(pm25))
    if not grades:
        return "정보 없음"
    return ["좋음", "보통", "나쁨", "매우 나쁨"][max(grades)]


async def get_weather(days: int = 1) -> dict:
    """현재 날씨 + 오늘(또는 며칠) 예보 + 미세먼지."""
    days = max(1, min(int(days or 1), 7))

    async def fetch():
        async with httpx.AsyncClient(timeout=HTTP_TIMEOUT) as c:
            w = await c.get(
                "https://api.open-meteo.com/v1/forecast",
                params={
                    "latitude": LAT, "longitude": LON, "timezone": "Asia/Seoul",
                    "current": "temperature_2m,apparent_temperature,relative_humidity_2m,weather_code,wind_speed_10m",
                    "daily": "weather_code,temperature_2m_max,temperature_2m_min,precipitation_probability_max",
                    "forecast_days": 7,
                },
            )
            w.raise_for_status()
            wj = w.json()
            air = {}
            try:
                a = await c.get(
                    "https://air-quality-api.open-meteo.com/v1/air-quality",
                    params={"latitude": LAT, "longitude": LON, "timezone": "Asia/Seoul",
                            "current": "pm10,pm2_5"},
                )
                a.raise_for_status()
                air = a.json().get("current", {})
            except Exception:
                pass
        return wj, air

    wj, air = await _cached("weather", 600, fetch)
    cur = wj["current"]
    daily = wj["daily"]
    forecast = []
    for i in range(days):
        code = daily["weather_code"][i]
        forecast.append({
            "date": daily["time"][i],
            "summary": WMO_KO.get(code, "알 수 없음"),
            "icon": WMO_ICON.get(code, "🌡️"),
            "max": round(daily["temperature_2m_max"][i]),
            "min": round(daily["temperature_2m_min"][i]),
            "rain_chance": daily["precipitation_probability_max"][i],
        })
    pm10, pm25 = air.get("pm10"), air.get("pm2_5")
    return {
        "city": CITY,
        "now": {
            "temp": round(cur["temperature_2m"]),
            "feels_like": round(cur["apparent_temperature"]),
            "humidity": cur["relative_humidity_2m"],
            "wind": cur["wind_speed_10m"],
            "summary": WMO_KO.get(cur["weather_code"], "알 수 없음"),
            "icon": WMO_ICON.get(cur["weather_code"], "🌡️"),
        },
        "air": {
            "pm10": pm10, "pm25": pm25, "grade": _pm_grade(pm10, pm25),
        },
        "forecast": forecast,
    }


# ── 뉴스 ──────────────────────────────────────────────────────────────────────
async def get_news(topic: str = "", count: int = 5) -> dict:
    """Google 뉴스 RSS 헤드라인. topic 이 있으면 검색."""
    count = max(1, min(int(count or 5), 10))
    topic = (topic or "").strip()
    if topic:
        url = f"https://news.google.com/rss/search?q={quote(topic)}&hl=ko&gl=KR&ceid=KR:ko"
    else:
        url = "https://news.google.com/rss?hl=ko&gl=KR&ceid=KR:ko"

    async def fetch():
        async with httpx.AsyncClient(timeout=HTTP_TIMEOUT, follow_redirects=True) as c:
            r = await c.get(url)
            r.raise_for_status()
            return r.text

    xml_text = await _cached(f"news:{topic}", 900, fetch)
    root = ET.fromstring(xml_text)
    items = []
    for item in root.iter("item"):
        title = (item.findtext("title") or "").strip()
        source = (item.findtext("source") or "").strip()
        # 제목 끝의 " - 언론사" 를 떼어낸다
        if source and title.endswith(f" - {source}"):
            title = title[: -len(source) - 3]
        items.append({"title": title, "source": source, "published": item.findtext("pubDate") or ""})
        if len(items) >= count:
            break
    return {"topic": topic or "주요 뉴스", "headlines": items}


# ── 가족 일정 ─────────────────────────────────────────────────────────────────
CATEGORY_KO = {0: "일반", 1: "학교", 2: "학원", 3: "병원", 4: "가족행사", 5: "기념일"}


def toh_creds() -> dict:
    """{device_id, device_secret, family_name?} — 환경변수가 우선, 없으면 저장된 파일."""
    if os.getenv("TOH_DEVICE_ID") and os.getenv("TOH_DEVICE_SECRET"):
        return {"device_id": os.environ["TOH_DEVICE_ID"], "device_secret": os.environ["TOH_DEVICE_SECRET"], "source": "env"}
    if TOH_CRED_FILE.exists():
        try:
            data = json.loads(TOH_CRED_FILE.read_text(encoding="utf-8"))
            if data.get("device_id") and data.get("device_secret"):
                return {**data, "source": "file"}
        except (OSError, ValueError):
            pass
    return {}


def _toh_enabled() -> bool:
    return bool(TOH_BASE_URL and toh_creds())


def _toh_device_id() -> str:
    return toh_creds().get("device_id", "")


def _toh_headers() -> dict:
    c = toh_creds()
    return {"X-Device-ID": c.get("device_id", ""), "X-Device-Secret": c.get("device_secret", "")}


def clear_cache() -> None:
    _cache.clear()


async def toh_join_family(invite_code: str, display_name: str = "거실 쥬비스") -> dict:
    """오늘우리집에 쥬비스 전용 계정·기기를 만들고 초대 코드로 가족에 합류한 뒤 저장한다.

    가족 구성원의 비밀번호나 기기 정보는 쓰지 않는다. 쥬비스만의 계정(무작위 이메일·비밀번호)을 만든다.
    """
    import secrets
    import uuid

    if not TOH_BASE_URL:
        raise RuntimeError("TOH_BASE_URL 이 설정되지 않았어요")
    code = "".join(ch for ch in invite_code if ch.isdigit())
    if len(code) != 6:
        raise ValueError("초대 코드는 숫자 6자리예요")

    existing = toh_creds()
    async with httpx.AsyncClient(timeout=HTTP_TIMEOUT) as c:
        if existing:
            device_id, secret = existing["device_id"], existing["device_secret"]
        else:
            device_id = f"jubis-{uuid.uuid4()}"
            r = await c.post(f"{TOH_BASE_URL}/api/auth/email/register", json={
                "email": f"{device_id}@jubis.home",
                "password": secrets.token_urlsafe(24),
                "name": display_name,
                "device_id": device_id,
            })
            r.raise_for_status()
            secret = r.json()["token"]
            # 합류 전에 먼저 저장: 합류가 실패해도 다음 시도에서 같은 계정을 다시 쓴다
            DATA_DIR.mkdir(parents=True, exist_ok=True)
            TOH_CRED_FILE.write_text(json.dumps({"device_id": device_id, "device_secret": secret}), encoding="utf-8")

        r = await c.post(f"{TOH_BASE_URL}/api/family/join",
                         json={"code": code, "device_id": device_id, "device_name": display_name},
                         headers={"X-Device-ID": device_id, "X-Device-Secret": secret})
        if r.status_code >= 400:
            try:
                detail = str(r.json().get("detail", r.text))
            except ValueError:
                detail = r.text
            if "이미 이 가족" not in detail:
                raise ValueError(detail[:200])
            joined = {"family_name": existing.get("family_name"), "family_id": existing.get("family_id")}
        else:
            joined = r.json()

    if existing.get("source") != "env":
        DATA_DIR.mkdir(parents=True, exist_ok=True)
        TOH_CRED_FILE.write_text(json.dumps({
            "device_id": device_id, "device_secret": secret,
            "family_id": joined.get("family_id"), "family_name": joined.get("family_name"),
        }), encoding="utf-8")
    clear_cache()
    return {"family_name": joined.get("family_name"), "device_id": device_id}


def toh_status() -> dict:
    c = toh_creds()
    return {
        "server": bool(TOH_BASE_URL),
        "linked": bool(TOH_BASE_URL and c),
        "family_name": c.get("family_name"),
        "source": c.get("source"),
        "storage_persistent": DATA_DIR.is_dir() and os.path.ismount(str(DATA_DIR)),
    }


def _parse_dt(s: str) -> Optional[datetime]:
    if not s:
        return None
    try:
        dt = datetime.fromisoformat(s.replace("Z", "+00:00"))
        if dt.tzinfo is not None:
            # 서버 값이 UTC면 한국 시간으로 바꾼 뒤 tz 정보를 뗀다
            dt = dt.astimezone(KST).replace(tzinfo=None)
        return dt
    except ValueError:
        try:
            return datetime.combine(date.fromisoformat(s[:10]), datetime.min.time())
        except ValueError:
            return None


def _expand_relative(e: dict) -> dict:
    """로컬 파일에서는 날짜 대신 day_offset(오늘=0)과 time("16:00")으로도 쓸 수 있다."""
    if e.get("start_time") or "day_offset" not in e:
        return e
    d = today_kst() + timedelta(days=int(e["day_offset"]))
    hh, mm = (str(e.get("time") or "00:00").split(":") + ["0"])[:2]
    return {**e, "start_time": datetime.combine(d, datetime.min.time()).replace(hour=int(hh), minute=int(mm)).isoformat()}


async def _load_raw_events() -> tuple[list[dict], str]:
    if _toh_enabled():
        async def fetch():
            async with httpx.AsyncClient(timeout=HTTP_TIMEOUT) as c:
                r = await c.get(f"{TOH_BASE_URL}/api/family/events",
                                params={"device_id": _toh_device_id()}, headers=_toh_headers())
                r.raise_for_status()
                events = r.json().get("events", [])
                # 담당자(assignee_user_id)를 가족 이름으로 바꿔 "누구 일정"인지 보여준다
                names = {}
                try:
                    m = await c.get(f"{TOH_BASE_URL}/api/family/members",
                                    params={"device_id": _toh_device_id()}, headers=_toh_headers())
                    m.raise_for_status()
                    names = {x.get("user_id"): x.get("user_name") for x in m.json().get("members", []) if x.get("user_id")}
                except Exception:  # noqa: BLE001 — 이름이 없어도 일정은 보여준다
                    pass
                for e in events:
                    if e.get("assignee_user_id") in names:
                        e["assignee_name"] = names[e["assignee_user_id"]]
                return events
        return await _cached("toh_events", 60, fetch), "오늘우리집"
    for path, label in ((LOCAL_EVENTS_FILE, "로컬 파일"), (SAMPLE_EVENTS_FILE, "예시 일정")):
        if path.exists():
            data = json.loads(path.read_text(encoding="utf-8"))
            events = data if isinstance(data, list) else data.get("events", [])
            return [_expand_relative(e) for e in events], label
    return [], "없음"


async def get_family_events(start: str = "", days: int = 1) -> dict:
    """start(YYYY-MM-DD, 기본 오늘)부터 days 일 동안의 가족 일정."""
    days = max(1, min(int(days or 1), 31))
    start_d = date.fromisoformat(start) if start else today_kst()
    end_d = start_d + timedelta(days=days)
    raw, source = await _load_raw_events()
    events = []
    for e in raw:
        if str(e.get("status") or "approved") == "pending":
            continue
        st = _parse_dt(str(e.get("start_time", "")))
        if not st or not (start_d <= st.date() < end_d):
            continue
        events.append({
            "title": e.get("title", ""),
            "date": st.date().isoformat(),
            "time": st.strftime("%H:%M") if (st.hour or st.minute) else "종일",
            "location": e.get("location") or "",
            "who": e.get("assignee_name") or e.get("who") or "",
            "category": CATEGORY_KO.get(e.get("category", 0), "일반"),
            "done": bool(e.get("is_completed")),
        })
    events.sort(key=lambda x: (x["date"], x["time"]))
    return {"source": source, "from": start_d.isoformat(), "days": days, "events": events}


async def get_meals(day: str = "") -> dict:
    """식단(오늘우리집 연동 시에만)."""
    d = day or today_kst().isoformat()
    if not _toh_enabled():
        return {"date": d, "meals": [], "note": "식단은 오늘우리집 서버 연동 시 제공돼요."}

    async def fetch():
        async with httpx.AsyncClient(timeout=HTTP_TIMEOUT) as c:
            r = await c.get(f"{TOH_BASE_URL}/api/family/meals",
                            params={"device_id": _toh_device_id(), "start": d, "end": d},
                            headers=_toh_headers())
            r.raise_for_status()
            return r.json().get("meals", [])

    meals = await _cached(f"meals:{d}", 120, fetch)
    return {"date": d, "meals": meals}


async def safe(fn, *args, **kwargs) -> dict:
    """외부 호출 실패가 비서 전체를 멈추지 않도록 감싼다."""
    try:
        return await fn(*args, **kwargs)
    except Exception as e:  # noqa: BLE001 — 사용자에게 보여줄 오류 메시지로 바꾼다
        return {"error": f"{type(e).__name__}: {e}"[:300]}
