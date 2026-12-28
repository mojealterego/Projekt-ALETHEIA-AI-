# Architektura ALETHEIA

## Cel

ALETHEIA jest warstwą orkiestracji i oceny wiedzy. Nie jest kolejnym modelem językowym i nie traktuje zgodności odpowiedzi wielu modeli jako dowodu. Generatory tworzą kandydatów; jawne, wersjonowane weryfikatory oceniają artefakty; ledger zachowuje historię.

## Zasady niezmienne

1. **Twierdzenie jest typowane.** Definicja, założenie, hipoteza, wynik skończony, wynik numeryczny, certyfikat przedziałowy, analogia i twierdzenie ogólne to różne kategorie.
2. **Status nie wynika z tonu.** Model nie może sam nadać twierdzeniu statusu dowiedzionego.
3. **Dowód jest odtwarzalny.** Artefakt musi wskazywać wersję narzędzia, wejście, parametry, skróty i wynik weryfikacji.
4. **Historia jest append-only.** Korekta i zmiana statusu tworzą nowe zdarzenie; nie nadpisują starego.
5. **Brak dowodu nie jest dowodem fałszu.** Statusy OPEN, BLOCKED i CONDITIONAL nie są zamienne.
6. **Niezależność musi być realna.** Dwa adaptery używające tego samego jądra nie są automatycznie niezależnymi weryfikatorami.
7. **Offline-first.** Krytyczna logika działa lokalnie; sieć jest adapterem, a nie warunkiem poprawności domeny.

## Warstwy

- **Domain** — niezmienne typy twierdzeń i dowodów, kanonikalizacja, reguły przejść statusów.
- **Application** — przypadki użycia, polityki akceptacji, porty repozytoriów i weryfikatorów.
- **Infrastructure** — magazyny, adaptery modeli i silników dowodowych, kolejki, telemetria.
- **Interfaces** — CLI/API/UI; nie mogą omijać polityk aplikacyjnych.

Zależności kierują się do domeny. Domena nie importuje frameworków, sieci, baz danych ani SDK modeli.

## Model przepływu

1. Problem Compiler normalizuje żądanie do wersjonowanej reprezentacji zadania.
2. Planner tworzy plan rozwiązywania i jawne warunki stopu.
3. Generatory dostarczają hipotezy lub kandydatów odpowiedzi.
4. Adapters normalizują ślady obliczeń i dowodów do wspólnego kontraktu.
5. Adversarial Engine próbuje znaleźć kontrprzykład, lukę założeń albo błąd zakresu.
6. Weryfikatory niezależne sprawdzają artefakty w obrębie jasno określonej teorii.
7. Policy Engine wyznacza dopuszczalny status.
8. Evidence Ledger zapisuje zdarzenia i wiąże odpowiedź z dowodami.
9. Answer Composer publikuje odpowiedź wraz z ograniczeniami i materiałem do replay.

## Obecny pionowy wycinek

Pierwsza implementacja zawiera:
- `EvidenceRecord`: niezmienny rekord z typem twierdzenia, statusem, założeniami, odnośnikami, producentem, czasem i metadanymi;
- deterministyczne JSON i SHA-256;
- port `EvidenceRepository`;
- `EvidenceLedger` jako przypadek użycia;
- `ClaimLifecycle` jako jawny automat przejść statusów, egzekwujący początkowy stan, stabilną tożsamość twierdzenia, dozwolone przejścia i terminalność REFUTED;
- `append_if_current`: transakcyjny compare-and-append, który w SQLite używa `BEGIN IMMEDIATE`, porównuje oczekiwany hash ostatniego zdarzenia danego claim i zapisuje rekord wraz z linkiem łańcucha w tej samej transakcji;
- `InMemoryEvidenceRepository` do testów i symulacji;
- `SQLiteEvidenceRepository` z WAL, transakcją `BEGIN IMMEDIATE`, ograniczeniem UNIQUE i idempotencją;
- `EvidenceEvent` z domenowo separowanym SHA-256 i linkiem do poprzedniego zdarzenia;
- hash rekordu oraz hash zdarzenia są wstawiane w jednej transakcji; odczyt rekonstruuje i sprawdza cały łańcuch oraz zgodność każdego klucza i skrótu rekordu bazowego;
- kontrola startowa porównuje liczbę rekordów i linków, sekwencje, poprzednie hashe i hash zdarzenia; odrzuca osierocone linki i rekordy odłączone od łańcucha;
- triggery zabraniające UPDATE/DELETE oraz kontrolę kanonicznego JSON i skrótu podczas odczytu;
- `migration_backup.py`: kopia przedmigracyjna w obrębie zarezerwowanej transakcji `BEGIN IMMEDIATE`, utworzona przez SQLite Backup API z manifestem SHA-256 pliku i logicznej zawartości;
- migracja jest przerywana, jeżeli kopia lub manifest nie mogą zostać utworzone i zweryfikowane;
- restore do nowej ścieżki z kontrolą manifestu, `integrity_check` i porównaniem digestu; przywracana jest dokładna stara wersja schematu, bez automatycznej migracji;
- `scripts/recover_database.py` udostępnia operatorowi odtwarzanie i raport JSON;
- kanoniczny JSON audit export z event count, genesis hash i root hash, weryfikowalny bez dostępu do SQLite;
- `VerificationAttestation`: podpis Ed25519 wiążący claim/input/artifact hash, tożsamość i build checkera oraz wynik;
- `VerificationPolicy`: rejestr zaufanych kluczy publicznych, domyślne fail-closed i autoryzacja statusów podniesionego zaufania;
- ponowna walidacja wszystkich poświadczeń podczas odczytu przez `EvidenceLedger.records()`;
- lokalne testy kontraktów, trwałości, kopii, restore, uszkodzeń, podpisów, polityki, błędów transakcji i współbieżności.

Przejścia statusów używają atomowego compare-and-append. Dwa połączenia do tej samej bazy, które bazują na identycznym poprzednim event hash, nie mogą oba zatwierdzić zapisu; przegrana operacja otrzymuje `ConcurrentClaimUpdate`. Test integracyjny sprawdza ten przypadek na dwóch niezależnych połączeniach. Testy osobnych procesów systemowych i długotrwały test obciążeniowy pozostają otwarte.

SQLite jest adapterem trwałego, lokalnego magazynu. Nie zastępuje jeszcze produkcyjnego rozproszonego ledgeru. Wersja schematu jest kontrolowana przez `PRAGMA user_version`; rejestr migracji przechowuje identyfikator i SHA-256 każdej wersji oraz blokuje modyfikację historii. Bieżące migracje prowadzą od świeżej bazy v0 do v3, a rozpoznany legacy v1/v2 przechodzi do v3 z zachowaniem rekordów i backfill łańcucha hashy. Wersja v3 przy starcie porównuje rekordy bazy z odpowiadającymi linkami łańcucha. Nieznany/zmodyfikowany schemat zatrzymuje start. Przed migracją `apply_schema_migrations` utrzymuje `BEGIN IMMEDIATE`, zapisuje kopię SQLite wraz z manifestem (`backup_file_sha256`, `logical_sha256`, wersja źródłowa i docelowa oraz lista migracji), a dopiero potem zmienia schemat. Niepowodzenie backupu wycofuje transakcję i blokuje upgrade. Restore weryfikuje manifest i publikuje plik do nieistniejącej ścieżki; nie uruchamia migracji. Komenda operatorska znajduje się w `scripts/recover_database.py`. Przyszłe wersje wymagają dodania nowego, niezmiennego wpisu migracji.

## Kontrakt EvidenceRecord

Każdy rekord wymaga niepustych `claim_id`, `statement`, `producer`; poprawnego rodzaju i statusu; czasu ze strefą; list tekstowych; obiektu JSON w metadanych. Czas jest normalizowany do UTC. Metadane są kanonikalizowane; duplikaty kluczy, wartości niefinitywne, niepoprawne JSON i zagnieżdżenie powyżej 64 poziomów są odrzucane.

Skrót to SHA-256 kanonicznej reprezentacji wszystkich pól rekordu. Osobny `claim_hash` wiąże podpisane poświadczenie ze stabilną treścią twierdzenia niezależnie od statusu i koperty atestacji. Skrót zapewnia identyfikację treści; sam nie dowodzi prawdziwości ani autentyczności producenta. Autentyczność podpisującego jest weryfikowana przez Ed25519 i przypięty rejestr kluczy publicznych.

## Granice weryfikacji

- `EXACT_FINITE` potwierdza wyłącznie określony skończony zakres.
- `NUMERICAL` potwierdza wynik obliczenia w zadanej precyzji i konfiguracji.
- `INTERVAL_CERTIFIED` wymaga certyfikowanej arytmetyki przedziałowej i określonego zakresu.
- `FORMALLY_CHECKED` wymaga podpisanej atestacji ACCEPTED od zarejestrowanej rodziny `formal`.
- `INDEPENDENTLY_CHECKED` wymaga co najmniej dwóch atestacji ACCEPTED, różnych rodzin i buildów oraz rozłącznych, jawnie zadeklarowanych zależności.
- `REFUTED` wymaga podpisanej atestacji REFUTED od zarejestrowanej rodziny `adversarial`.
- Polityka sprawdza deklaracje rejestru, ale nie dowodzi faktycznej niezależności kodu, narzędzi czy danych weryfikatorów.
- `THEOREM` opisuje typ twierdzenia; sam rodzaj nie oznacza, że twierdzenie zostało dowiedzione.

Szczegóły kontraktu i ograniczenia zaufania opisuje [polityka pochodzenia i statusów](VERIFICATION_POLICY.md).

Łańcuch hashy wykrywa modyfikacje przy znanym korzeniu i porównaniu z eksportem. Nie zapobiega przepisaniu przez uprzywilejowanego administratora całej historii i korzenia; zewnętrzne zakotwiczenie korzenia pozostaje otwarte.

## Root Transparency Anchoring — lokalny rdzeń 1.10c

Korzeń łańcucha zdarzeń Evidence Ledger może zostać zamknięty w podpisanym obiekcie `RootCheckpoint`. Kanoniczny payload wiąże:
- `anchor_sequence` — monotoniczny numer checkpointu;
- `ledger_sequence`, `ledger_root_hash` i `ledger_head_hash` — pozycję i korzeń konkretnego stanu ledgeru;
- `previous_anchor_hash` — hash poprzedniego checkpointu lub genesis;
- `key_id`, `issued_at`, `signature_algorithm=Ed25519` i podpis.

Hash checkpointu jest SHA-256 z domenowo separowanego prefiksu `ALETHEIA_TRANSPARENCY_CHECKPOINT_HASH_V1\0` oraz kanonicznego payloadu wraz z podpisem. Podpis Ed25519 obejmuje kanoniczny payload bez pola podpisu. Łańcuch ma osobny genesis anchor, wymaga ciągłych sekwencji, zgodności linku poprzedniego hash i ściśle rosnących znaczników czasu.

Warstwa aplikacyjna `TransparencyAnchoringService` korzysta z portu `AnchorRepository`. `InMemoryAnchorRepository` jest deterministycznym adapterem offline do symulacji i testów. `SQLiteAnchorRepository` przechowuje checkpointy w osobnej bazie, z WAL, transakcją `BEGIN IMMEDIATE`, unikalnym hashem, blokadami UPDATE/DELETE, idempotentnym replay dokładnie tego samego checkpointu i odmową konfliktu sekwencji, cofnięcia ledgeru oraz naruszenia łańcucha. Każde otwarcie ponownie sprawdza strukturę, podpisy i cały łańcuch.

`AnchorKeyring` przechowuje wyłącznie publiczne klucze Ed25519. Prywatny klucz jest dostarczany do operacji wystawienia checkpointu i nie trafia do repozytorium ani modelu domenowego. Rotacja przenosi poprzedni klucz do stanu RETIRED; podpisy historyczne są akceptowane tylko dla checkpointów wystawionych nie później niż czas wycofania klucza. REVOKED oznacza fail-closed dla wszystkich checkpointów podpisanych tym kluczem. `activate_recovery_key` pozwala wznowić podpisywanie po unieważnieniu, ale tylko wtedy, gdy nie ma już aktywnego klucza i czas aktywacji jest późniejszy od wszystkich zapisanych zdarzeń cyklu życia.

Samo aktywowanie klucza odzyskiwania **nie przywraca zaufania do starej historii**: checkpointy podpisane unieważnionym kluczem nadal nie przechodzą weryfikacji, a lokalny SQLite nie może bezpiecznie rozpocząć nowej gałęzi od takiego korzenia. Do wznowienia weryfikacji potrzebny jest wcześniej zakotwiczony poza hostem checkpoint i procedura rozpoczęcia nowej epoki łańcucha, potwierdzona przez niezależnego świadka.

### Zewnętrzny witness i kolejka publikacji

Domena `WitnessReceipt` reprezentuje podpisane Ed25519 potwierdzenie świadka. Receipt wiąże identyfikator witness, hash dokładnego `RootCheckpoint`, pozycję liścia, rozmiar i root drzewa, czas, klucz świadka oraz dowody Merkle inclusion/consistency. `WitnessTrustRegistry` pin'uje odrębne rejestry kluczy publicznych dla konkretnych identyfikatorów świadków. Weryfikator korzysta z algorytmu RFC 9162 i wymaga lokalnie znanego poprzedniego tree head; sam root deklarowany przez zdalny serwer nie jest zaufanym punktem startowym.

Warstwa aplikacyjna `WitnessPublicationService` działa przez porty `WitnessOutbox` i `TransparencyWitness`. Usługa wymaga `AnchorKeyring` dla podpisów ledgeru: odrzuca checkpoint z nieznanym, unieważnionym lub niepoprawnym kluczem już przy enqueue, a przed publikacją weryfikuje cały łańcuch `RootCheckpoint` (podpisy, genesis, sekwencje, poprzednie hashe, monotoniczność ledgeru i czasu). Ponownie weryfikuje też pełną lokalnie zapisaną historię receipts od pustego drzewa, sprawdza zgodność latest head z ostatnim delivered receipt i wysyła tylko następny checkpoint. Zdalny receipt nie jest zapisywany, dopóki nie przejdzie weryfikacji podpisu, inclusion i consistency.

`SQLiteWitnessOutbox` jest trwałą kolejką offline-first w trybie WAL. Schemat v2 przechowuje checkpoint, stable idempotency key, stan PENDING/LEASED/DELIVERED/FAILED, liczbę prób, termin retry, lease token, sanitized error code, receipt i pinned witness tree head. Publikacja jest serializowana per witness: jeden aktywny lease, FIFO bez przeskakiwania wcześniejszego checkpointu czekającego na retry, wygaśnięcie lease umożliwia przejęcie zadania, a retry używa tego samego idempotency key. Backoff jest ograniczony. Operator może jawnie wznowić FAILED przez `retry_failed` bez tworzenia nowej tożsamości publikacji. Migracja v1→v2 uzupełnia powiązanie tree-head receipt z oryginalnym checkpointem i zatrzymuje się fail-closed, gdy źródła brakuje lub jest uszkodzone.

`HttpTransparencyWitness` jest ogólnym adapterem HTTPS: exact-host allowlist, brak redirectów, domyślny port 443, a niestandardowy port wyłącznie dla loopback, bounded timeout i response size, strict UTF-8/JSON, odmowa zduplikowanych kluczy i niefinitywnych wartości oraz sanitized błędy. Adapter jawnie wyłącza proxy dziedziczone ze zmiennych środowiskowych, aby nagłówek Authorization nie był przekazywany przez niezatwierdzony proxy. Domyślnie używa systemowego zestawu zaufanych CA i TLS 1.2+. Wstrzyknięty SSL context jest dopuszczany wyłącznie, gdy wymusza walidację certyfikatu, hostname i minimalnie TLS 1.2. Token bearer jest przechowywany tylko w instancji adaptera; wdrożenie musi dostarczyć go z secret managera i nie może umieszczać go w manifestach ani logach.

Uszkodzenie wcześniej zapisanego receipt lub tree-head history jest klasyfikowane jako `LOCAL_HISTORY_INVALID` i blokuje transport; wadliwa odpowiedź otrzymana od świadka jest osobno klasyfikowana jako `INVALID_RECEIPT`. Adapter HTTPS nie dziedziczy proxy środowiskowego, a niestandardowy SSL context nie może obniżyć minimalnej wersji TLS poniżej 1.2.

Test `test_witness_http_e2e.py` uruchamia lokalny serwer referencyjny przez prawdziwy socket HTTPS na IPv4 loopback, z certyfikatem testowym zaufanym wyłącznie przez kontekst klienta. Serwer utrwala checkpoint w drzewie, może celowo zerwać połączenie po append, a retry zwraca wcześniej wystawiony receipt zamiast dopisywać duplikat. Test obejmuje zamknięcie i ponowne otwarcie SQLite oraz publikację kolejnego checkpointu. Ten fixture jest symulatorem protokołu, nie zewnętrznym dostawcą.

**Granica odbioru:** kod transportu jest generic adapterem i został wyposażony w testy symulowane oraz lokalny HTTPS E2E, ale nie został jeszcze podłączony do rzeczywistego endpointu niezależnego świadka. Nie ma dowodu realnego publicznego timestamp authority, quorum witnessów, gossip/split-view detection ani wielostronnego uzgadniania rootów. Administrator hosta nadal może przywrócić starszą lokalną bazę/outbox; bez niezależnego witnessa host-local persistence nie chroni przed rollbackiem całego hosta. 1.10c pozostaje otwarty do czasu konfiguracji dostawcy, rzeczywistego receipt E2E, niezależnego porównania korzeni i procedury re-anchor po kompromitacji.

## Wybory technologiczne

Rdzeń domenowy ma być mały i możliwy do przeniesienia do Rust po ustabilizowaniu kontraktów. Python pozostaje warstwą adapterów i badań. Lean oraz Rocq/Coq są kandydatami na backendy formalne; żaden backend nie jest uznawany za wiarygodny wyłącznie z powodu integracji. Każdy adapter przejdzie testy kontraktowe i walidację artefaktów.


## Mathematical tool manifests

`ValidatedMathematicalToolManifest` is a domain value for strict, non-executable manifest validation. It accepts UTF-8 JSON or a JSON-compatible mapping, rejects duplicate object keys and non-finite numbers, bounds input bytes and nesting, enforces schema version 1 and canonicalizes to sorted compact JSON with SHA-256 identity. Its summary fields are bound to that canonical content and are rechecked when constructed.

The validator enforces HTTPS-only repository/licence evidence URLs, GitHub owner/repository identity, safe relative artifact paths, complete snapshot requirements, bounded argv/time/memory/network declaration, deterministic replay consistency, verifier identity for non-trivial verification modes, and a hard `status_promotion_allowed = false` rule. `command_argv` is stored as declarative metadata only; this domain module never launches it.

This is not yet a tool executor, proof checker or kernel replay. Pinned source import is implemented as a separate application/infrastructure pipeline and records only OPEN provenance evidence. Evidence Ledger manifest registration remains a separate use case. A validated manifest proves only that the metadata is structurally and semantically admissible under this schema; it does not prove that the declared tool exists, is correctly built, is licensed for redistribution, or returns correct mathematical results.

## Evidence Ledger registration for mathematical tool manifests

`MathematicalToolManifestRegistry` is an application use case over the existing `EvidenceLedger`; it does not introduce a parallel persistence store. It accepts only `ValidatedMathematicalToolManifest` values (or JSON through the validating entry point), then appends one `EvidenceRecord` with `ClaimKind.DEFINITION` and `VerificationStatus.OPEN`.

The complete canonical manifest is retained under `metadata.manifest_registration.manifest` together with its SHA-256, registration schema version and explicit trust-boundary statement. The record references the repository URL and `sha256:<manifest-hash>`. The idempotency key is domain-separated and derived from the manifest digest. A replay looks up the original event in the verified ledger event chain and returns the original record/sequence with disposition `REPLAYED`, even when the retry request has a different registration timestamp. A reused key bound to unrelated or malformed evidence is rejected as a conflict; a missing/mismatched event behind the idempotency index is treated as an integrity error.

The use case never accepts caller-supplied status, attestations or arbitrary idempotency keys. It cannot mark the tool trusted, execute `command_argv`, confirm source availability, verify a build, approve redistribution or establish mathematical correctness. Those require separate importer, build/provenance checks, sandbox execution and verifier/replay flows.

## Pinned Git repository source import

The source import pipeline has four layers:

- `GitHubRepositorySourceAdapter` is a read-only HTTPS adapter. It requires a full commit SHA, disables ambient proxies, rejects redirects, requires TLS 1.2+, bounds metadata/blob sizes, rejects malformed JSON/base64 and refuses truncated recursive trees.
- `GitRepositorySnapshot` validates the complete recursive tree. It recomputes Git tree object identities including the Git object header, verifies subtrees and recomputes Git blob identities from hydrated raw bytes. Only regular blobs can be hydrated; symlinks and gitlinks cannot be imported as files.
- `RepositorySnapshotImporter` checks the explicit selected path set against the allowlist before persistence, enforces count/per-file/aggregate limits, stores files through `ArtifactStore`, verifies read-back SHA-256 and appends a deterministic idempotent `EvidenceRecord` with status OPEN.
- `FilesystemArtifactStore` provides atomic immutable SHA-256 objects. Existing objects are never replaced; corruption or symlinks fail closed.

The NME profile exposes only generic `README.md`, `releases/` and `src/` prefixes and requires every path to be explicitly selected. Its default limits are 64 selected blobs, 2 MiB per blob, 8 MiB aggregate and 10,000 tree entries. The application service checks the requested allowlist before calling the source adapter and checks that the returned hydrated blob set exactly matches the request. The CLI `aletheia-import-nme` reads a read-only token from `GITHUB_TOKEN` or `GH_TOKEN`, stores a local SQLite ledger and artifact directory, uses restrictive process umask for new SQLite/WAL files, and never executes imported source.

Importing proves only the provenance and byte identity of selected files at a pinned commit. It does not interpret license terms, verify a build, run tests from the source repository, check mathematical certificates, or replay proofs. The import record always remains OPEN. CLI and importer regression tests are authored but have not been executed on the current HEAD.