"""Локальный mock: только подготовленные ответы, без LLM, сети и секретов."""
from copy import deepcopy
import time
from typing import Any, Mapping

from pelmeni.tool import ToolContext, ToolResult


class MockAdviseBookingTool:
    def __init__(self, *, response: Any = None, delay: float = 0):
        self.response = deepcopy(response)
        self.delay = delay
        self.calls = 0

    def execute(self, request: Mapping[str, Any], context: ToolContext) -> ToolResult:
        self.calls += 1
        if self.delay:
            time.sleep(self.delay)
        if self.response is not None:
            return ToolResult(deepcopy(self.response))
        state = request["state"]
        responses = {
            "CANCELLED": ("check_rebooking_need", "Бронь отменена. Уточните, нужна ли новая встреча.", 0.9),
            "COMPLETED": ("close_review", "Срок бронирования закончился. Разбор можно завершить.", 1),
        }
        action, reason, confidence = responses[state]
        return ToolResult({"action": action, "reason": reason,
                           "evidence": [{"field": "state", "value": state}],
                           "confidence": confidence})
