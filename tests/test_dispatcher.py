import unittest
from uuid import uuid4

from pelmeni.dispatcher import Dispatcher, ToolError
from pelmeni.registry import Registry
from pelmeni.tool import ToolContext, ToolResult


class FakeUoW:
    def __enter__(self): return self

    def __exit__(self, exc_type, exc, tb): pass

    def commit(self): pass

    def rollback(self): pass


class FakeTool:
    def __init__(self, result=None, error=None, crash=None):
        self.result = result
        self.error = error
        self.crash = crash
        self.calls = 0

    def execute(self, request, context):
        self.calls += 1
        if self.crash is not None:
            raise self.crash
        if self.error is not None:
            raise self.error
        return self.result


class RecordingIdempotency:
    """Минимальный in-memory store для тестов."""

    def __init__(self):
        self.records = {}

    class Record:
        def __init__(self, fingerprint):
            self.state = "NEW"
            self.fingerprint = fingerprint
            self.result_data = None

    def begin(self, *, scope, key, request_fingerprint):
        rec = self.records.get((scope, key))
        if rec is None:
            rec = self.Record(request_fingerprint)
            self.records[(scope, key)] = rec
            return rec
        if rec.fingerprint != request_fingerprint:
            rec.state = "REUSED"
        elif rec.state == "NEW":
            rec.state = "IN_PROGRESS"
        return rec

    def complete(self, record, result_data):
        record.state = "DONE"
        record.result_data = result_data

    def fail(self, record):
        record.state = "FAILED"


class DispatcherTests(unittest.TestCase):
    def setUp(self):
        self.registry = Registry()
        self.idem = RecordingIdempotency()
        self.dispatcher = Dispatcher(
            registry=self.registry,
            uow_factory=FakeUoW,
            idempotency=self.idem,
        )
        self.context = ToolContext(uuid4(), False, uuid4())

    def test_selects_tool_by_name_and_returns_data(self):
        """Обычный путь: Dispatcher берет Tool из Registry и возвращает его результат."""
        tool = FakeTool(result=ToolResult(data={"id": "1"}))
        self.registry.register("create_booking", tool)
        out = self.dispatcher.dispatch("create_booking", {"topic": "x"}, self.context)

        self.assertEqual(out.data, {"id": "1"})
        self.assertEqual(tool.calls, 1)

    def test_error_mapping_to_tool_error(self):
        """Параметризованная проверка обработки ошибок в Dispatcher.
        Проверяем, что падение Tool с любым исключением превращается
        в ToolError с кодом INTERNAL_ERROR, а доменные ошибки пробрасываются.
        """
        cases = [
            (ToolError("INVALID_STATE", "err"), "INVALID_STATE"),
            (RuntimeError("crash"), "INTERNAL_ERROR"),
            (ValueError("bad value"), "INTERNAL_ERROR"),
        ]

        for exception, expected_code in cases:
            with self.subTest(exception=exception):
                self.registry = Registry()
                self.dispatcher = Dispatcher(self.registry, FakeUoW)

                class CrashingTool:
                    def execute(self, req, ctx): raise exception

                self.registry.register("test_op", CrashingTool())

                with self.assertRaises(ToolError) as caught:
                    self.dispatcher.dispatch("test_op", {}, self.context)

                self.assertEqual(caught.exception.code, expected_code)
                self.assertEqual(caught.exception.correlation_id, self.context.correlation_id)

    def test_unknown_operation_becomes_tool_error(self):
        """Неизвестная операция в Registry → ToolError UNKNOWN_OPERATION."""
        with self.assertRaises(ToolError) as caught:
            self.dispatcher.dispatch("missing", {}, self.context)
        self.assertEqual(caught.exception.code, "UNKNOWN_OPERATION")

    def test_idempotent_replay_returns_saved_result_without_second_call(self):
        """Идемпотентность: повтор с тем же ключом возвращает сохраненный результат."""
        tool = FakeTool(result=ToolResult(data={"id": "1"}))
        self.registry.register("create_booking", tool)

        first = self.dispatcher.dispatch("create_booking", {"topic": "x"}, self.context, idempotency_key="k")
        second = self.dispatcher.dispatch("create_booking", {"topic": "x"}, self.context, idempotency_key="k")

        self.assertEqual(first.data, second.data)
        self.assertTrue(second.replayed)
        self.assertEqual(tool.calls, 1)

    def test_idempotency_key_reused_with_different_params(self):
        """Идемпотентность: тот же ключ с другим телом → ошибка IDEMPOTENCY_KEY_REUSED."""
        self.registry.register("create_booking", FakeTool(result=ToolResult({})))
        self.dispatcher.dispatch("create_booking", {"topic": "x"}, self.context, idempotency_key="k")

        with self.assertRaises(ToolError) as caught:
            self.dispatcher.dispatch("create_booking", {"topic": "y"}, self.context, idempotency_key="k")
        self.assertEqual(caught.exception.code, "IDEMPOTENCY_KEY_REUSED")