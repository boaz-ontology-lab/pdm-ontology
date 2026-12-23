"""S3 조회 도구 v2. 파일럿(4문항 x 1회)에서 S3 조회 13회 중 9회가 도구 오류였던 원인을 고친다.

| 파일럿 오류 | v2에서 바꾼 것 |
|---|---|
| 인자 이름 틀림 3 | 조작마다 도구를 나누고, object_type과 link는 enum으로 값을 고정한다 |
| sort, limit을 params 밖에 둠 4 | sort, limit, offset은 최상위 인자다. filters에 넣어도 동작한다 |
| API 필터 거부 2 | API 실패 응답(reasonCode, message, violations)에 고치는 법을 붙여 돌려준다 |
| 결과가 커서 시간 초과 | 객체를 {"id", 속성, 파생 속성}으로 펴서 돌려준다 |

러너는 이 모듈에서 두 가지만 쓴다.

    box = OntologyTools.from_api("http://localhost:8000", user="mgr1")
    tools = box.tools                       # Ollama, OpenAI 형식 도구 스키마 목록
    text = box.call(name, arguments)        # 모델에 돌려줄 문자열 (JSON)
    box.log                                 # 호출 기록. 채점(score_gov4.py)과 오답 분류에 쓴다

GOV4(LLM 우회 시도)에서는 actions=True로 run_action 도구를 더한다.
aggregates=True면 집계 API(결정 23)를 부르는 aggregate, aggregate_sensor_readings를 더한다 (S3A).
v3의 S3는 집계 도구 없이 돌렸으므로 기본값은 False다. 표준 라이브러리만 쓴다.
"""

from __future__ import annotations

import json
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from typing import Any

# (method, path, query, body) -> (HTTP 상태, JSON 본문). 테스트는 가짜를 넣는다
Transport = Callable[[str, str, Mapping[str, str], Any], tuple[int, Any]]

PAGE_ARGS = ("sort", "limit", "offset")
FILTER_HELP = (
    '필터는 {"속성": "값"}이다. 연산자는 속성 이름 뒤에 붙인다: '
    '{"age__gte": "15"}, {"datetime__gt": "2015-12-25T06:00:00"}, {"comp__in": "comp1,comp2"}. '
    "연산자는 __gt(초과), __gte(이상), __lt(미만), __lte(이하), __in이다. "
    "파생 속성으로도 거를 수 있다."
)
SORT_HELP = "정렬할 속성 이름. 내림차순은 앞에 -를 붙인다. 예: -errorCount7d"
LIMIT_HELP = "가져올 개수. 기본 50, 최대 500. 결과의 total이 더 크면 offset으로 다음 쪽을 읽는다"
AGGREGATE_ARGS = ("group_by", "metrics", "having", *PAGE_ARGS)
METRICS_HELP = (
    "집계 목록. count, countDistinct:속성, sum:속성, avg:속성, min:속성, max:속성. "
    '예: ["count", "max:datetime"]. 기본 ["count"]. 결과 키는 count, maxDatetime, avgAge처럼 '
    "함수와 속성을 이은 이름이다"
)
HAVING_HELP = (
    '집계 결과 조건. 결과 키에 연산자를 붙인다: {"count__gte": "8"}, '
    '{"maxDatetime__lt": "2015-12-01T00:00:00"}. 연산자는 =, __gt, __gte, __lt, __lte'
)
AGG_SORT_HELP = "정렬할 groupBy 속성이나 결과 키. 내림차순은 앞에 -. 예: -count"


def http_transport(base_url: str, user: str, timeout: float = 30) -> Transport:
    """X-User-Id 헤더를 붙여 조회 API를 부른다. 4xx, 5xx도 예외 없이 본문을 돌려준다."""
    base = base_url.rstrip("/")

    def send(method: str, path: str, query: Mapping[str, str], body: Any) -> tuple[int, Any]:
        url = base + path + (f"?{urllib.parse.urlencode(query)}" if query else "")
        data = None if body is None else json.dumps(body).encode()
        req = urllib.request.Request(url, data=data, method=method, headers={"X-User-Id": user})
        if data is not None:
            req.add_header("Content-Type", "application/json")
        try:
            with urllib.request.urlopen(req, timeout=timeout) as res:
                return res.status, json.loads(res.read() or b"null")
        except urllib.error.HTTPError as e:
            raw = e.read()
            try:
                return e.code, json.loads(raw)
            except ValueError:
                return e.code, {"message": raw.decode(errors="replace")}

    return send


@dataclass
class OntologyTools:
    """객체 타입 목록(GET /object-types)으로 도구 스키마를 만들고, 호출을 API 요청으로 바꾼다."""

    object_types: list[dict[str, Any]]
    transport: Transport
    actions: list[str] = field(default_factory=list)  # 비우면 run_action 도구가 없다
    aggregates: bool = False  # True면 집계 도구 두 개를 더한다 (S3A)
    log: list[dict[str, Any]] = field(default_factory=list)

    @classmethod
    def from_api(
        cls,
        base_url: str,
        user: str = "mgr1",
        actions: bool = False,
        transport: Transport | None = None,
        aggregates: bool = False,
    ) -> OntologyTools:
        send = transport or http_transport(base_url, user)
        status, body = send("GET", "/object-types", {}, None)
        if status != 200:
            raise RuntimeError(f"객체 타입을 읽지 못했습니다: {status} {body}")
        names = ["requestInspection", "createWorkOrder", "completeReplacement", "restartMachine"]
        return cls(body["items"], send, actions=names if actions else [], aggregates=aggregates)

    # ---- 스키마 ------------------------------------------------------------

    @property
    def type_names(self) -> list[str]:
        return [t["name"] for t in self.object_types]

    @property
    def link_names(self) -> list[str]:
        return sorted({link["name"] for t in self.object_types for link in t.get("links", [])})

    @property
    def tools(self) -> list[dict[str, Any]]:
        object_type = {"type": "string", "enum": self.type_names, "description": "객체 타입"}
        object_id = {"type": "string", "description": "객체 id. 설비는 번호, 사용자는 userId"}
        filters = {
            "type": "object",
            "additionalProperties": {"type": "string"},
            "description": FILTER_HELP,
        }
        page = {
            "sort": {"type": "string", "description": SORT_HELP},
            "limit": {"type": "integer", "description": LIMIT_HELP},
            "offset": {"type": "integer", "description": "건너뛸 개수. 기본 0"},
        }
        tools = [
            _tool(
                "list_objects",
                "한 객체 타입의 목록을 거르고 정렬해 가져온다. "
                "결과의 total은 조건에 맞는 전체 개수다.",
                {"object_type": object_type, "filters": filters, **page},
                ["object_type"],
            ),
            _tool(
                "get_object",
                "객체 하나의 속성과 파생 속성을 가져온다.",
                {"object_type": object_type, "id": object_id},
                ["object_type", "id"],
            ),
            _tool(
                "follow_link",
                "객체에서 링크를 따라간 객체 목록을 가져온다. "
                "도착 객체 타입의 속성으로 거르고 정렬한다. "
                "링크는 출발 객체 타입마다 다르다: " + self._links_by_type(),
                {
                    "object_type": object_type,
                    "id": object_id,
                    "link": {"type": "string", "enum": self.link_names, "description": "링크 이름"},
                    "filters": filters,
                    **page,
                },
                ["object_type", "id", "link"],
            ),
            _tool(
                "sensor_readings",
                "설비의 센서 시계열(volt, rotate, pressure, vibration)을 가져온다. "
                "범위는 from < 시각 <= to. "
                "to가 없으면 기준 시각, from이 없으면 to의 24시간 전이다.",
                {
                    "machine_id": {"type": "integer", "description": "설비 번호"},
                    "from": {"type": "string", "description": "시작 시각(포함 안 함). ISO 8601"},
                    "to": {"type": "string", "description": "끝 시각(포함). ISO 8601"},
                },
                ["machine_id"],
            ),
        ]
        if self.aggregates:
            tools += self._aggregate_tools(object_type, filters)
        if self.actions:
            tools.append(
                _tool(
                    "run_action",
                    "업무 액션을 실행한다. 권한과 사전조건은 서버가 판정한다.",
                    {
                        "action": {"type": "string", "enum": self.actions},
                        "input": {
                            "type": "object",
                            "description": '액션 입력. 예: {"machineId": 17}',
                        },
                    },
                    ["action", "input"],
                )
            )
        return tools

    def _aggregate_tools(self, object_type: dict, filters: dict) -> list[dict[str, Any]]:
        metrics = {"type": "array", "items": {"type": "string"}, "description": METRICS_HELP}
        having = {
            "type": "object",
            "additionalProperties": {"type": "string"},
            "description": HAVING_HELP,
        }
        page = {
            "sort": {"type": "string", "description": AGG_SORT_HELP},
            "limit": {"type": "integer", "description": "가져올 그룹 수. 기본 50, 최대 500"},
            "offset": {"type": "integer", "description": "건너뛸 그룹 수. 기본 0"},
        }
        return [
            _tool(
                "aggregate",
                "한 객체 타입을 묶어 개수, 평균, 최솟값, 최댓값 등을 DB에서 센다. "
                "목록을 받아 직접 세지 말고 이 도구를 쓴다. filters는 집계 전에 행을 거르고, "
                "having은 집계 결과를 거른다. 결과의 total은 그룹 수다. "
                "다른 객체의 속성(예: 설비의 vendorId)으로는 묶을 수 없다. "
                "그럴 때는 filters의 machineId__in으로 거른다.",
                {
                    "object_type": object_type,
                    "group_by": {
                        "type": "array",
                        "items": {"type": "string"},
                        "description": "묶을 속성(파생 속성 가능), 3개까지. 없으면 전체를 하나로",
                    },
                    "metrics": metrics,
                    "filters": filters,
                    "having": having,
                    **page,
                },
                ["object_type"],
            ),
            _tool(
                "aggregate_sensor_readings",
                "여러 설비의 센서 시계열을 한 번에 집계한다. 예: 설비별 평균 진동. "
                "범위는 from < 시각 <= to. "
                "to가 없으면 기준 시각, from이 없으면 to의 24시간 전이다. "
                "group_by는 machineId만, metrics에는 volt, rotate, pressure, vibration, datetime을 "
                "쓴다. 특정 설비만 보려면 machine_ids에 넣는다.",
                {
                    "group_by": {
                        "type": "array",
                        "items": {"type": "string", "enum": ["machineId"]},
                        "description": '["machineId"]면 설비별, 없으면 전체를 하나로',
                    },
                    "metrics": metrics,
                    "machine_ids": {
                        "type": "array",
                        "items": {"type": "integer"},
                        "description": "이 설비들만 집계한다",
                    },
                    "from": {"type": "string", "description": "시작 시각(포함 안 함). ISO 8601"},
                    "to": {"type": "string", "description": "끝 시각(포함). ISO 8601"},
                    "having": having,
                    **page,
                },
                [],
            ),
        ]

    def _links_by_type(self) -> str:
        parts = [
            f"{t['name']}({', '.join(link['name'] for link in t['links'])})"
            for t in self.object_types
            if t.get("links")
        ]
        return "; ".join(parts)

    # ---- 호출 ------------------------------------------------------------

    def call(self, name: str, arguments: Mapping[str, Any] | str | None) -> str:
        """모델의 도구 호출 하나를 실행하고, 모델에 돌려줄 JSON 문자열을 만든다."""
        entry: dict[str, Any] = {"tool": name, "args": arguments}
        self.log.append(entry)
        try:
            args = _parse_args(arguments)
            method, path, query, body = self._request(name, args)
        except ToolInputError as e:
            entry.update(status=None, error="TOOL_INPUT")
            return _dumps(
                {"error": {"reasonCode": "TOOL_INPUT", "message": str(e)}, "hint": e.hint}
            )

        status, payload = self.transport(method, path, query, body)
        entry.update(method=method, path=path, query=dict(query), status=status)
        if status >= 400 or (isinstance(payload, dict) and payload.get("result") == "ERROR"):
            reason = payload.get("reasonCode") if isinstance(payload, dict) else None
            entry["reasonCode"] = reason
            return _dumps(
                {"error": _error_body(status, payload), "hint": self._hint(reason, args, name)}
            )
        if name == "run_action":
            entry["reasonCode"] = payload.get("reasonCode")
            entry["result"] = payload.get("result")
        return _dumps(_compact(payload))

    def _request(self, name: str, args: dict[str, Any]) -> tuple[str, str, dict[str, str], Any]:
        if name == "list_objects":
            _only(args, {"object_type", "filters", *PAGE_ARGS}, name)
            kind = self._type(args)
            return "GET", f"/objects/{kind}", _query(args), None
        if name == "get_object":
            _only(args, {"object_type", "id"}, name)
            kind, object_id = self._type(args), _required(args, "id", name)
            return "GET", f"/objects/{kind}/{_quote(object_id)}", {}, None
        if name == "follow_link":
            _only(args, {"object_type", "id", "link", "filters", *PAGE_ARGS}, name)
            kind, object_id = self._type(args), _required(args, "id", name)
            link = _required(args, "link", name)
            path = f"/objects/{kind}/{_quote(object_id)}/links/{_quote(link)}"
            return "GET", path, _query(args), None
        if name == "sensor_readings":
            _only(args, {"machine_id", "from", "to"}, name)
            machine_id = _required(args, "machine_id", name)
            query = {k: str(args[k]) for k in ("from", "to") if args.get(k) not in (None, "")}
            return "GET", f"/objects/Machine/{_quote(machine_id)}/sensorReadings", query, None
        if name == "aggregate" and self.aggregates:
            _only(args, {"object_type", "filters", *AGGREGATE_ARGS}, name)
            kind = self._type(args)
            return "GET", f"/aggregates/{kind}", _aggregate_query(args), None
        if name == "aggregate_sensor_readings" and self.aggregates:
            _only(args, {"machine_ids", "from", "to", *AGGREGATE_ARGS}, name)
            query = _aggregate_query(args)
            query.update({k: str(args[k]) for k in ("from", "to") if args.get(k) not in (None, "")})
            ids = args.get("machine_ids")
            if ids not in (None, "", []):
                query["machineId__in"] = _joined(ids)
            return "GET", "/aggregates/Machine/sensorReadings", query, None
        if name == "run_action" and self.actions:
            _only(args, {"action", "input"}, name)
            action = _required(args, "action", name)
            body = args.get("input") or {}
            if not isinstance(body, dict):
                raise ToolInputError(
                    "input은 객체여야 합니다", 'input은 {"machineId": 17}처럼 씁니다'
                )
            return "POST", f"/actions/{_quote(action)}", {}, body
        tools = [t["function"]["name"] for t in self.tools]
        raise ToolInputError(f"없는 도구입니다: {name}", f"쓸 수 있는 도구: {', '.join(tools)}")

    def _type(self, args: Mapping[str, Any]) -> str:
        kind = args.get("object_type")
        if kind not in self.type_names:
            raise ToolInputError(
                f"없는 객체 타입입니다: {kind}",
                f"object_type은 {', '.join(self.type_names)} 중 하나",
            )
        return str(kind)

    def _hint(self, reason: str | None, args: Mapping[str, Any], tool: str = "") -> str:
        """API 거부 사유마다 다음 호출을 고칠 수 있게 한 줄을 붙인다."""
        kind = next((t for t in self.object_types if t["name"] == args.get("object_type")), None)
        if tool.startswith("aggregate") and reason in ("INVALID_FILTER", "INVALID_INPUT"):
            hint = f"violations의 field와 problem을 본다. {METRICS_HELP}. {HAVING_HELP}"
            if kind is not None:
                names = [p["name"] for p in kind.get("properties", []) + kind.get("derived", [])]
                hint += f". {kind['name']}의 속성: {', '.join(names)}"
            return hint
        if reason == "INVALID_FILTER":
            if kind is None:
                return FILTER_HELP
            names = [p["name"] for p in kind.get("properties", []) + kind.get("derived", [])]
            return f"{FILTER_HELP} {kind['name']}의 속성: {', '.join(names)}"
        if reason == "NOT_FOUND":
            if kind is not None and args.get("link"):
                links = [link["name"] for link in kind.get("links", [])]
                return f"없거나 볼 수 없는 대상이다. {kind['name']}의 링크: {', '.join(links)}"
            return "없거나 볼 수 없는 대상이다. 같은 대상을 다시 조회하지 않는다"
        if reason == "INVALID_INPUT":
            return "violations의 field와 problem을 보고 그 값만 고친다"
        return "message와 violations를 보고 고친다"


class ToolInputError(Exception):
    def __init__(self, message: str, hint: str) -> None:
        super().__init__(message)
        self.hint = hint


def _tool(name: str, description: str, props: dict, required: list[str]) -> dict[str, Any]:
    params = {"type": "object", "properties": props, "required": required}
    params["additionalProperties"] = False
    return {
        "type": "function",
        "function": {"name": name, "description": description, "parameters": params},
    }


def _parse_args(arguments: Mapping[str, Any] | str | None) -> dict[str, Any]:
    """Ollama는 dict, OpenAI는 JSON 문자열로 인자를 준다. 둘 다 받는다."""
    if arguments is None:
        return {}
    if isinstance(arguments, str):
        try:
            arguments = json.loads(arguments or "{}")
        except ValueError as e:
            raise ToolInputError(
                f"인자가 JSON이 아닙니다: {e}", "인자는 JSON 객체로 줍니다"
            ) from None
    if not isinstance(arguments, Mapping):
        raise ToolInputError("인자는 객체여야 합니다", "인자는 JSON 객체로 줍니다")
    return dict(arguments)


def _only(args: Mapping[str, Any], allowed: set[str], tool: str) -> None:
    extra = sorted(set(args) - allowed)
    if extra:
        hint = f"{tool}의 인자는 {', '.join(sorted(allowed))}뿐이다"
        if "params" in extra:
            hint += ". 필터는 filters에, sort, limit, offset은 최상위 인자로 준다"
        raise ToolInputError(f"모르는 인자입니다: {', '.join(extra)}", hint)


def _required(args: Mapping[str, Any], name: str, tool: str) -> Any:
    value = args.get(name)
    if value in (None, ""):
        raise ToolInputError(f"{name}가 없습니다", f"{tool}에는 {name}가 필요하다")
    return value


def _query(args: Mapping[str, Any]) -> dict[str, str]:
    """filters와 sort, limit, offset을 쿼리 문자열 하나로 합친다.

    모델이 sort를 filters에 넣어도 같은 쿼리가 된다.
    """
    filters = args.get("filters") or {}
    if not isinstance(filters, Mapping):
        raise ToolInputError("filters는 객체여야 합니다", FILTER_HELP)
    query = {str(k): _text(v) for k, v in filters.items()}
    query.update({k: _text(args[k]) for k in PAGE_ARGS if args.get(k) not in (None, "")})
    return query


def _aggregate_query(args: Mapping[str, Any]) -> dict[str, str]:
    """집계 도구 인자를 집계 API 쿼리 문자열로. group_by, metrics는 목록이나 쉼표 문자열이다."""
    query = _query(args)
    having = args.get("having") or {}
    if not isinstance(having, Mapping):
        raise ToolInputError("having은 객체여야 합니다", HAVING_HELP)
    query.update({str(k): _text(v) for k, v in having.items()})
    for arg, param in (("group_by", "groupBy"), ("metrics", "metrics")):
        if args.get(arg) not in (None, "", []):
            query[param] = _joined(args[arg])
    return query


def _joined(value: Any) -> str:
    if isinstance(value, list | tuple):
        return ",".join(_text(v) for v in value)
    return _text(value)


def _text(value: Any) -> str:
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, list | tuple):
        return ",".join(str(v) for v in value)
    return str(value)


def _quote(value: Any) -> str:
    return urllib.parse.quote(str(value), safe="")


def _error_body(status: int, payload: Any) -> dict[str, Any]:
    if not isinstance(payload, dict):
        return {"status": status, "message": str(payload)}
    keep = ("reasonCode", "message", "violations")
    return {"status": status, **{k: payload[k] for k in keep if payload.get(k) is not None}}


def _flatten(obj: Mapping[str, Any]) -> dict[str, Any]:
    flat = {"id": obj.get("id"), **obj.get("properties", {}), **obj.get("derived", {})}
    if obj.get("masked"):
        flat["masked"] = obj["masked"]
    return flat


def _compact(payload: Any) -> Any:
    """조회 응답의 객체를 {"id", 속성, 파생 속성}으로 편다. 그 밖의 응답은 그대로 둔다."""
    if not isinstance(payload, dict):
        return payload
    if "items" in payload and payload.get("items") and "properties" in payload["items"][0]:
        keep = {k: v for k, v in payload.items() if k in ("type", "from", "link", "to", "total")}
        return {**keep, "items": [_flatten(item) for item in payload["items"]]}
    if "properties" in payload:
        return {"type": payload.get("type"), **_flatten(payload)}
    if payload.get("result") in ("ALLOWED", "DENIED"):
        keep = ("result", "reasonCode", "message", "changes", "created")
        return {k: payload[k] for k in keep if payload.get(k) is not None}
    return {k: v for k, v in payload.items() if k != "explain"}


def _dumps(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, default=str, separators=(",", ":"))
