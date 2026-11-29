"""最终 assistant Message 桥（Batch 04-A，冻结决策 D10）。

消息在图外成功终态事务内写入。持久化业务身份是由 Task 派生的确定性 UUID；
复用 messages 主键即可获得数据库级重复保护，无需新增 Migration。
无 Conversation 或 Conversation 已删除时不写消息；失败/取消路径不调用本桥。
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import datetime

from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.agent.state import TokenUsage as AgentTokenUsage
from app.models.execution_run import ExecutionRun
from app.models.message import Message
from app.models.task import Task
from app.repositories.conversation import ConversationRepository
from app.repositories.message import MessageRepository
from app.services.message import MAX_CONTENT_LENGTH, MessageService

FINAL_MESSAGE_NAMESPACE = uuid.uuid5(uuid.NAMESPACE_URL, "taskforge:final-assistant-message:v1")
FINAL_MESSAGE_SOURCE = "agent_final"


class FinalMessageConflictError(Exception):
    """同一 Task 已存在不一致消息；不得覆盖、追加或静默忽略。"""


@dataclass(frozen=True)
class FinalMessageResult:
    """一次最终消息桥调用结果；created 只对本次真正插入的消息为真。"""

    message: Message
    created: bool


def final_message_id(task_id: uuid.UUID) -> uuid.UUID:
    """由 Task 派生的确定性最终消息主键。

    一个 Task 只有一个终态 final_answer，因此主键就是冻结的业务身份；
    重试/恢复总会得到相同 UUID。
    """
    return uuid.uuid5(FINAL_MESSAGE_NAMESPACE, f"task:{task_id}")


def _matches_existing(
    message: Message,
    *,
    task: Task,
    expected_content: str,
) -> bool:
    """已有行必须同时满足角色、Task、用户、Conversation、类型与内容约束。"""
    return bool(
        message.task_id == task.id
        and message.user_id == task.user_id
        and message.role == "assistant"
        and message.conversation_id == task.conversation_id
        and message.content == expected_content
        and message.content_type == "markdown"
    )


class MessageBridge:
    def __init__(self, session: AsyncSession, user_id: uuid.UUID) -> None:
        self.session = session
        self.user_id = user_id
        self.messages = MessageRepository(session)

    async def create_final_message(
        self,
        *,
        task: Task,
        run: ExecutionRun,
        final_answer: str,
        created_at: datetime | None = None,
    ) -> FinalMessageResult | None:
        if task.conversation_id is None:
            return None

        # 先锁定仍然有效的 Conversation：软删除的会话不得被最终消息“恢复”。
        conversation = await ConversationRepository(self.session, task.user_id).get_by_id(
            task.conversation_id, for_update=True
        )
        if conversation is None:
            return None

        expected_content = final_answer[:MAX_CONTENT_LENGTH]
        expected_id = final_message_id(task.id)
        by_id = await self.messages.get_by_id(expected_id)
        if by_id is not None and not _matches_existing(
            by_id, task=task, expected_content=expected_content
        ):
            raise FinalMessageConflictError(
                "deterministic final message id is occupied by an inconsistent message"
            )

        existing = await self.messages.list_assistant_messages_for_task(
            task_id=task.id, user_id=task.user_id
        )
        if len(existing) > 1:
            raise FinalMessageConflictError("task has multiple assistant messages")
        if existing:
            message = existing[0]
            if not _matches_existing(message, task=task, expected_content=expected_content):
                raise FinalMessageConflictError(
                    "assistant message already exists with inconsistent identity or content"
                )
            return FinalMessageResult(message=message, created=False)

        # 走到这里说明没有 assistant 行；若确定性主键已被占用，前一步必已拒绝。
        if by_id is not None:  # pragma: no cover - 防御性分支，正常不可达
            raise FinalMessageConflictError("deterministic final message id already exists")

        if created_at is None:
            created_at = (await self.session.execute(select(func.clock_timestamp()))).scalar_one()

        message, created = await self._insert_or_reuse(
            task=task,
            run=run,
            expected_id=expected_id,
            expected_content=expected_content,
            final_answer=final_answer,
            created_at=created_at,
        )
        return FinalMessageResult(message=message, created=created)

    async def _insert_or_reuse(
        self,
        *,
        task: Task,
        run: ExecutionRun,
        expected_id: uuid.UUID,
        expected_content: str,
        final_answer: str,
        created_at: datetime,
    ) -> tuple[Message, bool]:
        """插入最终消息；真实主键竞争时重新核对已提交的同一身份。"""
        conversation_id = task.conversation_id
        if conversation_id is None:
            raise FinalMessageConflictError("final message requires an active conversation")
        metadata: dict[str, object] = {
            "task_id": str(task.id),
            "run_id": str(run.id),
            "source": FINAL_MESSAGE_SOURCE,
        }
        if len(final_answer) > MAX_CONTENT_LENGTH:
            metadata["truncated"] = True
            metadata["original_length"] = len(final_answer)
        try:
            async with self.session.begin_nested():
                message, _conversation = await MessageService(
                    self.session, task.user_id
                ).create_message(
                    conversation_id=conversation_id,
                    role="assistant",
                    content=expected_content,
                    content_type="markdown",
                    token_count=_reported_total_tokens(run.token_usage),
                    metadata=metadata,
                    task_id=task.id,
                    message_id=expected_id,
                    created_at=created_at,
                )
            return message, True
        except IntegrityError:
            existing = await self.messages.get_by_id(expected_id)
            if existing is not None and _matches_existing(
                existing, task=task, expected_content=expected_content
            ):
                return existing, False
            raise FinalMessageConflictError(
                "final message insert conflicted with an existing row"
            ) from None


def _reported_total_tokens(value: object) -> int | None:
    if not isinstance(value, dict):
        return None
    try:
        usage = AgentTokenUsage.model_validate(value)
    except Exception:  # noqa: BLE001 - 历史坏数据不能伪造成 0
        return None
    if not usage.usage_reported:
        return None
    return usage.total_or_none()


__all__ = [
    "FINAL_MESSAGE_NAMESPACE",
    "FINAL_MESSAGE_SOURCE",
    "FinalMessageConflictError",
    "FinalMessageResult",
    "MessageBridge",
    "final_message_id",
]
