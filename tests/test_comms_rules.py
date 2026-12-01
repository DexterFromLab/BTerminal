"""Reguły postów na hubie — bterminal/comms/rules.py (ZAD-061, README §6a).

Sprawdzenia są czystymi funkcjami, więc testy nie potrzebują bazy ani serwera. Każdy
test pilnuje jednej reguły z §6a i — tam, gdzie reguła odrzuca — tego, że komunikat mówi
CO ZROBIĆ, a nie tylko „nie wolno": odrzucony post ma uczyć formatu.
"""

from bterminal.comms.rules import (
    PostContext, check_post, has_artifact, mention_count, mentioned_logins,
)

LOGINY = frozenset({"architekt", "programista", "programista2", "tester", "devops"})


def ctx(**kw) -> PostContext:
    kw.setdefault("login", "programista2")
    kw.setdefault("known_logins", LOGINY)
    return PostContext(**kw)


# ── p. 2: limit długości ──────────────────────────────────────────────────

def test_post_ponad_limit_odrzucony_z_adresem_dla_dluzszej_tresci():
    problem = check_post("[ZAD-061] " + "x" * 1300, ctx(channel="zadania", thread="ZAD-061"))
    assert problem and "1200" in problem
    assert "repo" in problem and "docs/" in problem          # mówi, gdzie przenieść treść


def test_post_dokladnie_na_limicie_przechodzi():
    assert check_post("x" * 1200, ctx(channel="zadania", thread="ZAD-061", max_chars=1200)) is None


def test_limit_jest_parametrem_nie_stala():
    tresc = "x" * 300
    assert check_post(tresc, ctx(channel="zadania", max_chars=200)) is not None
    assert check_post(tresc, ctx(channel="zadania", max_chars=400)) is None


# ── p. 3: wzmianki ────────────────────────────────────────────────────────

def test_trzy_wzmianki_odrzucone_i_wymienione():
    problem = check_post("[ZAD-061] @programista @tester @devops proszę", ctx(channel="zadania"))
    assert problem and "@programista" in problem and "@devops" in problem
    assert "do: @login" in problem


def test_dwie_wzmianki_przechodza():
    assert check_post("[ZAD-061] do: @tester i @devops", ctx(channel="zadania")) is None


def test_nieistniejacy_login_i_adres_pocztowy_nie_sa_wzmianka():
    # Gdyby liczyć każde „@słowo", adres pocztowy i @media w CSS podbijałyby licznik.
    assert mentioned_logins("pisz na mail@devops albo @nikt-taki", LOGINY) == []
    assert check_post("[ZAD-061] @tester, @devops, mail@programista, @nikt", ctx(channel="zadania")) is None


def test_ta_sama_wzmianka_dwa_razy_liczy_sie_raz():
    assert mentioned_logins("@tester i jeszcze raz @tester", LOGINY) == ["tester"]


# ── p. 3: architekt tylko z prefiksem ─────────────────────────────────────

def test_wolanie_architekta_bez_prefiksu_odrzucone():
    problem = check_post("[ZAD-061] @architekt co myślisz?", ctx(channel="zadania"))
    assert problem and "DECYZJA:" in problem and "BLOKADA:" in problem


def test_wolanie_architekta_z_decyzja_przechodzi():
    assert check_post("[ZAD-061] do: @architekt · DECYZJA: A) tak B) nie",
                      ctx(channel="zadania")) is None


def test_wolanie_architekta_z_blokada_przechodzi():
    assert check_post("[ZAD-061] BLOKADA: brak tokena · @architekt", ctx(channel="zadania")) is None


def test_architekt_dwa_razy_odrzucony_nawet_z_prefiksem():
    problem = check_post("[ZAD-061] DECYZJA: A/B · @architekt, powtarzam @architekt",
                         ctx(channel="zadania"))
    assert problem and "raz" in problem


def test_post_bez_wolania_architekta_nie_potrzebuje_prefiksu():
    assert check_post("[ZAD-061] STATUS: gotowe", ctx(channel="zadania")) is None
    assert mention_count("[ZAD-061] STATUS: gotowe", "architekt") == 0


# ── p. 5: jeden ZAD = jeden kanał, #bledy tylko zgłoszenia ────────────────

def test_bledy_bez_tagu_zgloszenia_odrzucone():
    problem = check_post("[ZAD-061] zwykły meldunek", ctx(channel="bledy", thread="ZAD-061"))
    assert problem and "#zadania" in problem


def test_bledy_przyjmuje_zgloszenie_bk_i_prb():
    assert check_post("[ZAD-061][B2] pole puste", ctx(channel="bledy", thread="ZAD-061")) is None
    assert check_post("[PRB-018] miernik mierzy węziej", ctx(channel="bledy")) is None


def test_ten_sam_zad_na_drugim_kanale_odrzucony():
    ogon = [("tester", "[ZAD-061] pierwszy", "zadania")]
    problem = check_post("[ZAD-061] drugi", ctx(channel="decyzje2", thread="ZAD-061", tail=ogon))
    assert problem and "#zadania" in problem


def test_dziennik_decyzji_jest_zwolniony_z_jednego_kanalu():
    # #decyzje to wpis [D-…] przy numerze ZAD (§6a p. 7), a nie druga rozmowa o zadaniu.
    ogon = [("tester", "[ZAD-061] pierwszy", "zadania")]
    assert check_post("[ZAD-061] DECYZJA: A · @architekt",
                      ctx(login="architekt", channel="decyzje", thread="ZAD-061", tail=ogon)) is None
    ogon_z_decyzji = [("architekt", "[ZAD-061] D-1", "decyzje")]
    assert check_post("[ZAD-061] STATUS: plan",
                      ctx(channel="zadania", thread="ZAD-061", tail=ogon_z_decyzji)) is None


# ── p. 4: reguła dwóch rund ───────────────────────────────────────────────

def wymiana(*tresci, a="programista2", b="tester", kanal="zadania"):
    """Ogon A-B-A-B z podanymi treściami."""
    autorzy = [a, b, a, b]
    return [(autorzy[i], tresci[i], kanal) for i in range(4)]


def test_po_dwoch_wymianach_bez_artefaktu_trzecia_wiadomosc_odrzucona():
    ogon = wymiana("[ZAD-061] raz", "[ZAD-061] dwa", "[ZAD-061] trzy", "[ZAD-061] cztery")
    problem = check_post("[ZAD-061] piąte zdanie o tym samym",
                         ctx(channel="zadania", thread="ZAD-061", tail=ogon))
    assert problem and "DECYZJA: @architekt" in problem


def test_artefakt_w_ogonie_zeruje_regule():
    ogon = wymiana("[ZAD-061] raz", "[ZAD-061] PR #69", "[ZAD-061] trzy", "[ZAD-061] cztery")
    assert check_post("[ZAD-061] piąte", ctx(channel="zadania", thread="ZAD-061", tail=ogon)) is None


def test_post_ktory_sam_niesie_artefakt_przechodzi():
    ogon = wymiana("[ZAD-061] raz", "[ZAD-061] dwa", "[ZAD-061] trzy", "[ZAD-061] cztery")
    assert check_post("[ZAD-061] poprawka bterminal/comms/rules.py",
                      ctx(channel="zadania", thread="ZAD-061", tail=ogon)) is None
    assert check_post("[ZAD-061] poprawka 40efbf8",
                      ctx(channel="zadania", thread="ZAD-061", tail=ogon)) is None


def test_eskalacja_do_architekta_jest_dozwolonym_wyjsciem():
    ogon = wymiana("[ZAD-061] raz", "[ZAD-061] dwa", "[ZAD-061] trzy", "[ZAD-061] cztery")
    assert check_post("[ZAD-061] DECYZJA: A) zostaje B) zmieniamy · @architekt",
                      ctx(channel="zadania", thread="ZAD-061", tail=ogon)) is None


def test_trzeci_agent_w_ogonie_nie_jest_dwiema_wymianami():
    ogon = [("programista2", "a", "zadania"), ("tester", "b", "zadania"),
            ("devops", "c", "zadania"), ("tester", "d", "zadania")]
    assert check_post("[ZAD-061] piąte", ctx(channel="zadania", thread="ZAD-061", tail=ogon)) is None


def test_dwa_posty_pod_rzad_tego_samego_autora_to_nie_wymiana():
    ogon = [("programista2", "a", "zadania"), ("programista2", "b", "zadania"),
            ("tester", "c", "zadania"), ("programista2", "d", "zadania")]
    assert check_post("[ZAD-061] piąte", ctx(channel="zadania", thread="ZAD-061", tail=ogon)) is None


def test_posty_architekta_nie_licza_sie_do_wymiany():
    # Architekt rozstrzyga wątek, więc jego wejście nie jest jedną ze dwóch stron sporu.
    ogon = [("programista2", "a", "zadania"), ("architekt", "DECYZJA: A", "zadania"),
            ("tester", "c", "zadania"), ("programista2", "d", "zadania"),
            ("tester", "e", "zadania")]
    assert check_post("[ZAD-061] szóste", ctx(channel="zadania", thread="ZAD-061", tail=ogon)) is not None


def test_agent_spoza_pary_moze_pisac_po_dwoch_wymianach():
    ogon = wymiana("[ZAD-061] raz", "[ZAD-061] dwa", "[ZAD-061] trzy", "[ZAD-061] cztery")
    assert check_post("[ZAD-061] wchodzę z trzeciej strony",
                      ctx(login="devops", channel="zadania", thread="ZAD-061", tail=ogon)) is None


# ── artefakty ─────────────────────────────────────────────────────────────

def test_co_jest_artefaktem():
    assert has_artifact("PR #69")
    assert has_artifact("commit 40efbf8")
    assert has_artifact("bterminal/comms/rules.py")
    assert has_artifact("zmiana w tests/test_comms_db.py:1120")
    assert not has_artifact("zgadzam się i dokładam jedno zdanie")
    assert not has_artifact("mediana 5931,84 zł/m²")


def test_artefakt_nie_jest_przypadkowym_slowem_ani_adresem():
    assert not has_artifact("wybieram opcję #2 z listy")
    assert not has_artifact("deadbeef jako nazwa")
    assert not has_artifact("acceded to the plan")
    assert not has_artifact("zobacz https://git.example.com/zespol/projekt/pulls/12")
    assert not has_artifact("napisz do jan.kowalski@firma.pl/x.py")
    assert has_artifact("PR #12 otwarty")
    assert has_artifact("hash 3b08210 wypchnięty")
    assert has_artifact("plik engine/app/operat.py zmieniony")
