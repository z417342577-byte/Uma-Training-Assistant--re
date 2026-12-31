from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Callable

from uma_assistant.recognition.profile import is_valid_trainer_id

@dataclass(slots=True)
class TaskStartupResult:
    status: str
    reason: str = ""
    account_id: str = ""
    trainer_id: str = ""
    trainer_name: str = ""
    display_name: str = ""
    steps: list[str] = field(default_factory=list)

    @property
    def completed(self) -> bool:
        return self.status == "completed"

    def as_dict(self) -> dict[str, Any]:
        return {
            "status": self.status,
            "reason": self.reason,
            "account_id": self.account_id,
            "trainer_id": self.trainer_id,
            "trainer_name": self.trainer_name,
            "display_name": self.display_name,
            "steps": list(self.steps),
        }


class TaskStartupWorkflow:
    """Confirm the active game account once before a task enters its round loop."""

    def __init__(
        self,
        navigator,
        profile_reader,
        register_current_account: Callable[[str, str], Any],
        *,
        control=None,
        event_log=None,
        sleep: Callable[[float], None] | None = None,
        retry_delay_seconds: float = 0.7,
    ) -> None:
        self.navigator = navigator
        self.profile_reader = profile_reader
        self.register_current_account = register_current_account
        self.control = control
        self.event_log = event_log
        self.retry_delay_seconds = max(0.0, float(retry_delay_seconds))
        if sleep is None:
            import time

            sleep = time.sleep
        self.sleep = sleep

    def _checkpoint(self, name: str) -> None:
        if self.control is not None:
            self.control.checkpoint(name)

    def _event(self, message: str, **details: Any) -> None:
        if self.event_log is not None:
            self.event_log.write("task.startup", message, **details)

    def run(self) -> TaskStartupResult:
        steps: list[str] = []
        self._checkpoint("task_startup:return_home")
        self.navigator.goto_home()
        steps.append("return_home")

        self._checkpoint("task_startup:open_profile")
        profile_page = self.navigator.goto_profile()
        steps.append("open_profile")

        read = None
        for attempt in range(2):
            self._checkpoint(f"task_startup:read_profile:{attempt + 1}")
            read = self.profile_reader.read(profile_page.image_path)
            if read.page == "profile" and is_valid_trainer_id(read.trainer_id):
                break
            if attempt == 0:
                self._event(
                    "个人资料页信息不完整，准备重新读取",
                    page=read.page,
                    has_trainer_id=bool(read.trainer_id),
                    valid_trainer_id=is_valid_trainer_id(read.trainer_id),
                    has_trainer_name=bool(read.trainer_name),
                    errors=list(read.errors),
                )
                self.sleep(self.retry_delay_seconds)
                self._checkpoint("task_startup:reopen_profile")
                profile_page = self.navigator.goto_profile()
        steps.append("read_profile")

        if read is None or read.page != "profile" or not is_valid_trainer_id(read.trainer_id):
            reason = "已打开个人资料页，但未能读取有效训练员 ID"
            self._event(reason, steps=steps, page=getattr(read, "page", ""))
            return TaskStartupResult("paused", reason, steps=steps)

        self._checkpoint("task_startup:confirm_account")
        identity = self.register_current_account(read.trainer_id, read.trainer_name)
        steps.append("confirm_account")
        status = str(getattr(identity, "status", "") or "")
        account_id = str(getattr(identity, "account_id", "") or "")
        if status not in {"matched", "created"} or not account_id:
            reason = str(getattr(identity, "message", "") or "无法确认当前账号")
            self._event(reason, steps=steps, trainer_id=read.trainer_id)
            return TaskStartupResult(
                "paused",
                reason,
                account_id=account_id,
                trainer_id=read.trainer_id,
                trainer_name=read.trainer_name,
                steps=steps,
            )

        self._checkpoint("task_startup:return_home_after_confirm")
        self.navigator.goto_home()
        steps.append("return_home_after_confirm")
        self._event(
            "任务执行账号确认完成并已返回主页",
            account_id=account_id,
            trainer_id=read.trainer_id,
            observed_trainer_name=read.trainer_name,
            steps=steps,
        )
        return TaskStartupResult(
            "completed",
            "account_confirmed_and_returned_home",
            account_id=account_id,
            trainer_id=read.trainer_id,
            trainer_name=read.trainer_name,
            display_name=str(getattr(identity, "display_name", "") or ""),
            steps=steps,
        )


class TaskAttachContextStartup:
    """Reuse the registered account without navigating away from ongoing training."""

    def __init__(
        self,
        account_provider: Callable[[], dict[str, Any] | None],
        *,
        control=None,
        event_log=None,
    ) -> None:
        self.account_provider = account_provider
        self.control = control
        self.event_log = event_log

    def _checkpoint(self, name: str) -> None:
        if self.control is not None:
            self.control.checkpoint(name)

    def run(self) -> TaskStartupResult:
        self._checkpoint("task_startup:attach_context")
        account = self.account_provider()
        if not account or not str(account.get("account_id") or "").strip():
            reason = "接续游戏内育成前缺少当前运行账号，请先在助手中确认账号"
            if self.event_log is not None:
                self.event_log.write("task.startup.attach_context_missing", reason)
            return TaskStartupResult("paused", reason, steps=["reuse_current_account_context"])
        account_id = str(account.get("account_id") or "")
        steps = ["reuse_current_account_context"]
        result = TaskStartupResult(
            "completed",
            "ongoing_training_account_context_ready",
            account_id=account_id,
            trainer_id=str(account.get("trainer_id") or ""),
            trainer_name=str(account.get("trainer_name") or ""),
            display_name=str(account.get("display_name") or account_id),
            steps=steps,
        )
        if self.event_log is not None:
            self.event_log.write(
                "task.startup.attach_context_ready",
                "接续育成复用当前运行账号，不执行返回主页导航",
                account_id=account_id,
                trainer_id=result.trainer_id,
            )
        return result
