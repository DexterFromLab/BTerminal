"""Notifier stosuje stan pożądany floty (F2, ZAD-062) — atrapa zakładki, bez Xvfb."""
from types import SimpleNamespace

from bterminal.comms.notifier import CommsNotifier


class _Klient:
    def __init__(self):
        self.applied = []
        self.desired = {"login": "dev", "version": 1, "enabled": 1, "effort": "high"}

    def fleet_desired(self, login):
        return dict(self.desired)

    def fleet_applied(self, version, host="", pid=0, error=""):
        self.applied.append((version, error))
        return "ok"

    def unread(self):
        return {"dm": 1, "channel": 0, "senders": [["arch", 1]], "ids": ["x"]}


class _Terminal:
    def __init__(self):
        self.fed = []

    def feed_child(self, data):
        self.fed.append(data)


class _Tab:
    def __init__(self):
        self.terminal = _Terminal()
        self.injected = []
        self._user_is_typing = False

    def queue_comms_notification(self, text, on_injected=None, force=False, bypass_guard=False):
        self.injected.append((text, force))
        if on_injected:
            on_injected()

    def is_child_alive(self):
        return True


def _notifier():
    tab = _Tab()
    k = _Klient()
    n = CommsNotifier(tab, k, "dev", interval=5.0)
    return n, tab, k


def test_pierwszy_stan_tylko_potwierdza_wersje():
    n, tab, k = _notifier()
    n._apply_desired(k.desired)
    n._report_applied = lambda v, e="": k.applied.append((v, e))   # synchronicznie, bez wątku
    n._apply_desired(k.desired)
    assert tab.injected == [] and n.paused is False


def test_pauza_wysyla_esc_komunikat_i_blokuje_koperty():
    n, tab, k = _notifier()
    n._report_applied = lambda v, e="": k.applied.append((v, e))
    n._apply_desired(k.desired)
    n._apply_desired({**k.desired, "version": 2, "enabled": 0})
    assert n.paused is True and b"\x1b" in tab.terminal.fed
    assert any("[FLEET] wstrzymany" in t and f for t, f in tab.injected)
    assert (2, "") in k.applied
    # koperta [COMMS] nie wchodzi w pauzie
    assert n._on_result(k.unread(), None) is False and not any("[COMMS]" in t for t, _ in tab.injected)
    n._apply_desired({**k.desired, "version": 3, "enabled": 1, "effort": "low"})
    assert n.paused is False and any("[FLEET] wznowiony" in t for t, _ in tab.injected)
    assert any(t == "/effort low" for t, _ in tab.injected)
