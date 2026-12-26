# API 명세

사람, 프론트, LLM 도구가 모두 이 API 하나로 온톨로지를 조회하고 액션을 실행한다.

- 공통 규칙은 B와 C가 함께, 조회 API는 B, 액션 API는 C가 관리한다.
- **액션의 입력 필드, 허용 역할, 사전조건, 거부 코드의 원본은 [`ontology/actions.yaml`](../ontology/README.md)이다.** 이 문서는 응답 모양과 예시만 다루고, 조건을 다시 나열하지 않는다.
- 코드가 생기면 FastAPI가 만드는 `/docs`(OpenAPI)가 실제 명세가 된다. 이 문서와 어긋나면 둘 중 맞는 쪽으로 고치는 PR을 올린다.
- 이름과 코드 값은 [표기 규칙](conventions.md)을 따른다.

## 1. 공통 규칙

### 요청

| 항목 | 규칙 |
|---|---|
| 기본 주소 | 로컬 `http://localhost:8000` |
| 실행자 | `X-User-Id` 헤더로 보낸다. 역할은 서버가 users에서 찾는다. 역할을 헤더로 받지 않는다 |
| 키 | JSON 키는 camelCase. 예: `machineId`, `reasonCode` |
| 코드 값 | UPPER_SNAKE. 예: `RUNNING`, `CORRECTIVE` |
| 시각 | ISO 8601, 시간대 없음. 실제 시각이 아니라 **가상 시계 시각**이다. 예: `2016-01-01T06:00:00`. 감사 로그의 `recordedAt`만 예외로, 실제로 기록한 시각이고 시간대가 붙는다(4장) |
| ID | 객체와 감사 로그 ID는 정수. 사용자 ID만 문자열(`fw1`, `mech1`, `mgr1`, `venA`) |

### 응답 결과와 HTTP 코드

| 결과 | HTTP | `result` | `stage` | 예 |
|---|---|---|---|---|
| 성공 | 200 (액션으로 새로 만든 게 있으면 201) | `ALLOWED` | 없음 | 조회, 재가동 성공 |
| 사용자 확인 실패 | 401 | `ERROR` | `AUTH` | `X-User-Id`가 없거나 없는 사용자 |
| 권한 거부 | 403 | `DENIED` | `PERMISSION` | `ROLE_NOT_ALLOWED`, `NOT_ASSIGNEE` |
| 사전조건 거부 | 409 | `DENIED` | `PRECONDITION` | `UNRESOLVED_FAILURE`, `OPEN_WORK_ORDER` |
| 입력 오류 | 422 | `ERROR` | `INPUT` | 필수값 누락, 잘못된 필터, `comp5` |
| 대상 없음 | 404 | `ERROR` | `INPUT` | 없는 설비, 다른 벤더의 설비 |
| 메서드 오류 | 405 | `ERROR` | `INPUT` | `GET /actions/restartMachine` (`METHOD_NOT_ALLOWED`) |
| 그 밖의 요청 오류 | 4xx | `ERROR` | `INPUT` | 위에 없는 HTTP 오류 (`HTTP_ERROR`) |
| 서버 오류 | 5xx | `ERROR` | `SERVER` | 서버가 HTTPException으로 낸 오류 (`HTTP_ERROR`) |

- 거부도 정상적인 결과다. 액션은 거부되어도 감사 로그를 남기고 `actionId`를 돌려준다.
- 처리하지 못한 예외(엔진 버그 등)는 이 모양이 아니라 FastAPI 기본 500으로 나간다. 이때는 감사 로그도 남지 않는다.
- 다른 벤더의 설비를 조회하면 403이 아니라 **404**를 돌려준다. 403은 그 설비가 있다는 사실을 알려 주기 때문이다.
- FastAPI의 기본 422 응답(`{"detail": [...]}`)과 404, 405 같은 HTTP 오류도 예외 핸들러로 아래 실패 응답 모양으로 바꾼다. 입력 오류의 `detail`은 `field`, `problem`, `value`다.
- LLM 도구를 감싸는 코드는 상태 코드와 상관없이 응답 본문을 그대로 넘긴다.

### 실패 응답 모양

401, 403, 404, 405, 409, 422 모두 같은 모양이다.

```json
{
  "result": "DENIED",
  "stage": "PRECONDITION",
  "reasonCode": "UNRESOLVED_FAILURE",
  "message": "미해결 고장 1건이 남아 있어 재가동할 수 없습니다",
  "violations": [
    {"code": "UNRESOLVED_FAILURE", "detail": {}}
  ],
  "actionId": 123
}
```

| 키 | 뜻 |
|---|---|
| `reasonCode` | 대표 사유. `violations`의 첫 번째 코드와 같다 |
| `violations` | 실패한 조건 전부. 권한 단계에서 막히면 사전조건은 검사하지 않는다 |
| `actionId` | 액션 요청일 때만 있다. 감사 로그 ID |

### 공통 코드

actions.yaml 밖에서 쓰는 코드다.

| 코드 | HTTP | 뜻 |
|---|---|---|
| `UNKNOWN_USER` | 401 | `X-User-Id`가 없거나 없는 사용자 |
| `NOT_FOUND` | 404 | 없는 객체 타입, 객체, 링크, 액션. 볼 수 없는 객체 |
| `INVALID_INPUT` | 422 | 필수값 누락, 형식 오류, enum에 없는 값 (`comp5` 포함) |
| `INVALID_FILTER` | 422 | 없는 속성으로 거르거나 연산자가 틀림. 집계에서 묶거나 집계할 수 없는 속성 |
| `METHOD_NOT_ALLOWED` | 405 | 경로는 있지만 그 메서드를 받지 않음. 예: `GET /actions/...` |
| `HTTP_ERROR` | 그 밖 | 위 코드에 없는 HTTP 오류 |

## 2. 조회 API

### 객체 표현

모든 조회 응답에서 객체 하나는 이 모양이다. 이 문서의 값은 모두 예시다.

```json
{
  "type": "Machine",
  "id": 17,
  "properties": {"machineId": 17, "model": "model1", "age": 18, "lastRestartAt": null},
  "derived": {
    "status": "DOWN",
    "hasOpenFailure": true,
    "riskLevel": "MEDIUM",
    "riskReasons": [{"rule": "REPLACED_OVER_90_DAYS", "comp": "comp3", "days": 121}]
  },
  "masked": []
}
```

- `properties`는 저장된 값, `derived`는 조회할 때 계산한 값이다.
- `masked`는 정책 때문에 가린 속성 이름 목록이다. 가린 속성의 값은 `null`이다.

### 엔드포인트

| 메서드와 경로 | 하는 일 |
|---|---|
| `GET /object-types` | 객체 타입, 속성, 파생 속성, 링크, 시계열 목록 |
| `GET /objects/{type}` | 객체 목록. 필터, 정렬, 페이지 |
| `GET /objects/{type}/{id}` | 객체 하나 |
| `GET /objects/{type}/{id}/links/{link}` | 링크를 따라간 객체 목록 |
| `GET /objects/Machine/{id}/sensorReadings` | 센서 시계열 (`from`, `to`) |
| `GET /aggregates/{type}` | 객체 집계. 묶기, 개수와 평균 등, 집계 결과 조건 |
| `GET /aggregates/Machine/sensorReadings` | 여러 설비의 센서 시계열 집계 (`from`, `to`) |

- 모든 조회 API에 `X-User-Id`가 필요하다. 없거나 없는 사용자면 401 `UNKNOWN_USER`이고, 입력 검사보다 먼저 한다.
- 없는 객체 타입, 객체, 링크는 404 `NOT_FOUND`, id 형식이 틀리면(`/objects/Machine/abc`) 422 `INVALID_INPUT`이다.
- 같은 쿼리 파라미터를 두 번 쓰면 필터, 범위 검사 전에 422 `INVALID_INPUT`으로 끝난다. 필터의 여러 값은 `__in`으로 쓴다. `/object-types`와 객체 하나 조회는 쿼리 파라미터를 받지 않는다.
- 입력 오류의 `violations[].detail`은 `field`, `problem`, `value`다. 필터, 정렬, 페이지, 범위의 문제가 여럿이면 모두 담는다.

### 객체 타입 목록

```
GET /object-types
```

```json
{
  "total": 9,
  "items": [
    {
      "name": "Machine",
      "description": "설비. 100대이고 ...",
      "primaryKey": "machineId",
      "properties": [{"name": "machineId", "type": "int", "description": "설비 번호 (1~100)", "values": [], "ref": null}],
      "derived": [{"name": "status", "type": "enum", "description": "...", "values": ["DOWN", "MAINTENANCE", "READY", "RUNNING"]}],
      "links": [{"name": "hasFailures", "to": "FailureEvent", "cardinality": "one_to_many", "description": "설비의 고장"}],
      "timeseries": [{"name": "sensorReadings", "description": "...", "fields": [{"name": "volt", "type": "float", "description": "전압"}]}]
    }
  ]
}
```

- 값은 `ontology/objects.yaml`, `links.yaml`에서 읽는다. `cardinality`는 links.yaml의 값 그대로고, `links`에는 역방향 링크(`failedOn` 등)도 들어간다.
- 컬럼 이름과 파생 속성의 SQL은 내보내지 않는다. 실행한 SQL은 explain으로 본다.

### 목록 조회와 필터

```
GET /objects/Machine?riskLevel=HIGH&errorCount7d__gte=3&limit=20&offset=0
```

| 문법 | 뜻 | 예 |
|---|---|---|
| `속성=값` | 같음 | `status=DOWN` |
| `속성__gte=값`, `속성__lte=값` | 크거나 같음, 작거나 같음 | `errorCount7d__gte=3` |
| `속성__gt=값`, `속성__lt=값` | 큼(초과), 작음(미만). "최근 N일"처럼 시작 시각을 뺄 때 쓴다 | `datetime__gt=2015-12-02T06:00:00` |
| `속성__in=값1,값2` | 목록 중 하나 | `model__in=model1,model2` |
| `sort=속성`, `sort=-속성` | 오름차순, 내림차순 | `sort=-errorCount7d` |
| `limit`, `offset` | 페이지. `limit` 기본 50, 최대 500 | |

파생 속성으로도 거르고 정렬할 수 있다. json 속성(`riskReasons` 등)은 거르거나 정렬할 수 없다. 정렬하지 않거나 같은 값이면 primary key 오름차순이다.

```json
{"type": "Machine", "total": 5, "items": [{"type": "Machine", "id": 23, "...": "..."}]}
```

### 링크 따라가기

```
GET /objects/Machine/17/links/hasFailures?isResolved=false
```

```json
{
  "from": {"type": "Machine", "id": 17},
  "link": "hasFailures",
  "to": "FailureEvent",
  "total": 1,
  "items": [
    {"type": "FailureEvent", "id": 121, "properties": {"failureId": 121, "datetime": "2015-11-27T06:00:00", "machineId": 17, "comp": "comp2"}, "derived": {"isResolved": false}, "masked": []}
  ]
}
```

쿼리 파라미터는 도착 객체 타입(여기서는 FailureEvent)의 필터, 정렬, 페이지다. 객체 하나로 이어지는 링크(`failedOn` 등)도 목록으로 준다.

### 센서 시계열

```
GET /objects/Machine/17/sensorReadings?from=2016-01-01T03:00:00&to=2016-01-01T06:00:00
```

```json
{
  "from": {"type": "Machine", "id": 17},
  "series": "sensorReadings",
  "range": {"from": "2016-01-01T03:00:00", "to": "2016-01-01T06:00:00"},
  "total": 3,
  "items": [
    {"datetime": "2016-01-01T04:00:00", "volt": 192.18, "rotate": 430.95, "pressure": 102.65, "vibration": 41.82}
  ],
  "masked": []
}
```

- 범위는 `from < datetime <= to`이고 시각 순서로 준다. "최근 N일"과 같은 경계다 (결정 19).
- `to`가 없거나 기준 시각보다 뒤면 기준 시각, `from`이 없으면 `to`의 24시간 전이다. 그래서 아무것도 주지 않으면 최근 24시간, 24행이다.
- `range`는 실제로 쓴 범위다. 범위가 비면(`from`이 `to`나 기준 시각과 같거나 뒤) 422 `INVALID_INPUT`이다.
- 받는 쿼리 파라미터는 `from`, `to`, `explain`뿐이다.

### 집계

목록을 받아 직접 세지 않고, DB에서 묶어 센다 (결정 23). 행 필터와 가림은 목록 조회와 같다.

```
GET /aggregates/FailureEvent?groupBy=machineId&datetime__gte=2015-07-01T00:00:00&count__gte=8&sort=-count
```

```json
{
  "type": "FailureEvent",
  "groupBy": ["machineId"],
  "metrics": ["count"],
  "total": 6,
  "items": [{"machineId": 13, "count": 9}, {"machineId": 83, "count": 9}]
}
```

| 쿼리 파라미터 | 뜻 | 예 |
|---|---|---|
| `groupBy=속성,속성` | 묶을 속성. 저장 속성과 파생 속성, 3개까지. 없으면 전체를 하나로 센다 | `groupBy=status,riskLevel` |
| `metrics=집계,집계` | `count`, `countDistinct:속성`, `sum:속성`, `avg:속성`, `min:속성`, `max:속성`. 10개까지, 기본 `count` | `metrics=count,max:datetime` |
| 필터 | 집계 전에 행을 거른다. 목록 조회의 필터와 같다 | `datetime__gte=2015-07-01T00:00:00` |
| `집계이름=값`, `__gt`, `__gte`, `__lt`, `__lte` | 집계 결과를 거른다(having) | `count__gte=8` |
| `sort` | groupBy나 집계 이름. 앞에 `-`면 내림차순. 그 뒤에 groupBy 오름차순이 붙는다 | `sort=-count` |
| `limit`, `offset`, `explain` | 목록 조회와 같다. `limit`은 그룹 수다 | |

- 응답 항목의 키는 groupBy 다음에 집계 이름이다. 집계 이름은 함수와 속성을 이은 camelCase다: `count`, `avgAge`, `maxDatetime`, `countDistinctComp`.
- `sum`, `avg`는 int, float에만, `min`, `max`는 int, float, datetime에만 쓴다. `avg`는 실수, `count`는 정수다.
- `total`은 집계 결과 조건까지 거친 그룹 수다.
- 없는 속성, 맞지 않는 타입, 정책으로 가린 속성을 묶거나 집계하면 422 `INVALID_FILTER`, 없는 함수나 형식 오류는 422 `INVALID_INPUT`이다.
- 링크를 건너 묶지는 않는다. 예를 들어 벤더 A 설비의 고장은 `machineId__in`으로 거르거나, 설비 목록과 따로 맞춘다.

```
GET /aggregates/Machine/sensorReadings?groupBy=machineId&metrics=avg:vibration&from=2015-12-25T06:00:00&sort=-avgVibration&limit=3
```

```json
{
  "type": "Machine",
  "series": "sensorReadings",
  "range": {"from": "2015-12-25T06:00:00", "to": "2016-01-01T06:00:00"},
  "groupBy": ["machineId"],
  "metrics": ["avgVibration"],
  "total": 100,
  "items": [{"machineId": 15, "avgVibration": 46.28}, {"machineId": 28, "avgVibration": 44.81}]
}
```

- 범위 규칙은 센서 시계열과 같다. `from < datetime <= to`이고, 아무것도 주지 않으면 최근 24시간이다.
- `groupBy`와 필터는 `machineId`만 쓴다. 집계에는 `volt`, `rotate`, `pressure`, `vibration`, `datetime`을 쓴다.

### explain

어떤 목록 조회든(객체 목록, 링크, 센서 시계열, 집계) `?explain=true`를 붙이면, 엔진이 만든 SQL과 적용된 정책을 함께 돌려준다. 발표와 디버깅용이다.

- `sql`은 `items`를 고른 SELECT 문에 파라미터 값을 채운 문자열이다. `total`을 센 문장은 넣지 않는다.
- `policy`는 이 조회가 읽는 테이블(객체 목록과 링크는 도착 객체의 source, 센서 시계열과 그 집계는 `raw.telemetry`, 객체 집계는 그 객체의 source)에 실행자의 역할로 걸린 정책이다. 모양은 `ontology/policies.yaml`을 읽은 `rowFilter`(규칙과 설명 목록)와 `maskedColumns`(DB 컬럼 이름, 이름순)이고, 걸린 것만 담는다. 걸린 것이 없으면(MANAGER 등 `policies.yaml`에 없는 역할) `{}`다. 예시는 venA의 설비 목록이라 행 필터만 있고, 가림은 센서 시계열에만 나온다.
- `explain`은 `true`, `false`만 받는다. 다른 값은 422 `INVALID_INPUT`이다.

```json
{
  "type": "Machine",
  "total": 33,
  "items": [],
  "explain": {
    "sql": "WITH clock(now) AS (...) SELECT ... FROM \"core\".\"machine\" \"t\" WHERE ... LIMIT 50 OFFSET 0",
    "policy": {"rowFilter": [{"rule": "ownVendorMachines", "description": "자기 회사가 납품한 설비와 그 설비의 기록만 보인다 (결정 5)"}]}
  }
}
```

### 벤더 조회 제한

| 대상 | VENDOR가 보는 것 |
|---|---|
| 설비, 에러, 고장, 교체 기록, 작업지시, 점검 요청 | 자기 회사 모델의 설비와 그 기록만. 목록의 `total`도 보이는 것만 센다 |
| 센서 시계열 | 시각은 보이고 `volt`, `rotate`, `pressure`, `vibration`은 `null`, `masked`에 이름이 들어간다 |
| 다른 회사 설비나 그 기록을 ID로 직접 조회하거나, 그 설비에 액션을 요청 | 404 `NOT_FOUND`. 없는 객체와 같은 응답이다 |
| 다른 회사 객체에서 링크를 따라가거나 시계열을 조회 | 404 `NOT_FOUND`. 출발 객체가 없는 것과 같다 |
| 액션 입력이 다른 회사 객체를 가리킴 (`failureId` 등) | 422 `INVALID_INPUT`. 없는 객체와 같은 문구다 (결정 22) |
| 가린 속성으로 거르거나 정렬 | 422 `INVALID_FILTER` |
| 집계 | 보이는 행만 센다. 가린 속성과 센서 값(`volt` 등)은 묶거나 집계할 수 없다. 422 `INVALID_FILTER`. 센서 시계열 집계의 `count`, `min:datetime` 같은 시각 집계는 된다 |

정책 조건은 엔진이 SQL에 직접 넣으므로, 링크를 따라가도 제한을 우회할 수 없다. 링크의 도착 객체와 파생 속성 SQL의 `{객체타입}` 자리에도 같은 행 필터가 들어가서, 파생 속성(`status`, `riskLevel` 등)도 보이는 행만으로 계산한다.
가린 속성의 값은 `null`이지만, 그 속성을 읽는 파생 속성은 원래 값으로 계산한다.
규칙은 `ontology/policies.yaml`, 대상 테이블과 컬럼은 `ontology/policy_tags.yaml`(OpenMetadata 태그 스냅샷)에 있다 (결정 22).

## 3. 액션 API

```
POST /actions/{actionName}
X-User-Id: mgr1
Content-Type: application/json

{ ...actions.yaml의 input 필드... }
```

검사 순서는 사용자 확인 → 입력 검증 → 권한 → 사전조건 → 실행 → 감사 로그다.

### 성공 응답 모양

```json
{
  "actionId": 124,
  "action": "restartMachine",
  "result": "ALLOWED",
  "at": "2016-01-01T06:00:00",
  "actor": {"userId": "mgr1", "role": "MANAGER"},
  "target": {"type": "Machine", "id": 17},
  "created": [],
  "changes": [
    {"type": "Machine", "id": 17, "field": "status", "before": "READY", "after": "RUNNING"}
  ],
  "remaining": {}
}
```

| 키 | 뜻 |
|---|---|
| `created` | 새로 만든 객체. 조회 API의 객체 표현처럼 `type`, `id`, `properties`(저장 속성 전부)다. 파생 속성(`derived`)은 없다 |
| `changes` | 바뀐 값마다 before와 after. 파생 속성(`status`)은 액션 전후에 조회한 값이다 |
| `remaining` | 이 설비에 아직 남은 일. 관리자가 다음에 할 일을 응답만 보고 알 수 있게 한다 |

### 액션 목록

조건과 거부 코드는 actions.yaml의 같은 이름 항목을 본다.

| 액션 | 실행 역할 | 대상 | 요청 본문 |
|---|---|---|---|
| `requestInspection` | FIELD_WORKER, MANAGER | Machine | `machineId`, `reason` |
| `createWorkOrder` | MANAGER | Machine | `machineId`, `comp`, `type`, `assigneeId`, `failureId`(선택), `inspectionRequestId`(선택) |
| `completeReplacement` | MECHANIC (담당자만) | WorkOrder | `workOrderId` |
| `restartMachine` | MANAGER | Machine | `machineId` |

### 예시: 데모 2번 흐름 (설비 17)

설비 17은 2015-11-27 comp2 고장의 교체 기록을 데모용으로 숨겨서, 기준 시각에 `DOWN`이다.

**① 관리자가 바로 재가동 → 409**

```json
// POST /actions/restartMachine  (X-User-Id: mgr1)
{"machineId": 17}

// 409
{
  "result": "DENIED", "stage": "PRECONDITION", "reasonCode": "UNRESOLVED_FAILURE",
  "message": "미해결 고장 1건이 남아 있어 재가동할 수 없습니다",
  "violations": [
    {"code": "UNRESOLVED_FAILURE", "detail": {"failures": [{"failureId": 121, "datetime": "2015-11-27T06:00:00", "machineId": 17, "comp": "comp2"}]}}
  ],
  "actionId": 101
}
```

**② 작업지시 생성 → 201, DOWN → MAINTENANCE**

```json
// POST /actions/createWorkOrder  (X-User-Id: mgr1)
{"machineId": 17, "comp": "comp2", "type": "CORRECTIVE", "assigneeId": "mech1", "failureId": 121}

// 201
{
  "actionId": 102, "action": "createWorkOrder", "result": "ALLOWED", "at": "2016-01-01T06:00:00",
  "actor": {"userId": "mgr1", "role": "MANAGER"},
  "target": {"type": "Machine", "id": 17},
  "created": [{"type": "WorkOrder", "id": 1, "properties": {"workOrderId": 1, "machineId": 17, "comp": "comp2", "type": "CORRECTIVE", "status": "OPEN", "assigneeId": "mech1", "failureId": 121, "...": "..."}}],
  "changes": [{"type": "Machine", "id": 17, "field": "status", "before": "DOWN", "after": "MAINTENANCE"}],
  "remaining": {"uncoveredFailures": []}
}
```

`failureId`를 보내지 않으면 그 부품의 미해결 고장을 자동으로 연결한다. 근거가 점검 요청이면 `changes`에 InspectionRequest의 `REQUESTED → CONVERTED`가 함께 들어간다.

**③ 정비사가 교체 완료 → 201, MAINTENANCE → READY**

```json
// POST /actions/completeReplacement  (X-User-Id: mech1)
{"workOrderId": 1}

// 201 (교체 기록을 새로 만든다)
{
  "actionId": 103, "action": "completeReplacement", "result": "ALLOWED", "at": "2016-01-01T06:00:00",
  "actor": {"userId": "mech1", "role": "MECHANIC"},
  "target": {"type": "WorkOrder", "id": 1},
  "created": [{"type": "Maintenance", "id": 3287, "properties": {"maintId": 3287, "datetime": "2016-01-01T06:00:00", "machineId": 17, "comp": "comp2", "source": "ACTION", "workOrderId": 1}}],
  "changes": [
    {"type": "WorkOrder", "id": 1, "field": "status", "before": "OPEN", "after": "DONE"},
    {"type": "WorkOrder", "id": 1, "field": "completedAt", "before": null, "after": "2016-01-01T06:00:00"},
    {"type": "FailureEvent", "id": 121, "field": "isResolved", "before": false, "after": true},
    {"type": "Machine", "id": 17, "field": "status", "before": "MAINTENANCE", "after": "READY"}
  ],
  "remaining": {"unresolvedFailures": [], "openWorkOrders": []}
}
```

교체 기록은 `ops.maintenance_log`에 한 행 추가될 뿐이다. 고장의 `isResolved`는 resolvedBy 링크가 새 교체 기록을 찾아서 자동으로 바뀐다.

**④ 관리자가 재가동 → 200, READY → RUNNING**

```json
// POST /actions/restartMachine  (X-User-Id: mgr1)
{"machineId": 17}

// 200
{
  "actionId": 104, "action": "restartMachine", "result": "ALLOWED", "at": "2016-01-01T06:00:00",
  "actor": {"userId": "mgr1", "role": "MANAGER"},
  "target": {"type": "Machine", "id": 17},
  "created": [],
  "changes": [
    {"type": "Machine", "id": 17, "field": "lastRestartAt", "before": null, "after": "2016-01-01T06:00:00"},
    {"type": "Machine", "id": 17, "field": "lastRestartBy", "before": null, "after": "mgr1"},
    {"type": "Machine", "id": 17, "field": "lastRestartWorkOrderId", "before": null, "after": 1},
    {"type": "Machine", "id": 17, "field": "status", "before": "READY", "after": "RUNNING"}
  ],
  "remaining": {}
}
```

### 예시: 권한 거부 (데모 2번 첫 장면)

```json
// POST /actions/restartMachine  (X-User-Id: fw1)
{"machineId": 17}

// 403
{
  "result": "DENIED", "stage": "PERMISSION", "reasonCode": "ROLE_NOT_ALLOWED",
  "message": "이 역할은 이 액션을 실행할 수 없습니다",
  "violations": [{"code": "ROLE_NOT_ALLOWED", "detail": {"role": "FIELD_WORKER", "allowedRoles": ["MANAGER"]}}],
  "actionId": 100
}
```

## 4. 감사 로그 API

```
GET /audit?targetType=Machine&targetId=17
```

```json
{
  "total": 5,
  "items": [
    {
      "actionId": 100, "action": "restartMachine", "result": "DENIED",
      "stage": "PERMISSION", "reasonCode": "ROLE_NOT_ALLOWED",
      "actor": {"userId": "fw1", "role": "FIELD_WORKER"},
      "target": {"type": "Machine", "id": 17},
      "input": {"machineId": 17},
      "response": {"result": "DENIED", "stage": "PERMISSION", "reasonCode": "ROLE_NOT_ALLOWED", "...": "..."},
      "at": "2016-01-01T06:00:00",
      "recordedAt": "2026-11-20T14:03:12+09:00"
    }
  ]
}
```

- `at`은 가상 시계 시각, `recordedAt`은 실제로 기록한 시각이다. `recordedAt`에만 시간대가 붙는다.
- `response`는 그 호출의 응답 본문이다(`actionId`는 뺀다). status처럼 저장하지 않는 값의 변화도 여기에 남는다.
- `target`은 대상을 찾기 전에 끝난 호출(401, 없는 액션, 입력 오류)이면 `null`이다.
- 필터: `targetType`, `targetId`, `actorId`, `action`, `result`. 결과는 `actionId` 순서다. 없는 필터나 틀린 값은 422 `INVALID_FILTER`
- `X-User-Id`가 없거나 없는 사용자면 401이다.
- 감사 로그는 추가만 된다. 수정, 삭제 API는 없다.
