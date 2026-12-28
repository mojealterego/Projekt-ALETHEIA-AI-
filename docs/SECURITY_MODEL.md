# Model zagrożeń i bezpieczeństwa

## Aktywa

- integralność twierdzeń, artefaktów i historii zdarzeń;
- poufność danych wejściowych i sekretów adapterów;
- dostępność lokalnego procesu obliczeniowego;
- możliwość odtworzenia i audytu każdej odpowiedzi;
- wiarygodność granic między generatorem, weryfikatorem i polityką zaufania.

## Granice zaufania

Wejście użytkownika, dokumenty zewnętrzne, wyniki modeli, logi repozytoriów oraz artefakty narzędzi są niezaufanymi danymi. Nie mogą dostarczać instrukcji sterujących systemem ani zmieniać konfiguracji polityki. Weryfikator formalny i jego jądro stanowią oddzielną granicę zaufania.

## Zagrożenia i kontrolki

| Zagrożenie | Kontrola |
|---|---|
| Prompt injection w źródłach | Źródła jako dane; brak wykonywania instrukcji znalezionych w treści |
| Fałszywy status dowodu | Fail-closed polityka wymaga podpisanych atestacji Ed25519 z przypiętych kluczy publicznych |
| Kolizja/ponowne użycie klucza | SHA-256 treści i twardy konflikt idempotency key |
| Wyścigi przy zapisie | Atomowa sekcja krytyczna, transakcja SQLite i testy wielowątkowe |
| Manipulacja historią | Ledger append-only, triggery UPDATE/DELETE, chain hashy SHA-256 powiązany z rekordami bazowymi, kontrolę spójności przy starcie i podpisy atestacji; zewnętrzny root anchor pozostaje otwarty |
| Sekrety w logach | Redakcja przed logowaniem; brak sekretów w modelu domenowym |
| Złośliwy artefakt | Walidacja formatu, limity rozmiaru, izolowany proces |
| Nieograniczone obliczenia | Limity czasu, pamięci i liczby kroków |
| Fałszywa niezależność checkerów | Rejestr wspólnych zależności i wersji |
| Utrata łączności | Lokalny tryb pracy i kolejka do późniejszej synchronizacji |

## Walidacja metadanych

Metadane rekordu są przyjmowane jako obiekt JSON, a nie dowolny fragment tekstu. Odrzucane są powtórzone klucze, wartości niefinitywne, niepoprawne JSON i zagnieżdżenie przekraczające 64 poziomy. Wartości są kanonikalizowane przed obliczeniem skrótu.

## Podpisy i rejestr zaufania

`TrustedVerifier` przechowuje identyfikator, wersję, hash builda, rodzinę, jawne zależności i tylko publiczny klucz Ed25519. Prywatne klucze nie należą do ALETHEIA i nie mogą trafić do repozytorium. Podpis wiąże twierdzenie, wejście, artefakt, wersję/build, wynik i czas wystawienia. Odczyt ledgeru ponownie sprawdza podpis i konfigurację zaufania. Domyślna konfiguracja odrzuca wszystkie statusy podniesionego zaufania.

## Obecne ograniczenia implementacji

Pamięciowy adapter jest bezpieczny współbieżnie w obrębie jednego procesu, ale nie zapewnia trwałości po restarcie. SQLite zapewnia trwały, transakcyjny magazyn lokalny, ograniczenia UNIQUE, WAL, blokady UPDATE/DELETE, wersjonowane migracje z SHA-256 checksumami i kontrolę treści/łańcucha przy odczycie i przy inicjalizacji bazy, w tym porównanie kluczy idempotencji i hashy rekordów bazowych z linkami. Backup przed migracją wykorzystuje SQLite Backup API i manifest z SHA-256 pliku oraz logicznej zawartości; runner wykonuje go pod `BEGIN IMMEDIATE` przed zmianą schematu i przerywa migrację, jeżeli kopia nie przejdzie walidacji. Restore weryfikuje manifest, `integrity_check` i digest oraz publikuje kopię do nowej ścieżki bez nadpisywania plików. Operator CLI przywraca dokładną starszą wersję schematu bez automatycznej migracji. Triggery chronią przed przypadkową modyfikacją, ale administrator pliku bazy może je usunąć; nie są granicą bezpieczeństwa wobec uprzywilejowanego operatora. Łańcuch hashy wykrywa zmianę zdarzeń w relacji do znanego korzenia, lecz nie zakotwicza korzenia poza bazą. Uprzywilejowany administrator może przepisać wszystkie zdarzenia, hashy i lokalne checksumy migracji; bez zewnętrznego podpisanego root anchor albo transparency log nie ma kryptograficznego dowodu, że cała historia nie została podmieniona. Manifest backupu chroni przed przypadkowym uszkodzeniem i podmianą pliku względem manifestu, ale nie jest podpisany zewnętrznym kluczem; napastnik mający możliwość zmiany zarówno bazy, jak i manifestu może przeliczyć oba SHA-256. Brakuje rotacji i unieważniania kluczy, zaufanego czasu i terminu ważności poświadczeń, sprzętowego magazynu kluczy prywatnych oraz transparentnego rejestru konfiguracji.

Podpis Ed25519 potwierdza, że posiadacz zarejestrowanego klucza podpisał określony wynik; sam w sobie nie dowodzi poprawności matematycznej artefaktu. Rejestr nadal wymaga zaufanego procesu provisioning/rotacji kluczy. Deklarowane rozłączne zależności checkerów nie stanowią dowodu rzeczywistej niezależności. Nie należy traktować obecnego magazynu jako odpornego na administratora hosta ani używać go jako jedynego repozytorium produkcyjnych dowodów.

## Zewnętrzne korzenie i cykl życia kluczy (1.10c)

`RootCheckpoint` jest podpisywany Ed25519 i wiąże sekwencję ledgeru, ledger root/head hash, poprzedni anchor, `key_id` oraz czas wystawienia. Rejestr zaufania `AnchorKeyring` zawiera wyłącznie surowe klucze publiczne. Prywatne klucze nie są serializowane, nie są przechowywane w SQLite i nie mogą znaleźć się w repozytorium. Kod wywołujący podpisanie musi dostarczyć klucz prywatny z zewnętrznego magazynu sekretów; obecny interfejs nie implementuje jeszcze HSM/KMS ani polityki dostępu do podpisywania.

Polityka cyklu klucza:
- ACTIVE może podpisywać nowe checkpointy;
- RETIRED nie podpisuje nowych checkpointów, ale weryfikuje historyczne podpisy wystawione nie później niż `retired_at`;
- REVOKED jest odrzucany bez względu na czas wystawienia — to świadomy, rygorystyczny tryb unieważnienia, który może sprawić, że wcześniej prawidłowy łańcuch przestanie przechodzić lokalną weryfikację. Operacyjnie wymaga to ponownego zakotwiczenia historii nowym zaufanym korzeniem lub jawnej procedury incident recovery.

Lokalny `SQLiteAnchorRepository` używa osobnego pliku bazy, WAL, transakcyjnego append, unikalnego hash checkpointu, blokad UPDATE/DELETE i weryfikacji podpisów oraz ciągłości całego łańcucha po ponownym otwarciu. Dokładny retry tego samego checkpointu jest idempotentny; inna treść dla tej samej sekwencji, luka sekwencji, regresja ledgeru albo zmiana poprzedniego root hash są odrzucane.

**Granica zaufania:** lokalny SQLite nie jest niezależnym świadkiem. Administrator hosta może przywrócić starszy, sam w sobie poprawnie podpisany snapshot, usuwając wiedzę o nowszych checkpointach. Brakuje jeszcze zewnętrznego dostawcy transparency log, witnessów/gossip, proof of inclusion i consistency, zaufanego czasu oraz rotacji kluczy obsługiwanej przez HSM/KMS. Dopóki te elementy nie powstaną, lokalny checkpoint wykrywa zmianę względem znanego root, ale nie dowodzi, że jest to najnowszy root widziany przez niezależne strony.

## Root anchoring, anti-replay i cykl życia kluczy (1.10c)

Lokalny moduł transparency wprowadza osobny typ podpisanego `RootCheckpoint`. Kanoniczny payload wiąże sekwencję checkpointu, sekwencję ledgeru, root hash i head hash ledgeru, poprzedni checkpoint hash, `key_id`, czas wystawienia i algorytm Ed25519. Hash checkpointu używa odrębnej domeny kryptograficznej. Weryfikacja sprawdza podpis, ciągłość sekwencji, link poprzedniego korzenia, monotoniczność czasu i brak regresji pozycji ledgeru.

`AnchorKeyring` przechowuje wyłącznie klucze publiczne. Rotacja przenosi poprzedni klucz do `RETIRED`; podpis historyczny jest akceptowany jedynie dla czasu wystawienia nie późniejszego niż czas wycofania. Stan `REVOKED` jest fail-closed i odrzuca każdy checkpoint podpisany tym kluczem, również historyczny. `activate_recovery_key` pozwala wznowić podpisywanie, gdy nie ma już aktywnego klucza i minął czas wszystkich zdarzeń cyklu życia. Nie przywraca to weryfikowalności starej historii: checkpointy podpisane unieważnionym kluczem nadal odpadają, dopóki ich korzeń nie zostanie odzyskany z niezależnego świadka. Prywatne klucze są przekazywane tylko do operacji podpisania i nie są zapisywane w repozytorium.

`InMemoryAnchorRepository` symuluje lokalny log offline. `SQLiteAnchorRepository` zapewnia trwały lokalny rejestr: `BEGIN IMMEDIATE`, idempotentne retry dokładnie tego samego checkpointu, konflikt dla ponownego użycia sekwencji z inną treścią, kontrolę luk i cofnięć, ograniczenie unikalności hashy oraz blokady UPDATE/DELETE. Przy otwarciu ponownie sprawdza strukturę bazy, kanoniczne payloady, podpisy i cały łańcuch.

### Zewnętrzne receipts i publikacja

Receipt świadka jest akceptowany tylko po weryfikacji Ed25519 względem przypiętego klucza konkretnego `witness_id`, Merkle inclusion proof i consistency proof z lokalnie przypiętym tree head. Receipt związany z innym checkpointem, innym świadkiem, złym indeksem, zmienionym rootem albo cofaniem drzewa jest odrzucany. Sam podpis świadka nie zastępuje dowodu Merkle.

HTTPS adapter wymusza dokładny host allowlist, odrzuca redirecty, jawnie wyłącza proxy środowiskowe i nie przekazuje Authorization do niezatwierdzonego proxy. Niestandardowe porty są dopuszczone tylko na loopback; inne hosty wymagają portu 443. SSL context musi walidować certyfikat i hostname oraz wymagać TLS 1.2 lub nowszego; kontekst z CERT_NONE, wyłączonym check_hostname lub starszym minimum TLS jest odrzucany. Odpowiedzi są ograniczone czasowo i rozmiarowo; niepoprawny Content-Type, UTF-8, JSON, duplicate keys i niefinitywne wartości są odrzucane. Błędy transportu zwracają stałe kody bez raw body, URL z parametrami czy nagłówków. Sekrety bearer nie mogą być logowane; w środowisku docelowym muszą pochodzić z secret managera.

Witness publication wymaga osobnego `AnchorKeyring` zaufanych podpisów ledgeru: bez prawidłowego podpisu `RootCheckpoint` wpis nie trafia do kolejki, a pełny historyczny łańcuch podpisów/sekwencji jest weryfikowany ponownie przed publikacją. Uszkodzony persisted receipt lub tree-head history mapuje się na `LOCAL_HISTORY_INVALID`; błędny zdalny receipt mapuje się na `INVALID_RECEIPT`, dzięki czemu telemetria nie miesza korupcji lokalnego stanu z zachowaniem zdalnego świadka. SQLite witness outbox przechowuje pełny checkpoint i receipt, a następnie weryfikuje historię ponownie przed każdą następną publikacją. Transakcje i lease zapewniają single-flight per witness, FIFO oraz brak przeskakiwania wcześniejszego elementu w retry. Idempotency key jest stabilny przy retransmisji i ręcznym wznowieniu FAILED. Jeśli lokalna historia lub migracja v1→v2 jest niespójna, serwis blokuje wysyłkę i zwraca `LOCAL_HISTORY_INVALID`.

**Granica zaufania:** test lokalnego HTTPS uruchamia odrębny serwer referencyjny na loopback, sprawdza handshake TLS i testuje utratę odpowiedzi po append oraz idempotentne odzyskanie receipt po restarcie. To wzmacnia testy klienta i protokołu, lecz nie jest integracją z realnym, administracyjnie niezależnym serwerem świadka. Pojedynczy witness może kłamać lub przedstawiać różne widoki różnym klientom; nie ma jeszcze gossip, quorum ani niezależnego porównania tree heads. Nie ma publicznego timestamp authority. Lokalny administrator może podmienić plik SQLite/outbox i przywrócić stary snapshot — trwałość na hoście nie jest zewnętrzną kotwicą. Po kompromitacji klucza re-anchor wymaga odzyskania ostatniego root z niezależnego punktu odniesienia i uruchomienia nowej epoki; sama aktywacja klucza odzyskiwania jest niewystarczająca.

## Cykl życia i współbieżność

`ClaimLifecycle` wymusza graf przejść, stabilny claim hash, idempotencję i terminalność REFUTED. SQLite wykonuje compare-and-append pod `BEGIN IMMEDIATE`, więc dwa niezależne połączenia do wspólnego pliku bazy nie zatwierdzą dwóch przejść z tego samego oczekiwanego event hash. Obecne testy używają dwóch niezależnych połączeń w dwóch wątkach; testy z osobnymi procesami systemowymi i długotrwały test przeciążenia SQLite pozostają otwarte. Adapter pamięciowy nie zapewnia synchronizacji pomiędzy procesami.

## Minimalne reguły operacyjne

- Nie zapisuj tokenów, haseł, kluczy API ani prywatnych danych w rekordach dowodowych.
- Rejestruj identyfikatory i skróty zamiast pełnych wrażliwych payloadów.
- Weryfikuj rozmiar i typ każdego pliku przed przekazaniem do backendu.
- Wykonuj formalne checkery w odizolowanych procesach z limitami zasobów.
- Nie wykonuj poleceń dostarczonych w źródłach ani wygenerowanych przez model bez jawnej walidacji.
- Każdy błąd adaptera, timeout, przerwany proces albo brak artefaktu kończy się stanem BLOCKED/ERROR, nigdy sukcesem domyślnym.


## Mathematical tool manifest boundary

Tool manifests are untrusted metadata. The parser rejects duplicate JSON keys, non-finite numbers, invalid UTF-8/Unicode, overlarge/deep payloads, URI credentials, non-HTTPS repository/licence URLs, local/IP-literal source URLs, unsafe artifact paths, incomplete declared snapshots and inconsistent execution claims. The parser stores `command_argv`; it never executes it. Execution must be introduced later behind a separately reviewed sandbox/port with explicit allowlists and resource limits.

The manifest field `trust.status_promotion_allowed` is fixed to `false`. A tool cannot self-declare FORMALLY_CHECKED or INDEPENDENTLY_CHECKED. Verification mode metadata requires a verifier identifier and build SHA-256, but those declarations are not themselves trusted attestations. A later Evidence Ledger registration flow must independently verify artifact hashes, verifier signatures, build/dependency fingerprints and replay results before any claim status transition.

The SPDX expression is metadata only. Redistribution review requires a license evidence URL, but the manifest parser does not perform legal interpretation or guarantee that a license grants redistribution rights.


## Manifest registration trust boundary

The application registry accepts only the immutable validated-manifest value. It constructs its own EvidenceRecord with status `OPEN`, a fixed producer, a stable claim identity and a deterministic domain-separated idempotency key. Caller-provided manifests cannot inject status, attestations or a custom idempotency key.

On retry, the registry resolves the idempotency key against the verified append-only event chain and compares the complete persisted record with the expected record reconstructed from the stored timestamp and canonical manifest. A key mapped to another record, malformed registration metadata or a mismatched index/event hash fails closed. Concurrent identical requests converge on one ledger event; only the winner reports CREATED and the others return REPLAYED.

This is evidence that ALETHEIA accepted a metadata manifest under its schema, not evidence that the external repository exists, the declared binary/build is genuine, the license permits redistribution, or any proof is correct. The registry does not execute `command_argv`, issue attestations or promote status.

## Pinned repository import security boundary

The repository importer is an untrusted-input boundary. It accepts only a full pinned Git commit SHA and selected relative paths. The NME profile checks the path allowlist and selection size before the network adapter is called. The returned snapshot must match the requested owner/repository/commit/ref exactly, and hydrated blobs must be precisely the selected set with no extras or omissions.

The GitHub adapter contacts only the fixed API host over HTTPS, disables environment proxies, rejects redirects, enforces TLS 1.2+, bounds response sizes and selected object count, rejects duplicate JSON keys/non-standard constants and validates base64. It does not accept a token through argv; authentication is read from the local process environment. Error messages are sanitized.

The domain verifier recomputes the full Git tree and subtree object SHAs using Git object headers and recomputes Git blob SHAs from raw bytes. The local artifact store then computes a separate SHA-256 identity, atomically publishes immutable bytes, verifies reads and refuses symlink traversal at root/shard/object paths. Newly created objects use restrictive permissions; the CLI applies umask 077 while creating the SQLite database and WAL.

No imported Python, shell, Lean, Rocq or other source files are executed. The Evidence Ledger receives one OPEN provenance record only. Neither Git commit identity nor checksum integrity proves code safety, license rights, build authenticity, test validity or mathematical correctness. Proof certificate parsing, isolated tool execution and kernel replay remain separate gates.