# Granice integracji z projektami źródłowymi

ALETHEIA ma konsumować wyniki trzech projektów jako adapterów. Nie kopiuje ich historii, nie zmienia ich kodu i nie traktuje opisów projektu jako automatycznego dowodu matematycznego.

## New-Math-Engine

Rola docelowa: adapter dla reprezentacji formalnych, taktyk, proof steps, wyników checkerów i artefaktów Lean/Rocq.

Warunek integracji: wynik musi zawierać identyfikator wersji silnika, wejście, konfigurację, artefakt dowodowy i dokładny rezultat weryfikatora. Sam status z manifestu albo logu nie wystarcza.

Punkt kontrolny z odczytanej bramki v64: pełna akceptacja nie była osiągnięta; wynik bramki wskazywał `full_acceptance=false`, a reguły soundness nie były w pełni potwierdzone. Dlatego NME nie może na tym etapie pełnić roli jedynego arbitra prawdziwości. Przed każdym podniesieniem poziomu zaufania należy ponownie sprawdzić aktualny stan gałęzi i pełne testy.

## Problemy-milenijne / TRS

Rola docelowa: adapter dla eksperymentów, modeli skończonych, wyników numerycznych, warunkowych kryteriów i kontrmodeli.

Warunek integracji: każdy rezultat ma deklarować dziedzinę, zakres, założenia, ograniczenia i rodzaj certyfikacji. Relacje analogii i korelacji nie mogą być kodowane jako implikacje.

W szczególności wynik skończony, numeryczny lub warunkowy nie może być promowany do bezwarunkowego dowodu problemu milenijnego. Kontrmodel dla zbyt silnego kryterium jest dowodem ograniczenia tego kryterium, nie automatycznym rozwiązaniem badanego problemu.

## Matematyka / taksonomia

Repozytorium GitHub `Matematyka` zawierało na etapie audytu wyłącznie README. Dodatkowy dokument taksonomii znajduje się poza tym repozytorium. Jego poziomy klasyfikacyjne są autorskim rozszerzeniem i muszą być jawnie odróżniane od oficjalnego MSC2020.

Warunek integracji: nie deklarować pełnego pokrycia MSC bez mapowania wszystkich poziomów i kontroli liczby kategorii, nagłówków i kodów. Konflikty klasyfikacji mają być przechowywane jako jawne rozbieżności, a nie cicho normalizowane.

## Wspólny kontrakt adaptera

Każdy adapter musi dostarczać:
- `source_system` i niezmienną wersję/revision źródła;
- kanoniczny hash wejścia i wyjścia;
- typ twierdzenia i zakres obowiązywania;
- jawne założenia oraz ograniczenia;
- artefakt źródłowy lub jego trwały URI/hash;
- nazwę i wersję weryfikatora oraz kod zakończenia;
- surowy wynik oraz znormalizowany status ALETHEIA;
- informację o zależnościach współdzielonych z innymi weryfikatorami.

Adapter nie może zmieniać statusu na silniejszy niż pozwala na to artefakt. Nieznany format, brak pliku, skrócony log lub nierozpoznana wersja oznaczają BLOCKED, a nie sukces.
