"""工作台 can mount this callable behind its authenticated server, without starting a second server."""

from copy import deepcopy
from dataclasses import dataclass
import json


@dataclass(frozen=True)
class DeskSession:
    """Created by the host. Never deserialize this object from the browser's request body."""

    user_id: str
    session_id: str
    context: dict
    replay: str = "default"
    display_name: str = ""
    key_configured: bool = False
    presentation: bool = False


class WorkbenchPort:
    paths = {"/api/user-agent/v1"}

    def __init__(self, agent_for_session):
        # 工作台 resolves the current user's own model client here; no account secrets enter requests.
        self.agent_for_session = agent_for_session

    def dispatch(self, session, request):
        if not (
            isinstance(session, DeskSession)
            and session.user_id
            and session.session_id
            and isinstance(request, dict)
            and isinstance(request.get("action"), str)
        ):
            return dict(ok=False, screen="notice", message="请先登录并选择操作。")
        op = request["action"]
        if session.presentation and op not in {"process", "study"}:
            return dict(ok=False, screen="notice", message="展示入口仅提供公开协作和实验记录。")
        agent = self.agent_for_session(session)
        if op == "account":
            return dict(
                schema="user_agent.v1",
                ok=True,
                screen="account",
                display_name=session.display_name,
                key_configured=bool(session.key_configured),
                language_ready=agent.language.complete is not None,
                research_ready=agent.research is not None,
                data_mode=session.context["mode"],
            )
        return agent.handle(
            session.user_id,
            request,
            context=deepcopy(session.context),
            session_id=session.session_id,
            replay=session.replay,
        )

    def _route(self, environ, request):
        return self.dispatch(environ["eventscope.session"], request)

    def __call__(self, environ, start_response):
        """Optional WSGI endpoint. The host provides eventscope.session after auth and CSRF checks."""
        try:
            if environ.get("REQUEST_METHOD") != "POST" or environ.get("PATH_INFO") not in self.paths:
                status, data = "404 Not Found", dict(ok=False, message="未知入口。")
            elif not isinstance(environ.get("eventscope.session"), DeskSession):
                status, data = "401 Unauthorized", dict(ok=False, message="请先登录。")
            elif environ.get("CONTENT_TYPE", "").partition(";")[0].strip() != "application/json":
                status, data = "415 Unsupported Media Type", dict(ok=False, message="请使用 JSON 请求。")
            else:
                size = int(environ.get("CONTENT_LENGTH") or 0)
                if not 0 < size <= 1024 * 1024:
                    raise ValueError
                request = json.loads(environ["wsgi.input"].read(size))
                data = self._route(environ, request)
                status = "200 OK" if data.get("ok") else "400 Bad Request"
            output = json.dumps(data, ensure_ascii=False, allow_nan=False).encode("utf-8")
        except (ValueError, TypeError, RecursionError):
            status, output = "400 Bad Request", b'{"ok":false,"error":"invalid_request"}'
        except Exception:
            status, output = "503 Service Unavailable", b'{"ok":false,"error":"unavailable"}'
        start_response(
            status,
            [
                ("Content-Type", "application/json; charset=utf-8"),
                ("Cache-Control", "no-store"),
                ("Content-Length", str(len(output))),
            ],
        )
        return [output]
