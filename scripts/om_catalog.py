"""OpenMetadata의 pdm 테이블에 설명, 소유자, 용어집 용어를 붙인다 (#23).

    uv run python scripts/om_catalog.py    # make om-ingest가 수집 다음에 부른다

설명은 ontology/objects.yaml(객체가 보는 테이블과 컬럼)과
infra/openmetadata/catalog.yaml(나머지 테이블)에서, 소유자는 catalog.yaml의 스키마별 팀이다.
용어집 PdM에는 객체 타입마다 용어를 하나 두고(설명은 objects.yaml), source 테이블에 붙인다.
팀과 용어가 없으면 만든다. 여러 번 실행해도 된다.
"""

import sys
from pathlib import Path

import yaml
from om_ingest import admin_token, call
from sync_policy_tags import DATABASE

ROOT = Path(__file__).resolve().parent.parent
OBJECTS = ROOT / "ontology" / "objects.yaml"
CATALOG = ROOT / "infra" / "openmetadata" / "catalog.yaml"
GLOSSARY = "PdM"


def terms() -> dict[str, dict]:
    """용어(객체 타입 이름) → {"description": 설명, "table": source 테이블}."""
    objects = yaml.safe_load(OBJECTS.read_text(encoding="utf-8"))
    return {
        name: {"description": obj["description"].strip(), "table": obj["source"]}
        for name, obj in objects.items()
    }


def descriptions() -> dict[str, dict]:
    """테이블 이름 → {"description": 설명, "columns": {컬럼: 설명}}."""
    found: dict[str, dict] = {}

    def add(table: str, text: str, fields: dict) -> None:
        cols = {f["column"]: f["description"] for f in fields.values() if f.get("description")}
        found[table] = {"description": text.strip(), "columns": cols}

    for obj in yaml.safe_load(OBJECTS.read_text(encoding="utf-8")).values():
        add(obj["source"], obj["description"], obj.get("properties") or {})
        for ts in (obj.get("timeseries") or {}).values():
            add(ts["source"], ts["description"], ts["fields"])
    catalog = yaml.safe_load(CATALOG.read_text(encoding="utf-8"))
    for table, text in catalog["tables"].items():
        add(table, text, {})
    return found


def main() -> None:
    token = admin_token()
    catalog = yaml.safe_load(CATALOG.read_text(encoding="utf-8"))
    teams = {}
    for name in sorted(set(catalog["owners"].values())):
        team = call("/teams", token, {"name": name, "teamType": "Group"}, method="PUT")
        teams[name] = {"id": team["id"], "type": "team"}

    body = {
        "name": GLOSSARY,
        "description": "PdM 온톨로지의 객체 타입. 정의는 ontology/objects.yaml",
    }
    call("/glossaries", token, body, method="PUT")
    term_of = {}  # 테이블 → 용어 FQN
    for name, term in terms().items():
        body = {"glossary": GLOSSARY, "name": name, "description": term["description"]}
        created = call("/glossaryTerms", token, body, method="PUT")
        term_of[term["table"]] = created["fullyQualifiedName"]

    query = f"database={DATABASE}&fields=owners,tags,columns&limit=1000"
    tables = {
        t["fullyQualifiedName"].removeprefix(DATABASE + "."): t
        for t in call(f"/tables?{query}", token)["data"]
    }
    wanted = descriptions()
    missing = sorted(set(tables) - set(wanted))
    if missing:
        sys.exit(f"설명이 없는 테이블: {missing}. catalog.yaml에 적는다")

    for name, t in sorted(tables.items()):
        want = wanted[name]
        owner = teams[catalog["owners"][name.split(".")[0]]]
        ops = []
        if t.get("description") != want["description"]:
            ops.append({"op": "add", "path": "/description", "value": want["description"]})
        if [o["id"] for o in t.get("owners") or []] != [owner["id"]]:
            ops.append({"op": "add", "path": "/owners", "value": [owner]})
        fqn = term_of.get(name)
        if fqn and fqn not in [x["tagFQN"] for x in t.get("tags") or []]:
            label = {
                "tagFQN": fqn,
                "source": "Glossary",
                "labelType": "Manual",
                "state": "Confirmed",
            }
            ops.append({"op": "add", "path": "/tags", "value": (t.get("tags") or []) + [label]})
        for i, col in enumerate(t["columns"]):
            text = want["columns"].get(col["name"])
            if text and col.get("description") != text:
                ops.append({"op": "add", "path": f"/columns/{i}/description", "value": text})
        if ops:
            call(f"/tables/{t['id']}", token, ops, method="PATCH")
        print(f"{name}: {len(ops)}곳 갱신" if ops else f"{name}: 그대로")


if __name__ == "__main__":
    main()
