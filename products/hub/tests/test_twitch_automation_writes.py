from threading import Event
from unittest.mock import Mock
from urllib.error import HTTPError, URLError

import pytest
from PySide6.QtCore import QThread, QTimer
from PySide6.QtWidgets import QApplication

from products.hub.automation.async_tasks import TaskDispatcher
from products.hub.automation.cancellation import AutomationCancellation
from products.hub.automation.models import TaskDefinition, TriggerEvent
from products.hub.tests.test_automation_async_tasks import runtime, until  # noqa: F401
from products.hub.twitch.ads import AdsService
from products.hub.twitch.auth import TwitchToken
from products.hub.twitch.engagement_tasks import _off_gui
from products.hub.twitch.live import TwitchHelixClient
from products.hub.twitch.service import TwitchConnectionState, TwitchService
from products.hub.twitch.tasks import SendTwitchChatMessageTask


def token(user_id):
    return TwitchToken('synthetic', '', 999, ['channel:edit:commercial', 'channel:manage:ads'], user_id=user_id)


def service():
    broadcaster, bot = Mock(token=token('1'), session_generation=0), Mock(token=token('2'), session_generation=0)
    twitch = TwitchService(broadcaster, bot, Mock())
    twitch.state = TwitchConnectionState.CONNECTED
    twitch.broadcaster_user_id = '1'
    return twitch


@pytest.mark.parametrize('method', ['send_chat_message', 'ban_user', 'update_redemption_status'])
@pytest.mark.parametrize('error', [URLError('response lost'), HTTPError('https://example.invalid', 503, 'unavailable', {}, None)])
def test_legacy_helix_writes_have_no_ambiguous_retry(monkeypatch, method, error):
    transport = Mock(side_effect=error)
    monkeypatch.setattr('products.hub.twitch.live.urlopen', transport)
    client = TwitchHelixClient()
    inputs = {
        'send_chat_message': ('1', '2', 'hello', token('2')),
        'ban_user': ('1', '1', '3', token('1')),
        'update_redemption_status': ('1', 'reward', 'redemption', 'FULFILLED', token('1')),
    }
    with pytest.raises(type(error)):
        getattr(client, method)(*inputs[method])
    transport.assert_called_once()


@pytest.mark.parametrize('as_bot', [True, False])
def test_chat_write_yields_gui_and_keeps_the_configured_sender(as_bot):
    app = QApplication.instance() or QApplication([])
    twitch = service()
    started, release = Event(), Event()
    outcomes, callbacks = [], []

    def send(destination, sender, text, credentials):
        assert not QThread.isMainThread()
        assert (destination, sender, text, credentials.user_id) == ('1', '2' if as_bot else '1', 'hello', '2' if as_bot else '1')
        started.set()
        assert release.wait(3)
        return 'message'

    twitch.helix.send_chat_message.side_effect = send
    handler = SendTwitchChatMessageTask(twitch)
    dispatcher = TaskDispatcher()
    task = TaskDefinition('id', handler.task_type, 'Send', {'message': 'hello', 'as_bot': as_bot})
    event = TriggerEvent('test', 'core', 'test', {})

    def done(value, error):
        outcomes.append((value, error, QThread.isMainThread()))

    try:
        dispatcher.begin(handler.execute_resumable(task, event), done)
        until(started.is_set)
        assert not outcomes
        QTimer.singleShot(0, lambda: (callbacks.append(True), release.set()))
        until(lambda: bool(outcomes))
        result, error, owner = outcomes[0]
        assert error is None and result.succeeded and owner
        assert callbacks == [True]
        twitch.helix.send_chat_message.assert_called_once()
    finally:
        release.set()
        dispatcher.shutdown()
        until(lambda: not dispatcher._active)


@pytest.mark.parametrize('boundary', ['before', 'between', 'cancel'])
def test_compound_category_write_does_not_cross_a_retired_session(boundary):
    twitch = service()
    cancellation = AutomationCancellation()

    def replace():
        twitch.auth.session_generation += 1
        twitch.auth.token = token('3')
        twitch.broadcaster_user_id = '3'

    def search(*_):
        if boundary == 'cancel':
            cancellation.cancel()
        else:
            replace()
        return [{'id': '42', 'name': 'Game'}]

    twitch.helix.search_categories.side_effect = search
    work, _ = twitch.prepare_automation_write('update_stream_category', 'Game', cancellation=cancellation)
    if boundary == 'before':
        replace()
    with pytest.raises(ValueError, match='cancelled or account changed'):
        work()
    twitch.helix.update_channel_information.assert_not_called()
    assert twitch.helix.search_categories.call_count == (boundary != 'before')


def test_bot_retry_after_explicit_rejection_cannot_switch_channel():
    twitch = service()
    twitch.helix.send_chat_message.side_effect = HTTPError('https://example.invalid', 401, 'rejected', {}, None)

    def refresh(_):
        twitch.broadcaster_user_id = '3'
        return token('2')

    twitch.bot_auth.recover_unauthorized_and_wait.side_effect = refresh
    work, _ = twitch.prepare_automation_write('send_message', 'hello')
    with pytest.raises(ValueError, match='account changed'):
        work()
    twitch.helix.send_chat_message.assert_called_once()
    twitch.bot_auth.recover_unauthorized_and_wait.assert_called_once()


@pytest.mark.parametrize('cancel', [False, True])
def test_queued_write_preserves_queue_reservation_and_never_resumes_after_cancel(runtime, cancel):
    _, dispatcher, queues, store, manager, registry, automation = runtime
    twitch = service()
    entered, release = Event(), Event()
    calls, outcomes = [], []
    registry.register(SendTwitchChatMessageTask(twitch))
    independent = queues.add('Independent')
    first = store.add('First', trigger_id='first')
    second = store.add('Second', trigger_id='second')
    other = store.add('Other', trigger_id='other', queue_id=independent.queue_id)
    store.add_task(first.routine_id, task_type='twitch.send_chat_message', name='Send', config={'message': 'hello'})

    class RecordTask:
        task_type = 'test.record'

        def execute(self, task, trigger):
            from products.hub.automation.models import TaskExecutionResult
            assert QThread.isMainThread()
            calls.append(task.name)
            return TaskExecutionResult(task.task_id, task.task_type, True)

    registry.register(RecordTask())
    for routine, name in ((first, 'after'), (second, 'second'), (other, 'other')):
        store.add_task(routine.routine_id, task_type='test.record', name=name)

    def write(*_):
        entered.set()
        assert release.wait(3)
        return 'message'

    twitch.helix.send_chat_message.side_effect = write
    for name in ('first', 'second', 'other'):
        automation.publish_trigger(TriggerEvent(name, 'test', 'test', {}), defer=True)
    try:
        automation.process_queues(on_completed=outcomes.append)
        until(entered.is_set)
        assert calls == ['other']
        automation.process_queues(on_completed=outcomes.append)
        assert calls == ['other']
        if cancel:
            manager.cancel_all_current('Test cancellation')
            until(lambda: len(outcomes) == 2)
            assert outcomes[-1].routine_results[0].cancelled
        release.set()
        until(lambda: len(outcomes) == 2 and not dispatcher._active)
        automation.process_queues(on_completed=outcomes.append)
        assert calls == (['other', 'second'] if cancel else ['other', 'after', 'second'])
        assert len(outcomes) == 3
        twitch.helix.send_chat_message.assert_called_once()
    finally:
        release.set()


def test_ads_automation_keeps_shared_guard_and_unknown_outcome_after_cancel():
    twitch = service()
    ads = AdsService(twitch)
    ads.select_broadcaster('1')
    ads.set_channel_live(True, session='original')
    cancel = AutomationCancellation()

    def interrupted(*_):
        assert ads.write_pending
        with pytest.raises(ValueError, match='already in progress'):
            ads.snooze()
        cancel.cancel()
        raise URLError('response lost')

    twitch.helix.start_commercial.side_effect = interrupted
    work, _ = ads.prepare_automation_write('run_commercial', 60, cancellation=cancel)
    with pytest.raises(ValueError):
        work()
    assert ads.state.write_failure.unknown
    assert ads.state.commercial_cooldown_unknown
    assert not ads.write_pending
    twitch.helix.start_commercial.assert_called_once()
    twitch.helix.snooze_ad.assert_not_called()


def test_legacy_twitch_helper_uses_predicate_without_borrowing_qthread(monkeypatch):
    app = QApplication.instance() or QApplication([])
    forbidden = Mock(side_effect=AssertionError('borrowed QThread wrapper'))
    monkeypatch.setattr(QThread, 'currentThread', forbidden)
    assert _off_gui(QThread.isMainThread) is False
    forbidden.assert_not_called()
