"""Persist group questions and resume the native ask-user interaction owner."""

import copy
import hashlib
import json
import logging
import time
from weakref import WeakValueDictionary

from openjiuwen.agent_teams.context import set_session_id, reset_session_id
from openjiuwen.agent_teams.team_workspace.frontmatter import atomic_write
from openjiuwen.core.session.interaction.interactive_input import InteractiveInput

from jiuwenswarm.agents.harness.common.rails.ask_user_contract import build_ask_user_interactive_input
from jiuwenswarm.agents.harness.common.rails.interrupt.permission_options import (
    ALLOW_ONCE,
    ALWAYS_ALLOW,
    REJECT,
    SESSION_ALLOW,
    normalize_option_value,
    resolve_permission_action,
)
from jiuwenswarm.enterprise import is_enterprise
from jiuwenswarm.server.runtime.group_service import GroupError, group_lock, group_path, read_group
from jiuwenswarm.server.runtime.session import lifecycle

logger = logging.getLogger(__name__)
_targets = WeakValueDictionary()
ORGANIZATION_RESUME_KEY = "_swarm_group_message_id"
PERMISSION_QUESTION_SOURCES = frozenset({"permission_interrupt", "confirm_interrupt"})


def register_question_target(group_id: str, session_id: str, member_name: str, agent) -> str:
    key = hashlib.sha256(json.dumps([group_id, session_id, member_name]).encode()).hexdigest()
    _targets[key] = agent
    return key


class GroupQuestions:
    def __init__(self, group_id: str):
        self.group_id = group_id
        self.path = group_path(group_id).with_name("questions.json")

    def read(self) -> dict:
        if not self.path.is_file():
            return {}
        try:
            records = json.loads(self.path.read_text(encoding="utf-8"))
        except (ValueError, OSError) as exc:
            raise GroupError("GROUP_CORRUPT", "invalid group questions") from exc
        if not isinstance(records, dict):
            raise GroupError("GROUP_CORRUPT", "invalid group questions")
        return records

    def save(self, records: dict) -> None:
        with lifecycle.resource_lock("session", self.group_id):
            lifecycle.guard(self.group_id)
            group = read_group(self.group_id)
            if group is None or group["status"] == "deleting":
                raise GroupError("GROUP_BUSY", "group is unavailable")
            atomic_write(self.path, json.dumps(records, ensure_ascii=False))

    def pending(self, member_name: str | None = None) -> list[dict]:
        from jiuwenswarm.server.runtime.group_execution import GroupExecutions, TERMINAL

        executions = GroupExecutions(self.group_id).read()
        result = []
        for record in self.read().values():
            if record["status"] != "pending":
                continue
            if record["target"] not in _targets:
                continue
            if record.get("source") == "colleague_permission":
                target = _targets.get(record["target"])
                if target is None or not target.is_swarmchat_approval_pending(record["native_request_id"]):
                    continue
            if member_name is not None and record["member_name"] != member_name:
                continue
            execution_id = record.get("execution_id")
            if execution_id and executions.get(execution_id, {}).get("status") in TERMINAL:
                continue
            result.append(self.public(record))
        return result

    @staticmethod
    def public(record: dict) -> dict:
        fields = ("request_id", "questions", "source", "member_name", "execution_id", "created_at")
        result = {key: copy.deepcopy(record[key]) for key in fields}
        for optional_key in ("interrupt_id", "kind"):
            if optional_key in record:
                result[optional_key] = copy.deepcopy(record[optional_key])
        return result

    async def publish(self, payload: dict) -> None:
        from jiuwenswarm.server.gateway_push.transport import WebSocketGatewayPushTransport

        group = read_group(self.group_id)
        if group is None or group["status"] == "deleting":
            return
        try:
            await WebSocketGatewayPushTransport().send_push({
                "request_id": payload["request_id"], "session_id": self.group_id,
                "channel_id": group["channel_id"], "is_complete": False,
                "payload": {**payload, "group_id": self.group_id, "session_id": self.group_id},
            })
        except Exception:
            logger.warning("Group question push failed group=%s", self.group_id, exc_info=True)

    async def ask(self, payload: dict, target: str, member_name: str, execution_id: str | None,
                  *, client_message_id: str | None = None, source: str = "ask_user_interrupt",
                  target_session_id: str | None = None) -> None:
        native_id = payload["request_id"]
        request_id = hashlib.sha256(json.dumps([self.group_id, target, execution_id, native_id]).encode()).hexdigest()
        async with group_lock(self.group_id):
            records = self.read()
            previous = records.get(request_id)
            if previous is not None and previous["status"] == "answered":
                return
            record = {
                "request_id": request_id, "native_request_id": native_id,
                "questions": payload["questions"], "source": source,
                "target": target, "member_name": member_name, "execution_id": execution_id,
                "created_at": previous["created_at"] if previous else time.time(), "status": "pending",
            }
            for optional_key in ("interrupt_id", "kind"):
                if optional_key in payload:
                    record[optional_key] = copy.deepcopy(payload[optional_key])
            if client_message_id is not None:
                record["client_message_id"] = client_message_id
            if target_session_id is not None:
                record["target_session_id"] = target_session_id
            records[request_id] = record
            self.save(records)
        await self.publish({"event_type": "chat.ask_user_question", **self.public(record)})

    @staticmethod
    def _build_permission_interactive_input(record: dict, answers: list) -> InteractiveInput:
        choices = []
        for answer in answers:
            choices.extend(answer.get("selected_options", []))
        if len(choices) != 1:
            raise GroupError("BAD_REQUEST", "choose one permission decision")
        chosen = choices[0]
        normalized_choice = normalize_option_value(chosen)
        offered_options = record["questions"][0].get("options") or []
        if offered_options:
            allowed_values = set()
            for option in offered_options:
                for candidate in (option.get("value"), option.get("label")):
                    if candidate:
                        allowed_values.add(normalize_option_value(candidate))
            if normalized_choice not in allowed_values:
                raise GroupError("BAD_REQUEST", "choose one permission decision")
        action = resolve_permission_action(chosen)
        if action is None:
            raise GroupError("BAD_REQUEST", "choose one permission decision")
        custom_input = ""
        for answer in answers:
            raw_input = answer.get("custom_input")
            if raw_input:
                custom_input = str(raw_input).strip()
                break
        if action == ALLOW_ONCE:
            confirm_payload = {"approved": True, "auto_confirm": False, "feedback": ""}
        elif action == SESSION_ALLOW:
            confirm_payload = {
                "approved": True,
                "auto_confirm": True,
                "persist_allow": False,
                "feedback": "",
            }
        elif action == ALWAYS_ALLOW:
            confirm_payload = {
                "approved": True,
                "auto_confirm": True,
                "persist_allow": not is_enterprise(),
                "feedback": "",
            }
        elif action == REJECT:
            confirm_payload = {
                "approved": False,
                "auto_confirm": False,
                "feedback": custom_input or "User rejected the tool call.",
            }
        else:
            raise GroupError("BAD_REQUEST", "choose one permission decision")
        query = InteractiveInput()
        query.update(record["native_request_id"], confirm_payload)
        return query

    async def _resume_native_owner(self, request_id: str, record: dict, answers: list, target, query) -> None:
        from jiuwenswarm.server.runtime.group_execution import GroupExecutions

        execution_id = record.get("execution_id")
        execution = GroupExecutions(self.group_id).get(execution_id) if execution_id else {}
        session_id = record.get("target_session_id") or execution.get("team_session_id") or self.group_id
        # The resumed proxy can call run_team immediately; activation must
        # see the accepted answers before the native runtime is woken.
        async with group_lock(self.group_id):
            records = self.read()
            records[request_id].update(status="answered", answers=answers)
            self.save(records)
        token = set_session_id(session_id)
        try:
            await target.send(query)
        except BaseException:
            async with group_lock(self.group_id):
                records = self.read()
                records[request_id] = record
                self.save(records)
            raise
        finally:
            reset_session_id(token)

    async def answer(self, request_id: str, answers: list) -> dict:
        if not isinstance(request_id, str) or not request_id.strip():
            raise GroupError("BAD_REQUEST", "request_id is required")
        if not isinstance(answers, list) or not answers:
            raise GroupError("BAD_REQUEST", "answers must be a nonempty array")
        for answer in answers:
            if not isinstance(answer, dict):
                raise GroupError("BAD_REQUEST", "answers must contain objects")
            options = answer.get("selected_options", [])
            if not isinstance(options, list) or any(not isinstance(value, str) for value in options):
                raise GroupError("BAD_REQUEST", "selected_options must contain text")
            if not isinstance(answer.get("custom_input", ""), str):
                raise GroupError("BAD_REQUEST", "custom_input must be text")
        lock_id = hashlib.sha256(json.dumps([self.group_id, request_id]).encode()).hexdigest()
        async with group_lock(f"question-{lock_id}"):
            record = self.read().get(request_id)
            if record is None:
                raise GroupError("NOT_FOUND", "question not found")
            if record["status"] == "answered":
                if record["answers"] != answers:
                    raise GroupError("CONFLICT", "question already has another answer")
                return {"request_id": request_id, "accepted": True}
            target = _targets.get(record["target"])
            if target is None:
                raise GroupError("NOT_RUNNING", "question owner is no longer running")
            if not any(item["request_id"] == request_id for item in self.pending()):
                raise GroupError("CONFLICT", "question execution has ended")
            question_texts = {item["question"] for item in record["questions"]}
            for answer in answers:
                if answer.get("question") not in question_texts:
                    raise GroupError("BAD_REQUEST", "answer does not match a pending question")
            if record.get("source") == "colleague_permission":
                choices = [choice for answer in answers for choice in answer.get("selected_options", [])]
                labels = [option["label"] for option in record["questions"][0]["options"]]
                if len(choices) != 1 or choices[0] not in labels:
                    raise GroupError("BAD_REQUEST", "choose one permission decision")
                selected = next(option for option in record["questions"][0]["options"] if option["label"] == choices[0])
                tool_call_id = selected.get("tool_call_id")
                decision = "approve" if tool_call_id is not None else "reject"
                await target.answer_swarmchat_approval(
                    self.group_id, record["native_request_id"], decision, tool_call_id=tool_call_id,
                )
                record.update(status="answered", answers=copy.deepcopy(answers))
                records = self.read()
                records[request_id] = record
                self.save(records)
            elif record.get("source") in PERMISSION_QUESTION_SOURCES:
                query = self._build_permission_interactive_input(record, answers)
                await self._resume_native_owner(request_id, record, answers, target, query)
            else:
                native_id = record["native_request_id"]
                query = build_ask_user_interactive_input(native_id, answers)
                if record.get("client_message_id") and record.get("execution_id") is None:
                    # A routing guard, not authority: the receiver must still
                    # verify the persisted question. Missing storage cannot turn
                    # a known organization answer into an ordinary team request.
                    query.user_inputs[native_id][ORGANIZATION_RESUME_KEY] = record["client_message_id"]
                if not query.user_inputs[native_id]["answers"]:
                    raise GroupError("BAD_REQUEST", "answer must contain nonempty text")
                await self._resume_native_owner(request_id, record, answers, target, query)
        await self.publish({"event_type": "chat.ask_user_answer", "request_id": request_id})
        return {"request_id": request_id, "accepted": True}

    async def cancel_for_member(self, member_name: str) -> list[str]:
        """Cancel pending questions owned by a removed member and collapse their UI cards."""
        cancelled: list[str] = []
        async with group_lock(self.group_id):
            records = self.read()
            for request_id, record in records.items():
                if record.get("status") == "pending" and record.get("member_name") == member_name:
                    record["status"] = "cancelled"
                    cancelled.append(request_id)
            if cancelled:
                self.save(records)
        for request_id in cancelled:
            await self.publish({"event_type": "chat.ask_user_answer", "request_id": request_id})
        return cancelled
