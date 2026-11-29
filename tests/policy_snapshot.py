"""태그 스냅샷을 바꾼 조회 정책을 만든다. OpenMetadata에서 태그를 붙이거나 떼고 동기화한 것과 같다.

policies.yaml(규칙)은 그대로 두고 policy_tags.yaml(대상)만 바꾼다 (결정 22).
"""

from __future__ import annotations

import copy
from pathlib import Path
from typing import Any

import yaml

from app.policy.policy import Policy, check_policy, parse_policy

ONTOLOGY = Path(__file__).resolve().parents[1] / "ontology"


def _read(name: str) -> dict[str, Any]:
    return yaml.safe_load((ONTOLOGY / name).read_text(encoding="utf-8"))


def snapshot_tags() -> dict[str, Any]:
    """지금 커밋된 policy_tags.yaml의 tags. 고쳐 쓸 수 있게 복사본을 준다."""
    return copy.deepcopy(_read("policy_tags.yaml")["tags"])


def policy_with_tags(tags: dict[str, Any]) -> Policy:
    """tags를 스냅샷으로 쓴 정책. load_policy처럼 objects.yaml과 맞춰 본다."""
    policy = parse_policy(_read("policies.yaml"), {"tags": tags})
    check_policy(policy, _read("objects.yaml"))
    return policy
