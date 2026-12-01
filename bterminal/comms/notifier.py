"""Per-tab inbox poller → idle-injection slot.

GTK/GLib layer of Comms. One CommsNotifier per AI tab that registered on the
hub. Every `interval` seconds a worker thread asks the hub for unread counters
(GET /api/unread); the result is marshalled back with GLib.idle_add and, when
there is something new, stored as `tab._comms_pending` — a short "[COMMS] …"
line. TerminalTab._on_task_idle_timeout injects it at the next quiet moment,
after pending rules and before the task auto-trigger.

Delivery state (operator view): after the line is fed into the terminal the
notifier reports the included message ids with POST /api/notified so the hub
can mark `notified_at`. Two operator controls ride on /api/unread:
  * muted → nothing is queued while the mute lasts
  * nudge → the line is injected immediately, idle or not

Repeat policy: the same unread set is re-announced after `repeat_after`
seconds if the agent still hasn't read it; a changed set is announced at once.
"""

from __future__ import annotations

import socket
import threading
import time

from gi.repository import GLib

from bterminal.comms import fleet, fleet_control, presence
from bterminal.comms.client import CommsClient, CommsClientError
from bterminal.comms.intro import build_notification


class CommsNotifier:
    # F2 (ZAD-062): domyślne wartości na klasie — testy budują notifier także bez pełnego __init__.
    paused = False
    _desired = None
    _desired_inflight = False
    _phase = None

    def __init__(self, tab, client: CommsClient, login: str,
                 interval: float = 5.0, repeat_after: float = 600.0):
        self.tab = tab
        self.client = client
        self.login = login
        self.interval = max(2.0, float(interval))
        self.repeat_after = float(repeat_after)
        self._timer_id = None
        self._inflight = False
        self._last_fingerprint = None
        self._last_notified_at = 0.0
        self._stopped = False
        # Exposed for the tab's Comms bar (phase C): last poll result + timing.
        self.last_unread: dict = {"dm": 0, "channel": 0, "senders": []}
        self.last_poll_at = 0.0
        self.last_error: str | None = None
        self.on_update = None   # callable(notifier) on the GTK thread after each poll
        # R64 (ZAD-037): obecność liczona ze stanu zakładki i wysyłana cyklicznie.
        self._presence_timer_id = None
        self._presence_inflight = False
        self._last_presence: str | None = None
        self.heartbeat_sec = presence.HEARTBEAT_SEC
        self.busy_window = presence.BUSY_WINDOW_SEC
        # Stan wstrzymania dla paska Comms: (od kiedy, ile sekund zostało).
        self.hold_reason: str | None = None
        # Wieża Floty F1 (ZAD-060): zużycie tokenów jedzie na doczepkę do
        # heartbeatu — co drugi obrót, czyli 60 s, bez drugiego wątku.
        # Stan wysyłki leży na dysku, nie w pamięci: po restarcie zakładki
        # delta musi być liczona od tego, co już poszło (kryt. 1).
        self._usage_path = fleet.state_path(login)
        self._usage_state: dict[str, dict] = fleet.load_state(self._usage_path)
        self._usage_turn = 0
        self._usage_host = socket.gethostname()
        # Wieża Floty F2 (ZAD-062): stan pożądany z hubu — co obrót heartbeatu, w wątku,
        # zastosowanie na wątku GTK (wpisy do PTY jak [COMMS]).
        self._desired: dict | None = None
        self._desired_inflight = False
        self.paused = False

    # ── lifecycle ────────────────────────────────────────────────────────

    def start(self) -> "CommsNotifier":
        if self._timer_id is None and not self._stopped:
            self._timer_id = GLib.timeout_add_seconds(int(self.interval), self._tick)
            self._tick()  # first poll right away
        if self._presence_timer_id is None and not self._stopped:
            self._presence_timer_id = GLib.timeout_add_seconds(
                max(5, int(self.heartbeat_sec)), self._presence_tick)
            self._presence_tick()   # pierwszy sygnał od razu, bez czekania 30 s
        return self

    def stop(self, final_status: str = presence.STATUS_OFFLINE) -> None:
        """Zatrzymuje pollery. `final_status` idzie do hubu od razu, żeby
        zamknięta zakładka nie świeciła zielono do wygaszenia po 90 s."""
        self._stopped = True
        if self._timer_id is not None:
            GLib.source_remove(self._timer_id)
            self._timer_id = None
        if self._presence_timer_id is not None:
            GLib.source_remove(self._presence_timer_id)
            self._presence_timer_id = None
        if final_status:
            self._send_presence(final_status, blocking=False)

    # ── obecność (R64 / ZAD-037) ─────────────────────────────────────────

    def presence_now(self) -> str:
        """Status zakładki tu i teraz — z żywego procesu i ruchu na terminalu."""
        tab = self.tab
        alive = bool(getattr(tab, "is_child_alive", lambda: True)())
        last_output = getattr(tab, "_last_content_change", 0.0) or None
        prompt_idle = not bool(getattr(tab, "_user_is_typing", False))
        return presence.presence_from_signals(
            alive, last_output, prompt_idle, time.monotonic(), self.busy_window,
        )

    def report_presence_now(self) -> None:
        """Natychmiastowy sygnał obecności — np. gdy proces agenta się skończył."""
        self._send_presence(self.presence_now())

    def _presence_tick(self) -> bool:
        if self._stopped:
            self._presence_timer_id = None
            return False
        status = self.presence_now()
        # Wysyłamy przy każdym sygnale (odświeża last_seen w hubie), ale
        # zmiana statusu ma pierwszeństwo — hub gasi po trzech cichych oknach.
        self._send_presence(status)
        self._usage_turn += 1
        if self._usage_turn % 2 == 0:
            self._send_usage()
        self._poll_desired()
        return True

    # ── Wieża Floty F2 (ZAD-062): stan pożądany → działania w zakładce ────────

    def _poll_desired(self) -> None:
        if self._desired_inflight:
            return
        self._desired_inflight = True

        def _run():
            try:
                d = self.client.fleet_desired(self.login)
            except CommsClientError:
                d = None
            GLib.idle_add(self._apply_desired, d)

        threading.Thread(target=_run, name="comms-fleet-desired", daemon=True).start()

    def _apply_desired(self, desired) -> bool:
        self._desired_inflight = False
        if self._stopped or not isinstance(desired, dict) or not desired.get("login"):
            return False
        acts = fleet_control.plan_actions(self._desired, desired)
        # F6: przejścia faz zmiany (warn/checkpoint/compact/off/work) — tylko przy zmianie fazy
        nowa_faza = desired.get("phase")
        if nowa_faza:
            acts += fleet_control.plan_phase_actions(self._phase, nowa_faza, desired.get("phase_end_at"),
                                                     desired.get("card"))
            self._phase = nowa_faza
        prev = self._desired
        self._desired = desired
        if not acts:
            if prev is None:
                self._report_applied(int(desired.get("version") or 0))
            return False
        error = ""
        try:
            for a in acts:
                if a["type"] == "pause":
                    self.paused = True
                    feed = getattr(getattr(self.tab, "terminal", None), "feed_child", None)
                    if callable(feed):
                        feed(b"\x1b")                        # Esc: przerwij bieżącą turę
                elif a["type"] == "resume":
                    self.paused = False
                elif a["type"] == "checkpoint":
                    self._save_checkpoint()
                elif a["type"] == "inject":
                    self.tab.queue_comms_notification(a["text"], force=bool(a.get("force")),
                                                      bypass_guard=bool(a.get("force")))
        except Exception as exc:                          # noqa: BLE001 — pomiar nie psuje zakładki
            error = f"{type(exc).__name__}: {exc}"
        self._report_applied(int(desired.get("version") or 0), error)
        self._fire_update()
        return False

    def _save_checkpoint(self) -> None:
        """Koniec zmiany (F6): identyfikator sesji CLI = nazwa pliku JSONL — do `--resume <id>` przy starcie."""
        try:
            reader = self._stats_reader()
            finder = getattr(reader, "_find_log_file", None)
            path = finder() if callable(finder) else None
        except Exception:                              # noqa: BLE001
            path = None
        sid = fleet.session_key(path) if path else ""
        cwd = getattr(self.tab, "project_dir", "") or getattr(getattr(self.tab, "ai_config", None) or {}, "get", lambda k, d="": d)("project_dir", "")

        def _run():
            try:
                self.client.fleet_checkpoint_set(host=self._usage_host, cwd=str(cwd or ""), claude_session_id=sid,
                                                 jsonl_path=str(path or ""), status="saved")
            except CommsClientError:
                pass
        threading.Thread(target=_run, name="comms-fleet-checkpoint", daemon=True).start()

    def _report_applied(self, version: int, error: str = "") -> None:
        def _run():
            try:
                import os
                self.client.fleet_applied(version, host=self._usage_host, pid=os.getpid(), error=error)
            except CommsClientError:
                pass
        threading.Thread(target=_run, name="comms-fleet-applied", daemon=True).start()

    def _send_usage(self) -> None:
        """Delta zużycia tokenów tej zakładki → hub (ZAD-060, kryt. 1).

        Wysyłamy wyłącznie liczby. Brak przyrostu = brak żądania, więc cicha
        zakładka nie generuje ruchu. Błąd sieci przemilczamy: raport zużycia
        nie może przeszkadzać w pracy ani zaśmiecać terminala.
        """
        try:
            sample = fleet.tab_sample(self._stats_reader(), self._provider())
        except Exception:                              # noqa: BLE001 — pomiar nie psuje zakładki
            return
        if not sample:
            return
        key = sample["session_id"]
        delta = fleet.usage_delta(self._usage_state.get(key), sample)
        if fleet.is_empty(delta):
            self._usage_state[key] = sample
            fleet.save_state(self._usage_path, {key: sample})
            return
        entry = {"session_id": key, "host": self._usage_host, "model": sample["model"], **delta}

        def _run():
            try:
                self.client.fleet_report_usage([entry])
                self._usage_state[key] = sample
                fleet.save_state(self._usage_path, {key: sample})
            except CommsClientError:
                pass                                    # spróbujemy za minutę

        threading.Thread(target=_run, name="comms-usage", daemon=True).start()

    def _stats_reader(self):
        bar = getattr(self.tab, "_stats_bar", None)
        return getattr(bar, "_reader", None) if bar is not None else None

    @staticmethod
    def _provider():
        from bterminal.providers import get_registry
        return get_registry().get("claude")

    def _send_presence(self, status: str, blocking: bool = False) -> None:
        if self._presence_inflight and not blocking:
            return
        self._presence_inflight = True

        def _run():
            try:
                self.client.heartbeat(status)
                self._last_presence = status
            except CommsClientError:
                pass
            finally:
                self._presence_inflight = False

        if blocking:
            _run()
            return
        threading.Thread(target=_run, name="comms-presence", daemon=True).start()

    # ── polling ──────────────────────────────────────────────────────────

    def _tick(self) -> bool:
        if self._stopped:
            self._timer_id = None
            return False
        if not self._inflight:
            self._inflight = True
            threading.Thread(target=self._worker, name="comms-notifier", daemon=True).start()
        return True

    def _worker(self) -> None:
        data, err = None, None
        try:
            data = self.client.unread()
        except CommsClientError as exc:
            err = exc.text
        GLib.idle_add(self._on_result, data, err)

    def _on_result(self, data, err) -> bool:
        self._inflight = False
        self.last_poll_at = time.monotonic()
        self.last_error = err
        if self._stopped:
            return False
        if data is not None:
            self.last_unread = data
        self._fire_update()
        if data is None:
            return False
        dm, ch = data.get("dm", 0), data.get("channel", 0)
        wake = {k: v for k, v in (data.get("wake") or {}).items() if v}
        mentions = tuple((c, w, p) for c, w, p in (data.get("mentions") or []))
        if not dm and not ch and not wake and not mentions:
            self._last_fingerprint = None
            return False
        if data.get("muted") or self.paused:
            return False                           # [FLEET] wstrzymany: bez kopert do odwołania
        fingerprint = (dm, ch, tuple((w, c) for w, c, _ in data.get("senders", [])),
                       tuple(sorted(wake.items())), mentions)
        now = time.monotonic()
        changed = fingerprint != self._last_fingerprint
        stale = (now - self._last_notified_at) >= self.repeat_after
        nudge = bool(data.get("nudge"))
        wake_request = data.get("wake_request")
        # Wybudzenie z panelu operatora omija strażnika pisania (PRB-002):
        # operator świadomie przerywa pracę agenta i czeka na potwierdzenie.
        bypass_guard = bool(wake_request and data.get("wake_force", True))
        if not changed and not stale and not nudge:
            return False
        text = build_notification(data, self.login)
        if not text:
            return False
        self._last_fingerprint = fingerprint
        self._last_notified_at = now
        ids = list(data.get("ids") or [])

        def _on_injected():
            self._report_notified(ids)
            if wake_request:
                self._ack_wake(wake_request)

        self.tab.queue_comms_notification(text, on_injected=_on_injected,
                                          force=nudge or bypass_guard,
                                          bypass_guard=bypass_guard)
        self._fire_update()
        return False

    def _ack_wake(self, request: str, result: str = "delivered") -> None:
        def _run():
            try:
                self.client.ack_wake(request, result)
            except CommsClientError:
                pass
        threading.Thread(target=_run, name="comms-wake-ack", daemon=True).start()

    def deliver_now(self) -> bool:
        """„Dostarcz teraz” z paska Comms — wstrzyknięcie mimo strażnika pisania."""
        return bool(self.tab.flush_comms_notification())

    def _report_notified(self, ids: list[str]) -> None:
        if not ids:
            return

        def _run():
            try:
                self.client.notified(ids)
            except CommsClientError:
                pass
        threading.Thread(target=_run, name="comms-notified", daemon=True).start()

    def _fire_update(self) -> None:
        cb = self.on_update
        if cb is not None:
            try:
                cb(self)
            except Exception:
                pass


def start_for_tab(tab) -> CommsNotifier | None:
    """Create + start a notifier for a tab that registered on the hub."""
    client = getattr(tab, "_comms_client", None)
    onboarding = getattr(tab, "_comms_onboarding", None)
    if client is None or not onboarding:
        return None
    existing = getattr(tab, "_comms_notifier", None)
    if existing is not None:
        existing.stop()
    notifier = CommsNotifier(tab, client, onboarding["login"]).start()
    tab._comms_notifier = notifier
    return notifier
