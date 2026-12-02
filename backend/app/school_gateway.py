import io
import logging
import re
from contextlib import redirect_stdout
from datetime import date, datetime, timedelta
from typing import Callable
from zoneinfo import ZoneInfo

import requests

from .models import CalendarEntry, FetchedSchedule
from .security import redact

TZ = ZoneInfo("Asia/Shanghai")
CALENDAR_TIMEOUT_SECONDS = 10
SCHOOL_REQUEST_TIMEOUT_SECONDS = 25
COURSE_APP_PATHS = (
    "/jwapp/sys/wdkbby/*default/index.do",
    "/jwapp/sys/funauthapp/api/getAppConfig/wdkbby-5959167891382285.do",
    "/jwapp/i18n.do?appName=wdkbby&EMAP_LANG=zh",
)
logger = logging.getLogger("next_class.school")


class TimeoutSession(requests.Session):
    def __init__(self, timeout: float = SCHOOL_REQUEST_TIMEOUT_SECONDS):
        super().__init__()
        self.default_timeout = timeout

    def request(self, method, url, **kwargs):
        kwargs.setdefault("timeout", self.default_timeout)
        return super().request(method, url, **kwargs)


class SchoolError(Exception):
    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code
        self.user_message = message


def _login_error_message(exc: Exception) -> str:
    text = str(exc).casefold()
    if "短信" in text or "sms" in text:
        return (
            "统一身份认证要求短信验证码，当前版本不支持交互式验证。"
            "请先在浏览器完成一次信任设备登录，或连接校园网后重试"
        )
    if "验证码" in text or "captcha" in text:
        return "统一身份认证要求验证码，当前版本无法自动处理，请稍后重试"
    if "频繁" in text or "429" in text:
        return "统一身份认证请求过于频繁，请稍后再试"
    if "超时" in text or "timeout" in text:
        return "统一身份认证请求超时，请检查网络后重试"
    if "无法连接" in text or "connection" in text:
        return "无法连接统一身份认证，请检查校园网或 WebVPN"
    return "登录教务系统失败，请检查账号密码，或确认当前网络能访问校园网/WebVPN"


def _fetch_error_message(exc: Exception) -> str:
    text = str(exc)
    if "未返回本科课程表" in text:
        return "教务系统未返回本科课表，请确认账号类型或稍后重试"
    if "未返回当前学期" in text:
        return "教务系统未返回当前学期，请确认账号类型或稍后重试"
    if "会话初始化" in text:
        return "教务系统课表会话初始化失败，请检查校园网或 WebVPN 后重试"
    if "未返回 JSON" in text or "接口" in text and "返回" in text:
        return "教务系统返回了无法解析的数据，请稍后重试"
    return "读取课表失败，请稍后重试"


def _default_login(username: str, password: str):
    import bit_login

    session = TimeoutSession(SCHOOL_REQUEST_TIMEOUT_SECONDS)
    with redirect_stdout(io.StringIO()):
        return bit_login.jxzxehall_login(session=session).login(username, password).get_session()


def _prepare_course_session(session) -> None:
    from bit_login.config import CONFIG

    base = CONFIG["urls"]["active"]["jxzxehall_app"].rstrip("/")
    headers = CONFIG["headers"]["jxzxehall"]
    for path in COURSE_APP_PATHS:
        response = session.get(
            f"{base}{path}",
            headers=headers,
            timeout=SCHOOL_REQUEST_TIMEOUT_SECONDS,
            allow_redirects=False,
        )
        if 300 <= response.status_code < 400:
            raise RuntimeError("教学中心课表会话初始化返回认证跳转")
        response.raise_for_status()


def _default_fetch_courses(session):
    import bit_login

    _prepare_course_session(session)
    return bit_login.jxzxehall.course(session).get_courses()


def _calendar_url() -> str:
    from bit_login.config import CONFIG

    base = CONFIG["urls"]["active"]["jxzxehall_app"]
    return f"{base}/jwapp/sys/kxjas/modules/kxjas/rqzhzcjc.do"


def calendar_entry_from_payload(payload: object, day: date) -> CalendarEntry | None:
    datas = payload.get("datas") if isinstance(payload, dict) else None
    block = datas.get("rqzhzcjc") if isinstance(datas, dict) else None
    if isinstance(block, dict):
        rows = block.get("rows") if "rows" in block else [block]
    elif isinstance(block, list):
        rows = block
    else:
        rows = []
    if isinstance(rows, dict):
        rows = [rows]
    if not isinstance(rows, list) or not rows:
        return None

    row = rows[0]
    if not isinstance(row, dict):
        return None
    match = re.search(r"-?\d+", str(row.get("ZC", "")))
    if not match:
        return None
    week = int(match.group())
    if week < 1:
        return None
    raw_weekday = row.get("XQJ") or row.get("XQ")
    try:
        weekday = int(raw_weekday) if raw_weekday is not None else day.isoweekday()
    except (TypeError, ValueError):
        weekday = day.isoweekday()
    if not 1 <= weekday <= 7:
        weekday = day.isoweekday()
    return CalendarEntry(date=day.isoformat(), week=week, weekday=weekday)


def _default_fetch_calendar(
    session, term: str, dates: list[date]
) -> list[CalendarEntry]:
    try:
        xn, xq = term.rsplit("-", 1)
        from bit_login.config import CONFIG
        url = _calendar_url()
        headers = CONFIG["headers"]["base"]
    except (ValueError, KeyError, ImportError):
        return []

    entries: list[CalendarEntry] = []
    failures = 0
    for day in dates:
        try:
            response = session.post(
                url,
                data={"RQ": day.isoformat(), "XN": xn, "XQ": xq},
                headers=headers,
                timeout=CALENDAR_TIMEOUT_SECONDS,
            )
            response.raise_for_status()
            entry = calendar_entry_from_payload(response.json(), day)
            if entry is not None:
                entries.append(entry)
        except Exception as exc:
            failures += 1
            logger.info(
                "日历切片 %s 获取失败：%s",
                day.isoformat(),
                redact(str(exc))[:120],
            )
    if failures:
        logger.warning("日历切片有 %d 天获取失败", failures)
    return entries


class BitSchoolGateway:
    def __init__(
        self,
        *,
        login: Callable[[str, str], object] | None = None,
        fetch_courses: Callable[[object], dict] | None = None,
        fetch_calendar: (
            Callable[[object, str, list[date]], list[CalendarEntry]] | None
        ) = None,
        today: Callable[[], date] | None = None,
        calendar_days: int = 14,
    ):
        self._login = login if login is not None else _default_login
        self._fetch_courses = (
            fetch_courses if fetch_courses is not None else _default_fetch_courses
        )
        self._fetch_calendar = (
            fetch_calendar if fetch_calendar is not None else _default_fetch_calendar
        )
        self._today = today if today is not None else (lambda: datetime.now(TZ).date())
        self._calendar_days = calendar_days

    def fetch(self, username: str, password: str) -> FetchedSchedule:
        try:
            session = self._login(username, password)
        except SchoolError:
            raise
        except Exception as exc:
            raise SchoolError("LOGIN_FAILED", _login_error_message(exc)) from None

        try:
            raw = self._fetch_courses(session)
        except SchoolError:
            raise
        except Exception as exc:
            raise SchoolError("FETCH_FAILED", _fetch_error_message(exc)) from None

        if not isinstance(raw, dict):
            raise SchoolError("DATA_ERROR", "教务系统返回的课表格式不正确")
        term = raw.get("term")
        first_day_text = raw.get("firstDay")
        rows = raw.get("data")
        if not isinstance(term, str) or not term:
            raise SchoolError("DATA_ERROR", "教务系统未返回当前学期")
        if not isinstance(first_day_text, str) or not first_day_text:
            raise SchoolError("DATA_ERROR", "教务系统未返回学期起始日期")
        try:
            first_day = date.fromisoformat(first_day_text)
        except ValueError as exc:
            raise SchoolError("DATA_ERROR", "学期起始日期格式不正确") from exc
        if not isinstance(rows, list):
            raise SchoolError("DATA_ERROR", "教务系统未返回课程列表")

        start = self._today()
        days = [
            start + timedelta(days=index) for index in range(self._calendar_days)
        ]
        try:
            calendar = self._fetch_calendar(session, term, days)
        except Exception as exc:
            logger.info("日历切片整体获取失败：%s", redact(str(exc))[:120])
            calendar = []
        if not isinstance(calendar, list):
            calendar = []

        return FetchedSchedule(
            term=term,
            first_day=first_day,
            rows=rows,
            calendar=calendar,
        )
