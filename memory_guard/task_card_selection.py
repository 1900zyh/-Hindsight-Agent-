"""Trusted owner card actions reuse the current TaskStore proposal guards.

Only the host's actual action handler constructs TaskCardAction. Its source is
an action invocation reference, separate from an SDK user/message. This maps a
current owner's explicit card approval to TaskStore's live_user confirmation
policy. It does not establish an authenticated transport or owner identity.
"""
from dataclasses import dataclass
import json
from memory_guard.task_selection import TaskSelectionHost, one_session_call, synchronous
from memory_guard.task_execution import clone


@dataclass(frozen=True, kw_only=True)
class TaskCardAction:
    id: str
    peer_id: str
    session: str
    card_id: str
    task_id: str
    action: str
    version: int
    revision: int


class TaskCardSelectionHost(TaskSelectionHost):
    """One session with an independently attested exact-card approval ingress."""

    @one_session_call
    def approve_card(self, event, *, recheck):
        if type(event) is not TaskCardAction or not callable(recheck):
            raise TypeError('expected trusted card action and synchronous live check')
        for value in (event.id, event.peer_id, event.session, event.card_id, event.task_id, event.action):
            if not isinstance(value, str) or not value.strip() or len(value) > 256:
                raise ValueError('expected bounded card action identity')
        if type(event.version) is not int or type(event.revision) is not int:
            raise ValueError('expected exact card version and revision')

        def current():
            self._live(self.last_input)
            if synchronous(recheck) is not True:
                raise PermissionError('owner card action is no longer current')
            self._live(self.last_input)

        current()
        plan = clone(self.pending)
        if (plan is None or self.selected != event.task_id or event.session != self.session or
                (event.card_id, event.task_id, event.action, event.version, event.revision) !=
                (plan['turn'], plan['task_id'], plan['action'], plan['version'], plan['revision'])):
            raise PermissionError('exact current owner card binding unavailable')
        source = json.dumps(['dsh-owner-card', event.peer_id, event.card_id, event.id], ensure_ascii=False)
        current()
        if self.pending != plan or self.selected != event.task_id:
            raise PermissionError('owner card proposal changed during validation')
        result = self.store.confirm(plan['task_id'], plan['action'], session=self.session,
            turn=plan['turn'], version=plan['version'], reply='确认', source=source, origin='live_user')
        current()
        if result['status'] == 'approved':
            self.approved[plan['task_id']] = clone(plan)
            self.pending = None
        return result
