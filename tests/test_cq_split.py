from collections import Counter
from pathlib import Path

import pytest
import yaml

from eval.split_questions import PILOT_DEV_IDS, assign_splits, main, render_splits


@pytest.fixture
def questions_yaml():
    return (Path(__file__).parents[1] / "eval" / "questions.yaml").read_text(encoding="utf-8")


def test_question_split_has_fixed_strata(questions_yaml):
    questions = yaml.safe_load(questions_yaml)
    split = assign_splits(questions)
    assert split == assign_splits(list(reversed(questions)))
    assert Counter(split.values()) == {"dev": 30, "test": 10}
    assert all(split[question_id] == "dev" for question_id in PILOT_DEV_IDS)

    test = [q for q in questions if split[q["id"]] == "test"]
    assert Counter(q["level"] for q in test) == {"L1": 2, "L2": 2, "L3": 3, "L4": 3}
    assert sum(q["level"] == "L4" and q["state"] == "initial" for q in test) == 1


def test_split_render_preserves_questions_and_comments(questions_yaml):
    questions = yaml.safe_load(questions_yaml)
    split = assign_splits(questions)
    rendered = render_splits(questions_yaml, split)
    parsed = yaml.safe_load(rendered)

    assert parsed == [{**q, "split": split[q["id"]]} for q in questions]
    original_lines = [
        line for line in questions_yaml.splitlines() if not line.startswith("  split:")
    ]
    rendered_lines = [line for line in rendered.splitlines() if not line.startswith("  split:")]
    assert rendered_lines == original_lines
    assert render_splits(rendered, split) == rendered


def test_split_render_rejects_conflicting_existing_assignment(questions_yaml):
    questions = yaml.safe_load(questions_yaml)
    split = assign_splits(questions)
    conflicting = questions_yaml.replace("  split: dev\n", "  split: test\n", 1)

    with pytest.raises(ValueError, match="기존 split이 고정 시드 결과와 다릅니다"):
        render_splits(conflicting, split)


def test_split_render_handles_aliases_and_multiline_values():
    source = """\
- id: CQ901
  level: &l1 L1
  state: initial
- id: CQ902
  level: *l1
  state: initial
- id: CQ903
  level: |-
    L1
  text: >-
    문항 원문
  state: initial
"""
    questions = yaml.safe_load(source)
    split = {"CQ901": "dev", "CQ902": "test", "CQ903": "dev"}

    assert yaml.safe_load(render_splits(source, split)) == [
        {**q, "split": split[q["id"]]} for q in questions
    ]


def test_split_write_preserves_crlf(questions_yaml, tmp_path, monkeypatch):
    path = tmp_path / "questions.yaml"
    original_lines = [
        line for line in questions_yaml.splitlines() if not line.startswith("  split:")
    ]
    path.write_bytes(("\r\n".join(original_lines) + "\r\n").encode("utf-8"))
    monkeypatch.setattr("sys.argv", ["split_questions", "--questions", str(path), "--write"])

    main()

    text = path.read_bytes().decode("utf-8")
    assert "\n" not in text.replace("\r\n", "")
    assert text.count("  split:") == 40
