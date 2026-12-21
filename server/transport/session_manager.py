"""Multi-session live registry and exclusive maintenance/summary coordination."""
from dataclasses import dataclass
import uuid


@dataclass
class LiveSessionEntry:
    slot_id: str
    session: object
    meeting_id: str | None = None


class SessionManager:
    """Tracks bounded concurrent live sessions plus exclusive server operations."""

    def __init__(self, max_sessions=4):
        if type(max_sessions) is not int or max_sessions < 1 or max_sessions > 32:
            raise ValueError('max_sessions must be an integer between 1 and 32')
        self.max_sessions = max_sessions
        self._slots: set[str] = set()
        self._by_session: dict[str, LiveSessionEntry] = {}
        self._by_meeting: dict[str, str] = {}
        self.exclusive_reason: str | None = None

    @property
    def active_count(self) -> int:
        return len(self._slots)

    @property
    def any_live(self) -> bool:
        return bool(self._slots)

    def rejection_reason(self) -> str | None:
        if self.exclusive_reason is not None:
            return self.exclusive_reason
        if len(self._slots) >= self.max_sessions:
            return 'capacity'
        return None

    def reserve_live_slot(self) -> str | None:
        if self.rejection_reason() is not None:
            return None
        slot_id = uuid.uuid4().hex
        self._slots.add(slot_id)
        return slot_id

    def release_live_slot(self, slot_id: str):
        self._slots.discard(slot_id)
        for sid, entry in list(self._by_session.items()):
            if entry.slot_id == slot_id:
                self._by_session.pop(sid, None)
                if entry.meeting_id and self._by_meeting.get(entry.meeting_id) == sid:
                    self._by_meeting.pop(entry.meeting_id, None)

    def register_session(self, slot_id: str, session, meeting_id: str | None = None):
        if slot_id not in self._slots:
            raise RuntimeError('Live slot not reserved')
        if meeting_id and meeting_id in self._by_meeting and self._by_meeting[meeting_id] != session.identity:
            return False
        entry = LiveSessionEntry(slot_id=slot_id, session=session, meeting_id=meeting_id)
        self._by_session[session.identity] = entry
        if meeting_id:
            self._by_meeting[meeting_id] = session.identity
        return True

    def unregister_session(self, session_id: str):
        entry = self._by_session.pop(session_id, None)
        if entry and entry.meeting_id and self._by_meeting.get(entry.meeting_id) == session_id:
            self._by_meeting.pop(entry.meeting_id, None)

    def get_by_session(self, session_id: str | None) -> LiveSessionEntry | None:
        if session_id:
            return self._by_session.get(session_id)
        if len(self._by_session) == 1:
            return next(iter(self._by_session.values()))
        return None

    def get_by_meeting(self, meeting_id: str | None) -> LiveSessionEntry | None:
        if not meeting_id:
            return None
        sid = self._by_meeting.get(meeting_id)
        return self._by_session.get(sid) if sid else None

    def all_entries(self) -> tuple[LiveSessionEntry, ...]:
        return tuple(self._by_session.values())

    def first_entry(self) -> LiveSessionEntry | None:
        return next(iter(self._by_session.values()), None)
