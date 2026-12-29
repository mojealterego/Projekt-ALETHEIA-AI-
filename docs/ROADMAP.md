# Roadmapa ALETHEIA

Zasada wykonania: punkt po punkcie, bez przeskakiwania warunków akceptacji. Zakończenie punktu wymaga kodu, testów i udokumentowanego wyniku. Statusy opisują stan repozytorium, nie deklaracje planowanej pracy.

## Etap 0 — repozytorium i inwentaryzacja

- [x] Potwierdzenie pustego repozytorium i gałęzi docelowej `main`.
- [x] Ustalenie granic trzech projektów źródłowych.
- [x] Udokumentowanie ograniczeń zaufania i ryzyk integracji.
- [x] Pierwszy commit oraz lokalny skrypt weryfikacyjny.

## Etap 1 — kontrakt wiedzy i Evidence Ledger

- [x] 1.1 Typy twierdzeń oraz statusów.
- [x] 1.2 Niezmienny rekord dowodowy.
- [x] 1.3 Kanonikalizacja danych i SHA-256 rekordu.
- [x] 1.4 Port repozytorium oddzielający domenę od infrastruktury.
- [x] 1.5 Pamięciowy magazyn append-only z blokadą współbieżności.
- [x] 1.6 Idempotencja i konflikt przy ponownym użyciu klucza.
- [x] 1.7 Pełny lokalny runner po dodaniu `migration_backup.py`: 210/210 testów, 100% pokrycia instrukcji i gałęzi (1 526 instrukcji, 580 gałęzi) na odtworzonym snapshotcie `main` `674a71a5f59e7517dbf5167b415e38ef9e270427`.
- [x] 1.8a Rejestr zaufanych weryfikatorów z przypiętymi kluczami publicznymi Ed25519.
- [x] 1.8b Podpisane atestacje obejmujące claim/input/artifact hash, wersję, build i wynik.
- [x] 1.8c Fail-closed autoryzacja statusów FORMALLY_CHECKED / INDEPENDENTLY_CHECKED / REFUTED.
- [x] 1.8d Zachowanie atestacji w ledgerze i ponowna weryfikacja podczas odczytu, także po reopen SQLite.
- [x] 1.8e Testy odmowy: nieznany podpisujący, obca wersja/build, zmienione twierdzenie, zły podpis, zależności wspólne i fałszywa koperta.
- [x] 1.9a Trwały adapter SQLite z WAL, transakcjami i unikalnym kluczem idempotencji.
- [x] 1.9b Kontrola wersji schematu i blokada UPDATE/DELETE na poziomie bazy.
- [x] 1.9c Test odtworzenia po ponownym otwarciu oraz wykrywania naruszonego payloadu.
- [x] 1.9d Zweryfikowany backup/restore SQLite do nowej ścieżki, bez nadpisywania istniejącego celu.
- [x] 1.9e Runner migracji wersjonowanych z SHA-256 checksumami i niezmienną historią.
- [x] 1.9f Migracja świeżej bazy v0→v3 oraz kontrolowane przyjęcie legacy v1/v2→v3.
- [x] 1.9g Walidacja schematu legacy, blokady historii, rollback błędnej migracji i testy uszkodzonej historii.
- [x] 1.9h Procedura migracji do przyszłych schematów, backup pre-migration i udokumentowany operator recovery.
  - [x] Implementacja kopii pre-migration w `BEGIN IMMEDIATE` z manifestem SHA-256.
  - [x] Przerwanie migracji w razie błędu tworzenia lub weryfikacji kopii.
  - [x] Restore kopii do nowej ścieżki z zachowaniem dokładnej wersji schematu.
  - [x] Ścisła walidacja manifestu: bezpieczna nazwa źródła, wersje schematu, UTC timestamp, niepusta i ciągła lista migracji oraz checksumy.
  - [x] CLI `scripts/recover_database.py` oraz testy manifestu, uszkodzenia pliku i odtworzenia.
  - [x] Pełny runner: 210/210 testów, 100% pokrycia instrukcji i gałęzi; osobny test CLI recovery potwierdza dokładną wersję schematu v1, rekordy, integralność SQLite i brak migracji przy odtwarzaniu.
- [x] 1.10a Podpisy Ed25519 poszczególnych atestacji weryfikatorów.
- [x] 1.10b1 Łańcuch zdarzeń SHA-256 z domenowo separowanym payloadem i genesis anchor.
- [x] 1.10b2 Atomowy append rekordu i linku łańcucha w jednej transakcji SQLite.
- [x] 1.10b3 Backfill historii v1/v2 podczas migracji schematu v3.
- [x] 1.10b4 Kanoniczny eksport audit JSON i niezależna weryfikacja poza bazą.
- [x] 1.10b5 Testy modyfikacji hashy, usunięcia wpisu, braku linku, replay i spójności adapterów.
- [ ] 1.10c Zewnętrzny root anchoring/transparency log, replay registry i rotacja kluczy.
  - [x] Kanoniczny `RootCheckpoint`: pozycja ledgeru, root/head hash, poprzedni anchor, key id, UTC timestamp i podpis Ed25519; hash checkpointu ma domenową separację.
  - [x] Port `AnchorRepository`, usługa `TransparencyAnchoringService`, adapter offline/in-memory i trwały SQLite anchor registry z anti-replay, append-only guards oraz rewalidacją całego łańcucha po reopen.
  - [x] Lifecycle kluczy ACTIVE/RETIRED/REVOKED, weryfikacja podpisów historycznych przed retired_at, fail-closed po revokacji i jawne `activate_recovery_key`; domenowa weryfikacja wymusza monotoniczną `ledger_sequence`.
  - [x] `WitnessReceipt` podpisany Ed25519, przypięty `WitnessTrustRegistry`, RFC 9162 Merkle inclusion i consistency proof oraz kontrola względem lokalnie przypiętego poprzedniego tree head.
  - [x] Port `TransparencyWitness`, `WitnessPublicationService` i generic `HttpTransparencyWitness`: HTTPS-only, exact-host allowlist, brak redirectów, bounded timeout/response, strict UTF-8/JSON, odmowa duplicate keys i sanitized transport errors.
  - [x] Trwały SQLite witness outbox v2: migracja v1→v2 z backfill checkpointów, receipts i tree-head history; stable idempotency key; single-flight per witness; FIFO bez przeskakiwania retry; lease recovery, ograniczony backoff i ręczne `retry_failed`.
  - [x] Serwis weryfikuje pełną receipt history przed kolejną wysyłką i wymaga ciągłego łańcucha anchorów; błędy lokalnej historii, błędny checkpoint order, transport i receipt mają osobne stany/kody błędów.
  - [x] Lokalny referencyjny witness HTTPS w testach E2E: rzeczywisty TLS/HTTP na loopback z walidacją certyfikatu, trwałym drzewem Merkle, idempotency key i podpisywaniem receipts; awaria po append przed HTTP response, restart SQLite, retry tego samego requestu i publikacja kolejnego checkpointu.
  - [ ] Podłączyć rzeczywisty, niezależny endpoint transparency witness; ustalić wersjonowany protokół dostawcy i uzyskać prawdziwy podpisany receipt E2E.
  - [ ] Niezależni witnesses/gossip/quorum i porównywanie tree heads między operatorami w celu wykrywania split-view/equivocation.
  - [ ] Re-anchor po kompromitacji: odzyskanie ostatniego korzenia z niezależnego świadka i rozpoczęcie nowej epoki; sama aktywacja recovery key nie przywraca wiarygodności historii podpisanej kluczem REVOKED.
  - [ ] Trusted timestamp, standby/backup signing keys, HSM/KMS oraz przetestowana procedura incident recovery.
  - [x] Testy obszaru witness: 54 metody (18 Merkle/receipt, 14 HTTP, 19 publication/outbox, 3 lokalny HTTPS E2E), w tym migracja v1→v2, rollback, single-flight z dwóch niezależnych połączeń, FIFO po kolejności enqueue, chain-gap rejection, błędny podpis checkpointu, uszkodzony podpis receipt w lokalnej historii, idempotency, restart procesu i utrata odpowiedzi po append. Testy są zapisane na `main`, ale nie zostały uruchomione pełnym runnerem na aktualnym HEAD.
  - [x] Dodano minimalny workflow `.github/workflows/verify.yml` jako ręczny fallback (`workflow_dispatch`), ze standardowym runnerem, uprawnieniami `contents: read`, bez sekretów i zewnętrznych akcji; workflow nie jest używany do automatycznego ani krytycznego odbioru.
  - [ ] GitHub Actions nie działa w tym repozytorium: runy `52148012344`, `52148409769`, `52148767802` i retry drugiego joba kończyły się przed pierwszym krokiem z `runner_id=0`, pustą nazwą runnera i `steps=[]`; brak logów wykonawcy. Nie traktować Actions jako bramki ani nie generować kolejnych pustych runów.
  - [x] Hardening aplikacyjny: wymagany keyring podpisów ledgeru, walidacja całej historii checkpointów, izolacja od proxy środowiskowych, TLS 1.2+, FIFO według rowid oraz osobna klasyfikacja uszkodzenia lokalnego receipt history.
  - [ ] Uruchomić lokalnie `sh scripts/verify.sh` na aktualnym `main` (352 metody testowe), naprawić błędy i uzyskać 100% statement/branch coverage; do czasu rzeczywistego uruchomienia wynik pozostaje nieznany.

- [x] 1.11a Dozwolone statusy początkowe OPEN / BLOCKED / CONDITIONAL.
- [x] 1.11b Jawny graf przejść statusów, bez dowolnych skoków i regresji.
- [x] 1.11c Niezmienna tożsamość twierdzenia przez claim_hash.
- [x] 1.11d Terminalność REFUTED oraz wymaganie atestacji dla stanów podniesionego zaufania.
- [x] 1.11e Idempotentne create/transition retries i testy negatywne.
- [x] 1.11f Transakcyjny compare-and-append/CAS w SQLite, z kontrolą expected event hash.
- [x] 1.11g Test równoległego zapisu przez dwa niezależne połączenia do tej samej bazy; dokładnie jeden zapis zwycięża.
- [ ] 1.11h Testy wieloprocesowe na osobnych procesach systemowych i długotrwały test obciążeniowy writer contention.

## Etap 2 — Problem Compiler i wspólny format zadań

- [ ] Kanoniczny model zadania, teorii, zakresu i warunków stopu.
- [ ] Parsowanie danych wejściowych i walidacja granic.
- [ ] Idempotentny plan wykonania i jego hash.
- [ ] Tryb lokalny oraz serializacja do replay.
- [ ] Testy parsera, fuzzing i testy błędnych/niekompletnych danych.

## Etap 3 — adaptery źródeł wiedzy

- [x] Katalog adapterów matematycznych oparty na katalogu użytkownika oraz wersjonowany JSON Schema manifestu narzędzia.
- [x] Domena `ValidatedMathematicalToolManifest`: ścisły JSON parser, walidacja wersji 1, canonical JSON/SHA-256, duplicate-key/Unicode/finite-number checks, HTTPS i provenance, path traversal protection, snapshot completeness, command argv limits, trust no-promotion i licensing evidence; manifest jest deklaratywny i nie uruchamia narzędzia.
- [x] 34 metody testowe walidatora manifestu (w tym JSON Schema i negatywne fixtures) zapisane; nieuruchomione na bieżącym HEAD.
- [x] MathematicalToolManifestRegistry: zapis pełnego manifestu do Evidence Ledger jako EvidenceRecord ze statusem OPEN, bez atestacji i promocji zaufania.
- [x] Deterministyczny idempotency key z SHA-256 manifestu; replay zwraca oryginalny event po reopen i przy innym registered_at; obca kolizja klucza jest odrzucana.
- [x] 10 testów rejestracji: OPEN, pełne metadane, invalid input, idempotent replay, różne wersje, kolizja, malformed metadata, współbieżność i SQLite reopen; testy zapisane, ale nieuruchomione.
- [ ] Uruchomić testy manifestu i pełny runner na aktualnym checkoutcie; potwierdzić zgodność walidatora z JSON Schema 2020-12.
- [x] Domenowy `GitRepositorySnapshot`: weryfikacja pełnego drzewa Git z poprawnym nagłówkiem obiektu, SHA-1 root/subtree i SHA-1 wybranych Git blobów; liniowa kontrola katalogów nadrzędnych, limit głębokości ścieżki 128, odmowa truncation, duplicate paths, traversal, symlinków i gitlinków.
- [x] `FilesystemArtifactStore`: niezmienny magazyn SHA-256, atomowy zapis bez nadpisywania, ponowna kontrola odczytu, limity, ochrona symlinków i prywatne uprawnienia.
- [x] `GitHubRepositorySourceAdapter`: read-only HTTPS API, pełny commit SHA, recursive tree bez truncation, pobieranie wybranych blobów po Git SHA, ponowne lokalne obliczenie tree/blob SHA, strict JSON/base64, brak proxy/redirectów, TLS 1.2+, token tylko ze zmiennej środowiskowej i limity odpowiedzi/plików/bajtów.
- [x] `RepositorySnapshotImporter`: allowlista przed pobraniem, jawna selekcja plików, dokładna zgodność hydrated blob set, persist SHA-256 i idempotentny `EvidenceRecord` w Evidence Ledger ze statusem `OPEN`.
- [x] Profil NME i `NewMathEngineSourceImportService`: pinowanie owner/repository/commit, ogólne prefiksy `README.md`, `releases/`, `src/`, 64 pliki, 2 MiB na plik, 8 MiB łącznie, 10 000 wpisów drzewa, odrzucanie ścieżek przed requestem.
- [x] CLI `aletheia-import-nme`: lokalny SQLite ledger i content-addressed store, token z `GITHUB_TOKEN`/`GH_TOKEN`, brak sekretów w argv/logach, JSON wynik, idempotent replay, bez wykonywania kodu źródłowego.
- [x] 79 metod testów importu (19 Git snapshot, 10 store, 21 GitHub adapter, 12 importer, 11 NME profile/service, 6 CLI) zapisanych; nieuruchomione.
- [ ] Uruchomić 79 testów importu i pełny `sh scripts/verify.sh` na aktualnym checkoutcie (431 metod), naprawić błędy i uzyskać 100% statement/branch coverage.
- [ ] Wykonać rzeczywisty import wybranego snapshotu w lokalnym środowisku użytkownika z autoryzowanym tokenem; sprawdzić lokalny SQLite `OPEN`, liczbę artefaktów, SHA-256 i idempotentny replay.
- [ ] Ustalić licencję i prawo redystrybucji źródła, zweryfikować runtime/toolchain/build fingerprint.
- [ ] Adapter NME proof certificate i Lean kernel replay; brak automatycznej promocji statusu.
- [ ] Adapter New-Math-Engine z kontrolą wersji, manifestów celów, certyfikatów i replay.
- [ ] Adapter TRS/Problemy-milenijne z typowaniem wyników skończonych, numerycznych, warunkowych, kontrprzykładów i problemów otwartych.
- [ ] Adapter taksonomii Matematyka/MSC2020 z jawnym rozróżnieniem kodów MSC i poziomów autorskich.
- [ ] Importer datasetów/benchmarków z provenance, splitami, licencją i deduplikacją; dataset nie podnosi statusu dowodu.
- [ ] Testy kontraktowe, fixtures i symulacje awarii/offline, błędnych hashy, brakujących artefaktów i path traversal.
- [ ] Brak automatycznej promocji statusu przy niepełnym artefakcie.

## Etap 4 — Proof Core

- [ ] Wspólny kontrakt FormalProofArtifact i port weryfikatora formalnego.
- [ ] Izolacja procesu, limity CPU/pamięci/czasu, allowlist wejść i sandbox.
- [ ] Adapter Lean 4 + przypięty Mathlib4/toolchain; akceptacja wyłącznie po kernel replay.
- [ ] Adapter Rocq + MathComp jako niezależny backend, osobny toolchain i testy kontraktowe.
- [ ] Niezależne replay i weryfikacja skrótów artefaktów.
- [ ] Testy soundness granic adaptera, negatywne fixtures i dowód, że generator nie może sam zatwierdzić wyniku.

## Etap 5 — Discovery i Adversarial Research

- [ ] Generator hipotez z rozdzieleniem od statusu prawdy.
- [ ] Generator kontrprzykładów i prób falsyfikacji.
- [ ] Rejestr założeń, zależności i luk.
- [ ] Ocena niezależności modeli/weryfikatorów.
- [ ] Kontrolowane eksperymenty numeryczne i raport niepewności.

## Etap 6 — orkiestracja i interfejs odpowiedzi

- [ ] Planner i kolejka zadań.
- [ ] Stany Idle/Loading/Success/Empty/Error dla interfejsów.
- [ ] Proof-Carrying Answer z cytowanym źródłem i ograniczeniami.
- [ ] API/CLI, uprawnienia, audyt i redakcja sekretów.
- [ ] Telemetria p50/p95/p99, pamięć i koszty obliczeń.

## Etap 7 — gotowość produkcyjna

- [ ] Trwałość, kopie, odtwarzanie, migracje i testy awarii.
- [ ] Własny lokalny runner CI, macierz wersji i raport pokrycia krytycznej logiki.
- [ ] Testy integracyjne, E2E, współbieżności, injection i chaos.
- [ ] Polityka aktualizacji backendów i rollback.
- [ ] Przegląd bezpieczeństwa i jawna lista pozostałych ryzyk.

## Kryterium ukończenia

Punkt nie jest ukończony przez samo dodanie pliku lub klasy. Wymaga działającej implementacji, testu pozytywnego, testów negatywnych i brzegowych, dokumentacji kontraktu oraz odtwarzalnego wyniku weryfikacji. Etap produkcyjny dodatkowo wymaga testów integracyjnych i symulacji awarii.
