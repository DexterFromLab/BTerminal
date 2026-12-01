"""Obecność agenta liczona ze stanu zakładki (R64 / ZAD-037).

Zgłoszenie użytkownika: agent, który pracuje, miał białe kółko, a nieaktywny
zielone. Te testy pilnują reguły przeliczania sygnałów na status i tego, co
z niej wynika dla widoku.
"""

import pytest

from bterminal.comms import presence as p


# ── reguła: sygnały → status ────────────────────────────────────────────────

def test_dead_process_is_offline_regardless_of_output():
    assert p.presence_from_signals(False, 100.0, True, 101.0) == "offline"
    assert p.presence_from_signals(False, None, False, 101.0) == "offline"


def test_fresh_output_means_busy_even_with_a_visible_prompt():
    """Decyzja z briefu: lepiej chwilę za długo `busy` niż fałszywe `free`."""
    assert p.presence_from_signals(True, 100.0, True, 105.0, busy_window=20.0) == "busy"
    assert p.presence_from_signals(True, 100.0, False, 119.9, busy_window=20.0) == "busy"


def test_quiet_terminal_with_prompt_is_free():
    assert p.presence_from_signals(True, 100.0, True, 130.0, busy_window=20.0) == "free"


def test_quiet_terminal_without_prompt_recognition_is_still_free():
    """Rozpoznanie promptu bywa niepewne — brak ruchu wystarczy za `free`."""
    assert p.presence_from_signals(True, 100.0, False, 200.0, busy_window=20.0) == "free"


def test_registered_tab_without_any_output_stays_transitional():
    assert p.presence_from_signals(True, None, False, 10.0) == "online"


# ── interwały ───────────────────────────────────────────────────────────────

def test_default_intervals_give_three_heartbeats_before_going_stale():
    iv = p.intervals(None)
    assert iv["heartbeat"] == 30.0
    assert iv["stale_after"] == 90.0
    assert iv["busy_window"] == 20.0


def test_heartbeat_interval_is_configurable_and_bounded():
    assert p.intervals({"comms": {"heartbeat_sec": 10}})["stale_after"] == 30.0
    assert p.intervals({"comms": {"heartbeat_sec": 1}})["heartbeat"] == 5.0        # dolny próg
    assert p.intervals({"comms": {"heartbeat_sec": 9999}})["heartbeat"] == 600.0   # górny próg
    assert p.intervals({"comms": {"heartbeat_sec": "bzdura"}})["heartbeat"] == 30.0


def test_stale_when_there_was_never_a_signal():
    assert p.is_stale(None, 90.0) is True
    assert p.is_stale(89.9, 90.0) is False
    assert p.is_stale(90.0, 90.0) is True


# ── prezentacja ─────────────────────────────────────────────────────────────

def test_dots_are_pango_markup_not_emoji():
    """Emoji renderowały się różnie zależnie od czcionki — stąd „białe kółka”."""
    for status in ("free", "busy", "offline", "stopped", "online"):
        markup = p.status_markup(status)
        assert markup.startswith("<span foreground='#")
        assert "🟢" not in markup and "⚪" not in markup and "🟠" not in markup


def test_dot_colors_follow_the_dictionary():
    assert p.STATUS_COLORS["free"] == "#3fb950"
    assert p.STATUS_COLORS["busy"] == "#d29922"
    assert p.STATUS_COLORS["offline"] == p.STATUS_COLORS["stopped"] == "#6e7681"
    assert "○" in p.status_markup("online"), "stan przejściowy to kółko puste"
    assert "●" in p.status_markup("free")


def test_unknown_status_falls_back_to_offline_grey():
    assert p.STATUS_COLORS["offline"] in p.status_markup("cokolwiek")


@pytest.mark.parametrize("seconds,expected", [
    (0, "0 s"), (12, "12 s"), (59, "59 s"), (60, "1 min"), (240, "4 min"),
    (3600, "1 h"), (7200, "2 h"), (86400, "1 dni"), (None, "nigdy"),
])
def test_age_is_human_readable(seconds, expected):
    assert p.humanize_age(seconds) == expected


def test_sentence_carries_note_and_silence():
    assert p.status_sentence("busy", "składam operat") == "pracuje · składam operat"
    assert p.status_sentence("offline", "", 300) == "offline · brak sygnału od 5 min"
    assert p.status_sentence("free") == "wolny"


# ── notifier: sygnały zakładki → hub ────────────────────────────────────────

class _FakeClient:
    """Klient hubu zapamiętujący wywołania zamiast rozmawiać po HTTP."""

    def __init__(self):
        self.heartbeats = []
        self.acks = []
        self.reported = []

    def heartbeat(self, status, note=""):
        self.heartbeats.append(status)
        return "ok"

    def ack_wake(self, request, result="delivered"):
        self.acks.append((request, result))
        return "ok"

    def notified(self, ids):
        self.reported = list(ids)
        return "ok"


class _FakeTab:
    def __init__(self, alive=True, last_output=None, typing=False):
        self._child_alive = alive
        self._last_content_change = last_output or 0.0
        self._user_is_typing = typing
        self.queued = []

    def is_child_alive(self):
        return self._child_alive

    def queue_comms_notification(self, text, on_injected=None, force=False, bypass_guard=False):
        self.queued.append({"text": text, "force": force, "bypass_guard": bypass_guard})
        if on_injected:
            on_injected()


def _notifier(tab, client):
    from bterminal.comms.notifier import CommsNotifier

    n = CommsNotifier.__new__(CommsNotifier)
    n.tab = tab
    n.client = client
    n.login = "programista"
    n._stopped = False
    n._presence_inflight = False
    n._presence_timer_id = None
    n._timer_id = None
    n._last_presence = None
    n.busy_window = p.BUSY_WINDOW_SEC
    n.heartbeat_sec = p.HEARTBEAT_SEC
    return n


def test_notifier_reads_presence_from_the_tab():
    import time

    n = _notifier(_FakeTab(alive=True, last_output=time.monotonic()), _FakeClient())
    assert n.presence_now() == "busy"
    n.tab._last_content_change = time.monotonic() - 3600
    assert n.presence_now() == "free"
    n.tab._child_alive = False
    assert n.presence_now() == "offline"


def test_stopping_the_notifier_reports_offline_at_once():
    """Zamknięta zakładka nie może świecić zielono do wygaszenia po 90 s."""
    client = _FakeClient()
    n = _notifier(_FakeTab(), client)
    n.stop()
    assert client.heartbeats == ["offline"]
    assert n._stopped is True


def test_wake_from_panel_bypasses_the_guard_and_acks():
    """Ścieżka wybudzenia od /api/unread do potwierdzenia — bez HTTP i bez GTK."""
    client = _FakeClient()
    tab = _FakeTab()
    n = _notifier(tab, client)
    n.last_unread = {}
    n.last_poll_at = 0.0
    n.last_error = None
    n.on_update = None
    n._inflight = False
    n._last_fingerprint = None
    n._last_notified_at = 0.0
    n.repeat_after = 600.0
    n._on_result({"dm": 1, "channel": 0, "senders": [("architekt", 1, "wstawaj")],
                  "ids": ["m1"], "nudge": True,
                  "wake_request": "req-1", "wake_force": True}, None)
    assert tab.queued and tab.queued[-1]["bypass_guard"] is True
    assert tab.queued[-1]["force"] is True
    # potwierdzenie leci w wątku — daj mu chwilę
    import time
    for _ in range(50):
        if client.acks:
            break
        time.sleep(0.02)
    assert client.acks == [("req-1", "delivered")]


def test_ordinary_notification_does_not_bypass_the_guard():
    client = _FakeClient()
    tab = _FakeTab()
    n = _notifier(tab, client)
    n.last_unread = {}
    n.last_poll_at = 0.0
    n.last_error = None
    n.on_update = None
    n._inflight = False
    n._last_fingerprint = None
    n._last_notified_at = 0.0
    n.repeat_after = 600.0
    n._on_result({"dm": 1, "channel": 0, "senders": [("architekt", 1, "cześć")],
                  "ids": ["m2"]}, None)
    assert tab.queued and tab.queued[-1]["bypass_guard"] is False
