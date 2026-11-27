"""进程实例 ID 的稳定性与唯一性（Batch 03-A）。"""

from __future__ import annotations

import re

from app.agent import instance


def test_instance_id_is_stable_within_process() -> None:
    first = instance.get_instance_id()
    second = instance.get_instance_id()
    assert first == second
    assert re.fullmatch(r"tf-[0-9a-f]{32}", first)


def test_new_instance_id_is_unique_each_call() -> None:
    ids = {instance.new_instance_id() for _ in range(50)}
    assert len(ids) == 50
    assert all(re.fullmatch(r"tf-[0-9a-f]{32}", item) for item in ids)
    assert instance.get_instance_id() not in ids


def test_instance_id_can_be_initialised(monkeypatch) -> None:
    monkeypatch.setattr(instance, "_INSTANCE_ID", None)
    generated = instance.get_instance_id()
    assert re.fullmatch(r"tf-[0-9a-f]{32}", generated)
    assert instance.get_instance_id() == generated
