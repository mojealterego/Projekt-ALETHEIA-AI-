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
| Fałszywy status dowodu | Status nadawany przez politykę na podstawie artefaktu i pochodzenia |
| Kolizja/ponowne użycie klucza | SHA-256 treści i twardy konflikt idempotency key |
| Wyścigi przy zapisie | Atomowa sekcja krytyczna, transakcja SQLite i testy wielowątkowe |
| Manipulacja historią | Ledger append-only, triggery UPDATE/DELETE, docelowo hash-chain i podpis |
| Sekrety w logach | Redakcja przed logowaniem; brak sekretów w modelu domenowym |
| Złośliwy artefakt | Walidacja formatu, limity rozmiaru, izolowany proces |
| Nieograniczone obliczenia | Limity czasu, pamięci i liczby kroków |
| Fałszywa niezależność checkerów | Rejestr wspólnych zależności i wersji |
| Utrata łączności | Lokalny tryb pracy i kolejka do późniejszej synchronizacji |

## Walidacja metadanych

Metadane rekordu są przyjmowane jako obiekt JSON, a nie dowolny fragment tekstu. Odrzucane są powtórzone klucze, wartości niefinitywne, niepoprawne JSON i zagnieżdżenie przekraczające 64 poziomy. Wartości są kanonikalizowane przed obliczeniem skrótu.

## Obecne ograniczenia implementacji

Pamięciowy adapter jest bezpieczny współbieżnie w obrębie jednego procesu, ale nie zapewnia trwałości po restarcie. SQLite zapewnia trwały, transakcyjny magazyn lokalny, ograniczenia UNIQUE, WAL, blokady UPDATE/DELETE i kontrolę skrótu przy odczycie. Backup wykorzystuje SQLite Backup API, sprawdza `integrity_check`, porównuje rekordy, a nowy plik publikuje bez nadpisywania istniejącego. Restore wykonuje ponowną walidację. Triggery chronią przed przypadkową modyfikacją, ale administrator pliku bazy może je usunąć; nie są granicą bezpieczeństwa wobec uprzywilejowanego operatora. Brakuje szyfrowania, uwierzytelniania, autoryzacji, podpisów, łańcucha hashy i forward-migracji.

Hash SHA-256 identyfikuje treść, lecz bez podpisu nie uwierzytelnia autora. Nie należy traktować obecnego magazynu jako odpornego na administratora hosta ani używać go jako jedynego repozytorium produkcyjnych dowodów.

## Minimalne reguły operacyjne

- Nie zapisuj tokenów, haseł, kluczy API ani prywatnych danych w rekordach dowodowych.
- Rejestruj identyfikatory i skróty zamiast pełnych wrażliwych payloadów.
- Weryfikuj rozmiar i typ każdego pliku przed przekazaniem do backendu.
- Wykonuj formalne checkery w odizolowanych procesach z limitami zasobów.
- Nie wykonuj poleceń dostarczonych w źródłach ani wygenerowanych przez model bez jawnej walidacji.
- Każdy błąd adaptera, timeout, przerwany proces albo brak artefaktu kończy się stanem BLOCKED/ERROR, nigdy sukcesem domyślnym.
