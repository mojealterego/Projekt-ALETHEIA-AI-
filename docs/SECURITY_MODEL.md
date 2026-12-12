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

## Cykl życia i współbieżność

`ClaimLifecycle` wymusza graf przejść, stabilny claim hash, idempotencję i terminalność REFUTED. SQLite wykonuje compare-and-append pod `BEGIN IMMEDIATE`, więc dwa niezależne połączenia do wspólnego pliku bazy nie zatwierdzą dwóch przejść z tego samego oczekiwanego event hash. Obecne testy używają dwóch niezależnych połączeń w dwóch wątkach; testy z osobnymi procesami systemowymi i długotrwały test przeciążenia SQLite pozostają otwarte. Adapter pamięciowy nie zapewnia synchronizacji pomiędzy procesami.

## Minimalne reguły operacyjne

- Nie zapisuj tokenów, haseł, kluczy API ani prywatnych danych w rekordach dowodowych.
- Rejestruj identyfikatory i skróty zamiast pełnych wrażliwych payloadów.
- Weryfikuj rozmiar i typ każdego pliku przed przekazaniem do backendu.
- Wykonuj formalne checkery w odizolowanych procesach z limitami zasobów.
- Nie wykonuj poleceń dostarczonych w źródłach ani wygenerowanych przez model bez jawnej walidacji.
- Każdy błąd adaptera, timeout, przerwany proces albo brak artefaktu kończy się stanem BLOCKED/ERROR, nigdy sukcesem domyślnym.
