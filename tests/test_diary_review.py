import json

import pytest

from generated import common_pb2 as common, record_processor_pb2 as pb
from mirror_core.errors import ContentInvalidError, LlmTimeoutError
from services.diary_review import run_diary_review
from services.record_processor import RecordProcessorServicer


class Context:
    def is_active(self):
        return True

    def time_remaining(self):
        return 180


class Model:
    def __init__(self, value, finish="stop"):
        self.value, self.finish = value, finish
        self.closed = False

    def answer_stream(self, messages, **options):
        self.prompt = messages[0]["content"]
        self.options = options
        try:
            yield "thinking", "this text never becomes part of the draft"
            yield "content", json.dumps(self.value, ensure_ascii=False)
            yield "finish", self.finish
        finally:
            self.closed = True


def review(model, **kwargs):
    return run_diary_review(RecordProcessorServicer(), model, pb.ClassifyRequest(**kwargs), Context())


def test_core_keeps_punctuation_and_excludes_ancillary_context():
    model = Model({"items": [{"text": "今天试了相机，太重没买。", "title": "试相机"},
                             {"text": "晚上整理书单。", "title": "整理书单"}]})
    result = review(model, content="今天试了相机，太重没买。\n晚上整理书单。", review_phase="core",
                    reference_date="2026-12-02",
                    open_todos=[pb.TodoHint(todo_id=9, title="不要发送的待办")])
    assert [item.content for item in result.items] == ["今天试了相机，太重没买。", "晚上整理书单。"]
    assert "不要发送的待办" not in model.prompt
    assert result.review_phase == "core"
    assert result.items[0].time_substitutions[0].original == "今天"
    assert model.options["timeout"].read == 30 and model.options["max_retries"] == 0
    assert "thinking_budget" not in model.options


@pytest.mark.parametrize("finish", ["length", "unknown"])
def test_core_does_not_accept_incomplete_generation(finish):
    model = Model({"items": [{"text": "试相机。"}]}, finish=finish)
    with pytest.raises(ContentInvalidError):
        review(model, content="试相机。", review_phase="core")
    assert model.closed


def test_core_refuses_missing_punctuation_or_facts():
    with pytest.raises(ContentInvalidError):
        review(Model({"items": [{"text": "试过相机"}]}), content="试过相机，没买。", review_phase="core")


def test_review_prompts_require_uppercase_mood_enum_or_empty_array():
    model = Model({"items": [{"text": "试相机。"}]})
    review(model, content="试相机。", review_phase="core")
    assert "HAPPY" in model.prompt and "空数组" in model.prompt
    assert "修了一个bug" in model.prompt
    locked = Model({"items": [{"segment_id": 1}]})
    review(locked, review_phase="locked_core", prepared_segments=["试相机。"])
    assert "HAPPY" in locked.prompt and "空数组" in locked.prompt
    assert "修了一个bug" in locked.prompt and "embedding_enabled" in locked.prompt


def test_locked_core_keeps_the_model_indexing_decision():
    model = Model({"items": [{"segment_id": 1, "title": "修登录空指针",
                              "embedding_enabled": False, "embedding_reason": "只有笼统 bug 描述"}]})
    result = review(model, review_phase="locked_core", prepared_segments=["修了一个bug，登录接口空指针，已修复。"])
    assert result.items[0].embedding_enabled is False
    assert result.items[0].embedding_reason == "只有笼统 bug 描述"


def test_core_keeps_known_moods_and_drops_values_outside_the_enum():
    model = Model({"items": [{"text": "试相机。", "moods": ["HAPPY", "开心"]}]})
    result = review(model, content="试相机。", review_phase="core")
    assert list(result.items[0].moods) == [common.MoodType.HAPPY]


def test_locked_core_reanalyzes_two_user_segments_without_rewriting_them():
    parts = ["今天试了相机。", "午饭吃晚了。\n因此多练了一会琴。"]
    model = Model({"items": [{"segment_id": 1, "title": "试相机"},
                             {"segment_id": 2, "title": "饭前多练了琴", "text": "擅自改写"}]})
    result = review(model, review_phase="locked_core", prepared_segments=parts)
    assert result.review_phase == "locked_core"
    assert [item.content for item in result.items] == parts
    assert [item.title for item in result.items] == ["试相机", "饭前多练了琴"]
    assert "用户已确认片段边界" in model.prompt


@pytest.mark.parametrize("ids", [[1], [1, 2, 3], [1, 1], [2, 1], [True, 2]])
def test_locked_core_rejects_missing_extra_duplicate_or_reordered_analysis(ids):
    model = Model({"items": [{"segment_id": segment_id} for segment_id in ids]})
    with pytest.raises(ContentInvalidError, match="片段编号"):
        review(model, review_phase="locked_core", prepared_segments=["试相机。", "练琴。\n弹完了。"])


def test_suggestions_only_returns_known_links_and_exact_axes():
    model = Model({"items": [{"refers_to_todo": {"todo_id": 999, "suggested_status": "COMPLETED"}},
                             {"refers_to_todo": {"todo_id": 9, "suggested_status": "COMPLETED"}}],
                   "growth_suggestions": [{"dimension_id": "practice", "points": 1, "reason": "有练习"}]})
    request = dict(review_phase="suggestions", prepared_segments=["试相机。", "练完一首曲子。"],
                   open_todos=[pb.TodoHint(todo_id=9, title="练曲子")],
                   growth_context=common.GrowthContext(axes=[common.GrowthAxis(id="practice")]))
    result = review(model, **request)
    assert result.review_phase == "suggestions"
    assert not result.items[0].HasField("refers_to_todo")
    assert result.items[1].refers_to_todo.todo_id == 9
    assert not result.items[1].content
    assert result.growth_suggestions[0].points == 1
    with pytest.raises(ContentInvalidError):
        review(Model({"items": [{}, {}]}), **request)


def test_client_cancellation_closes_stream():
    class Cancelled(Context):
        def __init__(self):
            self.calls = 0
        def is_active(self):
            self.calls += 1
            return self.calls == 1
    model = Model({})
    with pytest.raises(LlmTimeoutError):
        run_diary_review(RecordProcessorServicer(), model, pb.ClassifyRequest(
            review_phase="core", content="测试日记。"), Cancelled())
    assert model.closed


def test_core_aligns_model_text_after_removing_diary_image():
    model = Model({"items": [{"text": "看到了晚霞。"}, {"text": "到家修了台灯。"}]})
    raw = "看到了晚霞。\n![图片说明](vault:42)\n到家修了台灯。"
    result = review(model, content=raw, review_phase="core")

    assert [item.content for item in result.items] == ["看到了晚霞。", "到家修了台灯。"]
    assert "图片说明" not in model.prompt
    assert "vault:42" not in model.prompt


@pytest.mark.parametrize("phase", ["", "core"])
def test_image_only_record_does_not_construct_or_call_a_model(monkeypatch, phase):
    def unexpected_model(**kwargs):
        pytest.fail("图片标记不构成可分析的日记正文")

    monkeypatch.setattr("services.record_processor.create_llm", unexpected_model)
    result = RecordProcessorServicer().Classify(pb.ClassifyRequest(
        content="![图片说明](vault:42)\n![](vault:9223372036854775807)",
        processing_authorized=True, review_phase=phase,
    ), Context())

    assert result.skip
    assert not result.items
    assert result.review_phase == phase


def test_locked_core_keeps_user_boundaries_with_image_free_text():
    model = Model({"items": [{"segment_id": 1}, {"segment_id": 2}]})
    result = review(model, review_phase="locked_core", prepared_segments=[
        "看到了晚霞。![图片说明](vault:42)", "到家修了台灯。"
    ])

    assert [item.content for item in result.items] == ["看到了晚霞。", "到家修了台灯。"]
    assert "图片说明" not in model.prompt
    assert "vault:42" not in model.prompt


def test_suggestions_omit_diary_images_in_segments_and_linked_excerpts():
    model = Model({"items": [{"refers_to_todo": {"todo_id": 9, "suggested_status": "COMPLETED"}}]})
    result = review(model, review_phase="suggestions",
        prepared_segments=["看完展。![照片说明](vault:42)"],
        open_todos=[pb.TodoHint(todo_id=9, title="看展", source_excerpt="留有计划。![补充说明](vault:43)")])

    assert result.items[0].refers_to_todo.todo_id == 9
    assert "看完展。" in model.prompt and "留有计划。" in model.prompt
    assert "vault:" not in model.prompt
    assert "照片说明" not in model.prompt and "补充说明" not in model.prompt
