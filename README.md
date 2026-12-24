# ALETHEIA — Proof-Carrying Intelligence Fabric

ALETHEIA ma przekształcać wynik systemu AI z odpowiedzi tekstowej w **audytowalny obiekt wiedzy**: twierdzenie, jawne założenia, źródła, artefakty dowodowe, status weryfikacji i możliwość odtworzenia procesu.

Najważniejsza zasada projektu:

> Model może zaproponować twierdzenie. O statusie twierdzenia rozstrzygają jawne kryteria i niezależne weryfikatory — nigdy sama pewność wypowiedzi modelu.

## Stan repozytorium

To repozytorium jest docelowym miejscem rozwoju ALETHEIA. Prace są prowadzone na main; nie zakładamy scalania trzech projektów źródłowych w jeden kod.

Pierwszy pionowy wycinek obejmuje:
- niezmienny, typowany rekord dowodowy;
- deterministyczną serializację, kanoniczny JSON i SHA-256;
- interfejs repozytorium oddzielający domenę od infrastruktury;
- pamięciowy adapter do symulacji i testów;
- trwały adapter SQLite w trybie WAL, z transakcjami i wersjonowanymi migracjami v0→v3;
- blokady SQL UPDATE/DELETE, checksumy migracji, kontrolę migracji v1/v2→v3 i odtworzenie po ponownym otwarciu;
- zweryfikowane kopie SQLite oraz odtworzenie do nowej ścieżki bez nadpisywania istniejących plików;
- kopia pre-migration z manifestem SHA-256, tworzona przez runner przed pierwszą zmianą schematu;
- operator CLI do odtworzenia dokładnej wersji kopii bez automatycznego uruchamiania migracji;
- globalny łańcuch hashy SHA-256, powiązanie linków z rekordami bazowymi, canonical JSON audit export i niezależny verifier eksportu;
- podpisane poświadczenia Ed25519 wiążące twierdzenie, wejście, artefakt i build weryfikatora;
- fail-closed rejestr zaufanych weryfikatorów oraz ponowna walidacja podpisów przy odczycie ledgeru;
- jawny automat stanów twierdzenia, niezmienność tożsamości hipotezy, terminalny status REFUTED i transakcyjny compare-and-append dla wielu połączeń;
- testy pozytywne, negatywne, awaryjne, migracji i współbieżności; po dodaniu modułu kopii wymagane jest ponowne uruchomienie lokalnego runnera i potwierdzenie pokrycia.

## Granice zaufania

- CONJECTURE, NUMERICAL, EXACT_FINITE, INTERVAL_CERTIFIED i THEOREM są odrębnymi typami twierdzeń; nie wolno utożsamiać obliczenia skończonego z dowodem ogólnym.
- FORMALLY_CHECKED, INDEPENDENTLY_CHECKED i REFUTED wymagają podpisanych poświadczeń z przypiętych kluczy publicznych Ed25519; domyślna konfiguracja odrzuca te statusy.
- Analogiczne relacje, korelacje numeryczne i hipotezy warunkowe nie stają się implikacjami logicznymi.
- Zmiana statusu ma być nowym zdarzeniem w ledgerze, a nie nadpisaniem historii.

## Szybki start

Wymagany jest Python 3.11 lub nowszy. Zależność kryptograficzna Ed25519 i narzędzia deweloperskie instalują się z pakietu projektu.

    python -m pip install -e '.[dev]'
    sh scripts/verify.sh

Weryfikacja działa lokalnie i nie wymaga zewnętrznej infrastruktury. Skrypt zawsze uruchamia pomiar branch coverage i wymaga 100% pokrycia instrukcji oraz gałęzi; brak pakietu coverage jest błędem konfiguracji i nie może dać pozornego sukcesu.

Ostatnia weryfikacja (2026-12-13): sh scripts/verify.sh na odtworzonym snapshotcie main 674a71a5f59e7517dbf5167b415e38ef9e270427 — **210/210 testów, 100% pokrycia instrukcji i 100% gałęzi** (1 526 instrukcji, 580 gałęzi). Test test_operator_recovery_cli_restores_exact_legacy_version dodatkowo potwierdza odtworzenie CLI, wersję schematu v1, zgodność rekordu i integrity_check=ok. Środowisko nie mogło wykonać git clone z powodu DNS, więc weryfikacja była przeprowadzona na lokalnie odtworzonym snapshotcie plików pobranych z main; nie jest to potwierdzenie GitHub Actions.

## Układ

    src/aletheia/
      domain/          # typy i niezmienne reguły domenowe
      application/     # przypadki użycia, cykl życia twierdzeń i porty
      infrastructure/  # adaptery pamięciowy i SQLite
    tests/             # testy logiki krytycznej i trwałości
    docs/              # architektura, granice integracji, roadmapa, bezpieczeństwo
    scripts/           # lokalna weryfikacja

## Dokumentacja

- [Architektura i kontrakty](docs/ARCHITECTURE.md)
- [Granice integracji z projektami źródłowymi](docs/INTEGRATION_BOUNDARIES.md)
- [Audyt integracji matematycznej — 2026-12-24](docs/MATHEMATICAL_INTEGRATION_AUDIT_2026-12-24.md)
- [Roadmapa](docs/ROADMAP.md)
- [Model zagrożeń](docs/SECURITY_MODEL.md)
- [Polityka pochodzenia i statusów](docs/VERIFICATION_POLICY.md)

## Odzyskiwanie bazy przed migracją

Każda aktualizacja starszego pliku SQLite najpierw tworzy kopię i manifest .manifest.json. Jeżeli kopia nie może zostać zweryfikowana, migracja nie rozpoczyna zmian schematu. Przywracanie wykonuje się do nowej ścieżki:

    python scripts/recover_database.py --backup /ścieżka/do/kopii.sqlite3 --destination /ścieżka/do/odzyskanej.sqlite3

Operator otrzymuje wynik JSON z wersją schematu i integrity_check. Odtworzona baza zachowuje pierwotną wersję — skrypt nie uruchamia migracji.

## Status

Wersja robocza fundamentu: 0.1.0. SQLite zapewnia lokalną trwałość, wersjonowane migracje i zweryfikowany backup/restore; zdarzenia są łączone SHA-256 i eksportowane do niezależnego audytu. Rejestr weryfikatorów używa podpisów Ed25519. To nadal nie jest rozproszony ledger ani produkcyjna infrastruktura kluczy. SQLite compare-and-append serializuje przejścia między niezależnymi połączeniami; adapter pamięciowy pozostaje ograniczony do jednego procesu. Brakuje zewnętrznego zakotwiczenia korzenia, rotacji i unieważniania kluczy, zaufanego czasu atestacji oraz pełnej obsługi odzyskiwania kluczy.
