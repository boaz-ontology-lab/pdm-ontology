"""고정 시드로 CQ 질문셋을 나눈다. 검토 후 --write로 split 필드를 기록한다."""

from __future__ import annotations

import argparse
from collections import defaultdict
from pathlib import Path
from random import Random
from stat import S_IMODE
from tempfile import TemporaryDirectory
from typing import Any

import yaml

SEED = 20
QUESTIONS_PATH = Path(__file__).with_name("questions.yaml")
QUESTIONS_PER_LEVEL = 10
TEST_COUNTS = {"L1": 2, "L2": 2, "L3": 3, "L4": 3}
PILOT_DEV_IDS = frozenset({"CQ001", "CQ011", "CQ021", "CQ037"})


def assign_splits(questions: list[dict[str, Any]]) -> dict[str, str]:
    """문항 ID 순서와 고정 시드로 레벨별 test를 뽑는다."""
    fields = ("id", "level", "state")
    by_level: dict[str, list[dict[str, Any]]] = defaultdict(list)
    ids: set[str] = set()
    if not isinstance(questions, list):
        raise ValueError("질문셋은 YAML 목록이어야 합니다")
    for question in questions:
        if not isinstance(question, dict) or any(
            not isinstance(question.get(field), str) or not question[field].strip()
            for field in fields
        ):
            raise ValueError("각 문항에는 비어 있지 않은 id, level, state가 필요합니다")
        question_id = question["id"]
        if question_id in ids:
            raise ValueError(f"중복 문항 ID: {question_id}")
        ids.add(question_id)
        by_level[question["level"]].append(question)
    if {level: len(rows) for level, rows in by_level.items()} != dict.fromkeys(
        TEST_COUNTS, QUESTIONS_PER_LEVEL
    ):
        raise ValueError("L1~L4에 각각 10문항이 있어야 합니다")
    if not PILOT_DEV_IDS <= ids:
        raise ValueError("예비 실행 문항 4개가 모두 필요합니다")

    rng = Random(SEED)
    test = set()
    for level, count in TEST_COUNTS.items():
        eligible = sorted(
            (q for q in by_level[level] if q["id"] not in PILOT_DEV_IDS),
            key=lambda q: q["id"],
        )
        if level == "L4":
            initial = [q["id"] for q in eligible if q["state"] == "initial"]
            after_action = [q["id"] for q in eligible if q["state"] != "initial"]
            if not initial or len(after_action) < count - 1:
                raise ValueError("L4 test에는 초기 상태 1문항과 액션 이후 2문항이 필요합니다")
            test.update(rng.sample(initial, 1))
            test.update(rng.sample(after_action, count - 1))
        else:
            test.update(rng.sample([q["id"] for q in eligible], count))
    return {question_id: "test" if question_id in test else "dev" for question_id in sorted(ids)}


def render_splits(source: str, assignments: dict[str, str]) -> str:
    """YAML의 주석과 기존 문장을 보존하면서 split 필드만 삽입한다."""
    root = yaml.compose(source, Loader=yaml.SafeLoader)
    lines = source.splitlines(keepends=True)
    for item in reversed(root.value):
        if item.flow_style:
            raise ValueError("문항은 줄마다 키를 적는 블록 매핑 형식이어야 합니다")
        values = {key.value: value for key, value in item.value}
        if not {"id", "level", "state"} <= values.keys():
            raise ValueError("각 문항에 id, level, state를 직접 적어야 합니다")
        question_id = values["id"].value
        split = assignments[question_id]
        if "split" in values:
            if values["split"].value != split:
                raise ValueError(f"{question_id}: 기존 split이 고정 시드 결과와 다릅니다")
            continue
        # 세 번째 키 앞에 넣으면 별칭이나 여러 줄 값의 범위를 건드리지 않는다.
        next_key, _ = item.value[2]
        anchor = next_key.start_mark
        indent = " " * anchor.column
        newline = "\r\n" if lines[anchor.line - 1].endswith("\r\n") else "\n"
        lines.insert(anchor.line, f"{indent}split: {split}{newline}")
    return "".join(lines)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--questions", type=Path, default=QUESTIONS_PATH)
    parser.add_argument("--write", action="store_true", help="분리 결과를 질문셋에 기록")
    args = parser.parse_args()

    try:
        source = args.questions.read_bytes().decode("utf-8")
        questions = yaml.safe_load(source)
        assignments = assign_splits(questions)
        updated = render_splits(source, assignments)
        expected = [{**question, "split": assignments[question["id"]]} for question in questions]
        if yaml.safe_load(updated) != expected:
            raise ValueError("split 필드 외의 질문셋 내용이 달라졌습니다")
        if args.write and source != updated:
            with TemporaryDirectory(dir=args.questions.parent) as directory:
                temporary = Path(directory) / args.questions.name
                temporary.write_bytes(updated.encode("utf-8"))
                temporary.chmod(S_IMODE(args.questions.stat().st_mode))
                temporary.replace(args.questions)
    except (OSError, ValueError, yaml.YAMLError) as error:
        parser.error(str(error))

    test_count = sum(split == "test" for split in assignments.values())
    print(f"시드 {SEED} · dev {len(assignments) - test_count}개 · test {test_count}개")
    for level, count in TEST_COUNTS.items():
        print(f"{level}: dev {QUESTIONS_PER_LEVEL - count}개, test {count}개")
    if not args.write:
        print("검토 후 --write를 사용하면 배정을 기록합니다.")


if __name__ == "__main__":
    main()
