"""Queue iteration, start/stop lifecycle, Worker, and database error resilience."""

import asyncio
import threading

import pytest

from beanie.exceptions import QueueStartedError
from beanie.queue import Queue, ScheduledTask, State, Task, Worker
from tests.support.database import init, init_with_client_options
from tests.support.failpoint import failpoint, unique_app_name

pytestmark = pytest.mark.feature


class PlainJob(Task):
    label: str


class ResizeJob(Task):
    label: str
    processed: bool = False

    async def run(self) -> None:
        if self.label == "boom":
            raise ValueError("resize failed")
        self.processed = True
        await self.save()


class NotifyJob(Task):
    label: str
    sent: bool = False

    async def run(self) -> None:
        self.sent = True
        await self.save()


class MemoryJob(Task):
    label: str

    async def run(self) -> None:
        if self.label == "boom":
            raise ValueError("memory job failed")


class RecurringJob(ScheduledTask):
    label: str


class BrokenPopJob(Task):
    label: str

    @classmethod
    async def pop(cls) -> "Task | None":
        raise KeyError("unexpected bug in pop")


class BrokenFailJob(Task):
    label: str

    async def run(self) -> None:
        raise ValueError("trigger fail")

    async def fail(self) -> None:
        raise KeyError("unexpected bug in fail")


async def _wait_until(check, tries: int = 200) -> None:
    for _ in range(tries):
        if await check():
            return
        await asyncio.sleep(0.05)


async def test_queue_iterates_tasks_until_broken():
    async with init(PlainJob):
        await PlainJob(label="first").push()
        await asyncio.sleep(0.005)
        await PlainJob(label="second").push()
        got: list[str] = []
        async for job in PlainJob.queue(sleep_time=0.01):
            got.append(job.label)
            await job.finish()
            if len(got) == 2:
                break
        assert got == ["first", "second"]


async def test_queue_stops_immediately_when_stop_event_is_set():
    async with init(PlainJob):
        stop = threading.Event()
        queue = PlainJob.queue(sleep_time=0.01, stop_event=stop)
        stop.set()
        assert [job async for job in queue] == []


async def test_queue_waits_for_task_pushed_later():
    async with init(PlainJob):
        queue = PlainJob.queue(sleep_time=0.01)

        async def push_later() -> None:
            await asyncio.sleep(0.1)
            await PlainJob(label="delayed").push()

        pusher = asyncio.create_task(push_later())
        job = await asyncio.wait_for(queue.__anext__(), timeout=5)
        await pusher
        assert job.label == "delayed"


async def test_queue_start_finishes_ok_tasks_and_fails_raising_tasks(caplog):
    async with init(ResizeJob):
        ok_job = ResizeJob(label="photo")
        bad_job = ResizeJob(label="boom")
        await ok_job.push()
        await bad_job.push()
        queue = ResizeJob.queue(sleep_time=0.01)

        async def all_done() -> bool:
            remaining = await ResizeJob.find(
                {"state": {"$in": [State.CREATED.value, State.RUNNING.value]}}
            ).count()
            return remaining == 0

        with caplog.at_level("ERROR", logger="beanie.queue._queue"):
            runner = asyncio.create_task(queue.start())
            await _wait_until(all_done)
            queue.stop()
            await asyncio.wait_for(runner, timeout=5)

        stored_ok = await ResizeJob.get(ok_job.id)
        stored_bad = await ResizeJob.get(bad_job.id)
        assert stored_ok is not None
        assert stored_ok.state == State.FINISHED
        assert stored_ok.processed is True
        assert stored_bad is not None
        assert stored_bad.state == State.FAILED
        assert "ResizeJob failed" in caplog.text


async def test_queue_cannot_be_started_twice_concurrently():
    async with init(ResizeJob):
        queue = ResizeJob.queue(sleep_time=0.01)
        runner = asyncio.create_task(queue.start())
        await asyncio.sleep(0.1)
        with pytest.raises(QueueStartedError) as caught:
            await queue.start()
        assert "already started" in str(caught.value)
        assert "Call start() only once" in (caught.value.beanie_hint or "")
        queue.stop()
        await asyncio.wait_for(runner, timeout=5)


async def test_stopped_queue_can_be_started_again():
    async with init(ResizeJob):
        queue = ResizeJob.queue(sleep_time=0.01)
        first_run = asyncio.create_task(queue.start())
        await asyncio.sleep(0.1)
        queue.stop()
        await asyncio.wait_for(first_run, timeout=5)

        job = ResizeJob(label="second-round")
        await job.push()
        second_run = asyncio.create_task(queue.start())

        async def is_finished() -> bool:
            stored = await ResizeJob.get(job.id)
            return stored is not None and stored.state == State.FINISHED

        await _wait_until(is_finished)
        queue.stop()
        await asyncio.wait_for(second_run, timeout=5)
        stored = await ResizeJob.get(job.id)
        assert stored is not None
        assert stored.state == State.FINISHED


async def test_stop_before_start_stops_that_start_and_is_consumed():
    async with init(ResizeJob):
        queue = ResizeJob.queue(sleep_time=0.01)
        queue.stop()
        await asyncio.wait_for(queue.start(), timeout=2)
        assert queue.started is False

        job = ResizeJob(label="after-consumed-stop")
        await job.push()
        runner = asyncio.create_task(queue.start())

        async def is_finished() -> bool:
            stored = await ResizeJob.get(job.id)
            return stored is not None and stored.state == State.FINISHED

        await _wait_until(is_finished)
        queue.stop()
        await asyncio.wait_for(runner, timeout=5)
        stored = await ResizeJob.get(job.id)
        assert stored is not None
        assert stored.state == State.FINISHED


async def test_stop_interrupts_long_sleep_promptly():
    async with init(ResizeJob):
        queue = ResizeJob.queue(sleep_time=30)
        runner = asyncio.create_task(queue.start())
        await asyncio.sleep(0.15)
        queue.stop()
        await asyncio.wait_for(runner, timeout=3)


async def test_worker_runs_multiple_task_models_and_stops_cleanly():
    async with init(ResizeJob, NotifyJob):
        resize = ResizeJob(label="thumb")
        notify = NotifyJob(label="alert")
        await resize.push()
        await notify.push()
        worker = Worker(task_classes=[ResizeJob, NotifyJob], sleep_time=0.01)
        assert len(worker.queues) == 2
        assert all(isinstance(q, Queue) for q in worker.queues)

        runner = asyncio.create_task(worker.start())

        async def both_finished() -> bool:
            r = await ResizeJob.get(resize.id)
            n = await NotifyJob.get(notify.id)
            return (
                r is not None
                and n is not None
                and r.state == State.FINISHED
                and n.state == State.FINISHED
            )

        await _wait_until(both_finished)
        worker.stop()
        await asyncio.wait_for(runner, timeout=5)
        stored_resize = await ResizeJob.get(resize.id)
        stored_notify = await NotifyJob.get(notify.id)
        assert stored_resize is not None
        assert stored_resize.processed is True
        assert stored_notify is not None
        assert stored_notify.sent is True


async def test_worker_stopped_immediately_after_create_task_exits():
    async with init(ResizeJob):
        worker = Worker(task_classes=[ResizeJob], sleep_time=0.01)
        runner = asyncio.create_task(worker.start())
        worker.stop()
        await asyncio.wait_for(runner, timeout=2)


async def test_database_error_in_pop_is_logged_and_retried(caplog):
    app_name = unique_app_name()
    async with init_with_client_options(
        PlainJob, client_options={"appName": app_name}
    ) as database:
        await PlainJob(label="after-outage").push()
        queue = PlainJob.queue(sleep_time=0.01)
        async with failpoint(
            database.client,
            mode={"times": 1},
            data={"failCommands": ["find", "aggregate"], "errorCode": 2},
        ):
            with caplog.at_level("ERROR", logger="beanie.queue._queue"):
                job = await asyncio.wait_for(queue.__anext__(), timeout=5)
        assert job.label == "after-outage"
        assert "pop() of PlainJob failed" in caplog.text


async def test_database_error_in_finish_is_logged_and_worker_continues(caplog):
    app_name = unique_app_name()
    async with init_with_client_options(
        MemoryJob, client_options={"appName": app_name}
    ) as database:
        first = MemoryJob(label="ok-first")
        second = MemoryJob(label="ok-second")
        await first.push()
        await asyncio.sleep(0.01)
        await second.push()

        queue = MemoryJob.queue(sleep_time=0.01)
        async with failpoint(
            database.client,
            mode={"times": 1},
            data={"failCommands": ["update"], "errorCode": 2},
        ):
            with caplog.at_level("ERROR", logger="beanie.queue._queue"):
                runner = asyncio.create_task(queue.start())

                async def second_done() -> bool:
                    stored = await MemoryJob.get(second.id)
                    return (
                        stored is not None and stored.state == State.FINISHED
                    )

                await _wait_until(second_done)
                alive = not runner.done()
                queue.stop()
                await asyncio.wait_for(runner, timeout=5)

        assert alive is True
        stored_first = await MemoryJob.get(first.id)
        stored_second = await MemoryJob.get(second.id)
        assert stored_first is not None
        assert stored_first.state == State.RUNNING
        assert stored_second is not None
        assert stored_second.state == State.FINISHED
        assert "finish() of task" in caplog.text


async def test_database_error_in_fail_is_logged_and_worker_continues(caplog):
    app_name = unique_app_name()
    async with init_with_client_options(
        MemoryJob, client_options={"appName": app_name}
    ) as database:
        first = MemoryJob(label="boom")
        second = MemoryJob(label="ok-second")
        await first.push()
        await asyncio.sleep(0.01)
        await second.push()

        queue = MemoryJob.queue(sleep_time=0.01)
        async with failpoint(
            database.client,
            mode={"times": 1},
            data={"failCommands": ["update"], "errorCode": 2},
        ):
            with caplog.at_level("ERROR", logger="beanie.queue._queue"):
                runner = asyncio.create_task(queue.start())

                async def second_done() -> bool:
                    stored = await MemoryJob.get(second.id)
                    return (
                        stored is not None and stored.state == State.FINISHED
                    )

                await _wait_until(second_done)
                alive = not runner.done()
                queue.stop()
                await asyncio.wait_for(runner, timeout=5)

        assert alive is True
        stored_first = await MemoryJob.get(first.id)
        stored_second = await MemoryJob.get(second.id)
        assert stored_first is not None
        assert stored_first.state == State.RUNNING
        assert stored_second is not None
        assert stored_second.state == State.FINISHED
        assert "fail() of task" in caplog.text


async def test_database_error_in_repeating_push_is_logged_and_queue_lives(
    caplog,
):
    app_name = unique_app_name()
    async with init_with_client_options(
        RecurringJob, client_options={"appName": app_name}
    ) as database:
        job = RecurringJob(label="heartbeat", interval=60)
        await job.push()

        queue = RecurringJob.queue(sleep_time=0.01)
        async with failpoint(
            database.client,
            mode={"times": 1},
            data={"failCommands": ["update"], "errorCode": 2},
        ):
            with caplog.at_level("ERROR", logger="beanie.queue._queue"):
                with pytest.raises(asyncio.TimeoutError):
                    await asyncio.wait_for(queue.__anext__(), timeout=0.3)

        stored = await RecurringJob.get(job.id)
        assert stored is not None
        assert stored.state == State.RUNNING
        assert "pop() of RecurringJob failed" in caplog.text


async def test_programming_error_in_pop_is_not_swallowed():
    queue = BrokenPopJob.queue(sleep_time=0.01)
    with pytest.raises(KeyError, match="unexpected bug in pop"):
        await asyncio.wait_for(queue.__anext__(), timeout=5)


async def test_programming_error_in_fail_is_not_swallowed():
    async with init(BrokenFailJob):
        await BrokenFailJob(label="crash").push()
        queue = BrokenFailJob.queue(sleep_time=0.01)
        with pytest.raises(KeyError, match="unexpected bug in fail"):
            await asyncio.wait_for(queue.start(), timeout=5)
