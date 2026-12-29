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
    aletheia-import-nme --help

Importowanie przypiętych źródeł opisuje [runbook](docs/REPOSITORY_IMPORTER.md). CLI wymaga pełnego commit SHA, jawnej listy ścieżek i tokenu odczytu w zmiennej środowiskowej `GITHUB_TOKEN` lub `GH_TOKEN`; sekretu nie przekazuje się w argumentach.

Weryfikacja działa lokalnie i nie wymaga zewnętrznej infrastruktury. Skrypt zawsze uruchamia pomiar branch coverage i wymaga 100% pokrycia instrukcji oraz gałęzi; brak pakietu coverage jest błędem konfiguracji i nie może dać pozornego sukcesu.

Ostatni potwierdzony pełny przebieg `sh scripts/verify.sh` wykonano na odtworzonym snapshotcie `main` `cf748777d6054a74bfffc1743c39f6fb014debd4`: **252/252 testów, 100% pokrycia instrukcji i 100% gałęzi** (2 029 instrukcji, 768 gałęzi). Test `test_operator_recovery_cli_restores_exact_legacy_version` sprawdza CLI recovery, dokładną wersję schematu v1, rekord i `integrity_check=ok`.

Po poprzednim potwierdzonym przebiegu dodano lokalną implementację witness: podpisane receipts, Merkle inclusion/consistency verification, HTTPS adapter i SQLite outbox v2. Aktualny `main` zawiera **431 metod testowych w 25 modułach**: 54 testy witness, 44 testy manifestów i 79 testów ścieżki importu źródeł (19 Git tree/blob, 10 filesystem artifact store, 21 GitHub source adapter, 12 repository importer, 11 profil NME i serwis, 6 CLI). `ValidatedMathematicalToolManifest` zapewnia ścisły JSON parser, kanoniczny JSON i SHA-256, kontrolę duplicate keys/Unicode/NaN, HTTPS-only source/licence URI, zgodność owner/repo, bezpieczne ścieżki artefaktów, kompletność snapshotów, limity wykonania i zakaz promocji zaufania z manifestu. `MathematicalToolManifestRegistry` zapisuje pełny manifest jako metadane EvidenceRecord ze statusem `OPEN` i deterministycznym replay.

`RepositorySnapshotImporter` weryfikuje pełne drzewo Git, ponownie oblicza Git tree i Git blob SHA, zapisuje wybrane bloby w niezmiennym magazynie SHA-256 i rejestruje snapshot w Evidence Ledger jako `OPEN`. Kontrola rodziców drzewa działa liniowo przez indeks ścieżek, a maksymalna głębokość ścieżki wynosi 128 segmentów. Adapter GitHub pobiera wyłącznie przypięty commit SHA, bez proxy i redirectów, z TLS 1.2+, tokenem wyłącznie ze zmiennej środowiskowej oraz limitami liczby plików i bajtów. Profil NME wymaga jawnego wyboru plików i sprawdza allowlistę przed żądaniami sieciowymi. CLI `aletheia-import-nme` zapisuje lokalny ledger i artefakty; nie wykonuje importowanych plików.

Pełny `scripts/verify.sh` nie został uruchomiony na bieżącym HEAD, więc wynik 252/252 i coverage 100% dotyczy wyłącznie wcześniejszego snapshotu; **177 później dodanych metod** i obecny kod nie mają potwierdzonego PASS. GitHub Actions nie jest używany jako ścieżka weryfikacji: cztery joby (`52148012344`, `52148409769`, `52148767802` i ponowienie joba) kończyły się przed pierwszym krokiem z `runner_id=0`, pustą nazwą runnera i `steps=[]`. Workflow `.github/workflows/verify.yml` jest wyłącznie ręcznym fallbackiem (`workflow_dispatch`), bez automatycznych runów na push. Lokalny `git clone` nadal blokuje DNS, więc bieżące testy pozostają nieuruchomione. Test lokalnego HTTPS witness jest referencyjnym symulatorem, nie potwierdzeniem integracji z publicznym ani niezależnym dostawcą.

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
- [Katalog adapterów matematycznych](docs/MATHEMATICAL_ADAPTER_CATALOG.md)
- [Import przypiętych źródeł i CLI NME](docs/REPOSITORY_IMPORTER.md)
- [JSON Schema manifestu narzędzia matematycznego](schemas/mathematical-tool-manifest.schema.json)
- [Roadmapa](docs/ROADMAP.md)
- [Model zagrożeń](docs/SECURITY_MODEL.md)
- [Polityka pochodzenia i statusów](docs/VERIFICATION_POLICY.md)

## Odzyskiwanie bazy przed migracją

Każda aktualizacja starszego pliku SQLite najpierw tworzy kopię i manifest .manifest.json. Jeżeli kopia nie może zostać zweryfikowana, migracja nie rozpoczyna zmian schematu. Przywracanie wykonuje się do nowej ścieżki:

    python scripts/recover_database.py --backup /ścieżka/do/kopii.sqlite3 --destination /ścieżka/do/odzyskanej.sqlite3

Operator otrzymuje wynik JSON z wersją schematu i integrity_check. Odtworzona baza zachowuje pierwotną wersję — skrypt nie uruchamia migracji.

## Status

Wersja robocza fundamentu: 0.1.0. SQLite zapewnia lokalną trwałość, wersjonowane migracje i zweryfikowany backup/restore; zdarzenia są łączone SHA-256 i eksportowane do niezależnego audytu. Rejestr weryfikatorów używa podpisów Ed25519. To nadal nie jest rozproszony ledger ani produkcyjna infrastruktura kluczy. SQLite compare-and-append serializuje przejścia między niezależnymi połączeniami; adapter pamięciowy pozostaje ograniczony do jednego procesu. Brakuje zewnętrznego zakotwiczenia korzenia, rotacji i unieważniania kluczy, zaufanego czasu atestacji oraz pełnej obsługi odzyskiwania kluczy.
