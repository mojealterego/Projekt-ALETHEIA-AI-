# Audyt integracji matematycznej — 2026-12-24

Repozytorium docelowe: **mojealterego/Projekt-ALETHEIA-AI-**
Gałąź: **main**
Zakres: repozytoria matematyczne wymienione w katalogu użytkownika oraz stan ALETHEIA, New Math Engine i Problemy-milenijne.

## 1. Werdykt

Integracja jest architektonicznie możliwa, ale nie jest jeszcze wykonana.

- **New Math Engine (NME):** formalne definicje PRA, konstrukcja dowodów, replay certyfikatów i ślady formalizacji.
- **Problemy-milenijne / TRS:** badania, modele, obliczenia skończone, wyniki numeryczne/przedziałowe, kontrprzykłady i otwarte zobowiązania.
- **Matematyka:** taksonomia MSC2020 i katalog pojęć/obszarów.
- **ALETHEIA:** neutralna warstwa ewidencji, normalizacji, polityki zaufania, atestacji i append-only Evidence Ledger. Nie zastępuje jąder matematycznych.

Żaden adapter nie może traktować statusu z README, nazwy pliku, liczby testów, deklaracji generatora ani logu jako dowodu prawdziwości twierdzenia.

## 2. Stan trzech głównych repozytoriów

Dane metadanych i drzew pobrano z GitHub API 24.12.2026. Liczby oznaczają wpisy w kompletnym drzewie Git wskazanej gałęzi main (truncated=false), nie liczbę niezależnych modułów.

| Repozytorium | Widoczność / typ | Pliki w drzewie | Ostatni push | Ocena |
|---|---|---:|---|---|
| [ALETHEIA](https://github.com/mojealterego/Projekt-ALETHEIA-AI-) | publiczne, własne, non-fork | 51 | 2026-12-13 | Rdzeń ewidencji i polityki weryfikacji; brak adapterów matematycznych |
| [New Math Engine](https://github.com/mojealterego/New-Math-Engine) | prywatne, własne, non-fork | 528 | 2026-12-19 | Korpus formalizacji PRA; v65 jawnie niezaakceptowane |
| [Problemy-milenijne](https://github.com/mojealterego/Problemy-milenijne) | prywatne, własne, non-fork | 859 | 2026-12-23 | Repo badawcze z rejestrem twierdzeń, artefaktami i bramką reprodukcji |

### 2.1 ALETHEIA

Przejrzane źródła:
- [ARCHITECTURE.md](https://github.com/mojealterego/Projekt-ALETHEIA-AI-/blob/main/docs/ARCHITECTURE.md)
- [INTEGRATION_BOUNDARIES.md](https://github.com/mojealterego/Projekt-ALETHEIA-AI-/blob/main/docs/INTEGRATION_BOUNDARIES.md)
- [SECURITY_MODEL.md](https://github.com/mojealterego/Projekt-ALETHEIA-AI-/blob/main/docs/SECURITY_MODEL.md)
- [VERIFICATION_POLICY.md](https://github.com/mojealterego/Projekt-ALETHEIA-AI-/blob/main/docs/VERIFICATION_POLICY.md)
- [ports.py](https://github.com/mojealterego/Projekt-ALETHEIA-AI-/blob/main/src/aletheia/application/ports.py)
- [ledger.py](https://github.com/mojealterego/Projekt-ALETHEIA-AI-/blob/main/src/aletheia/application/ledger.py)
- [evidence.py](https://github.com/mojealterego/Projekt-ALETHEIA-AI-/blob/main/src/aletheia/domain/evidence.py)

Potwierdzone elementy: Clean Architecture; typowane EvidenceRecord; kanoniczny JSON i SHA-256; EvidenceRepository; EvidenceLedger; atomowe append/compare-and-append; idempotencja; SQLite WAL; migracje i backup/restore; kontrola łańcucha zdarzeń; atestacje Ed25519; fail-closed VerificationPolicy; Root Checkpoint.

Granica zaufania:
- FORMALLY_CHECKED wymaga prawidłowej atestacji od zarejestrowanego weryfikatora z rodziny formal.
- INDEPENDENTLY_CHECKED wymaga odrębnych rodzin/buildów i rozłącznych deklarowanych zależności.
- SHA-256 identyfikuje artefakt, ale sam nie dowodzi poprawności.
- Polityka sprawdza deklaracje zależności, lecz nie dowodzi niezależności implementacji.

W drzewie nie ma adaptera NME ani TRS. Repozytorium nie ma zadeklarowanej licencji w metadanych GitHub (license=null); przed redystrybucją trzeba ustalić i dodać licencję.

### 2.2 New Math Engine

Przejrzane źródła:
- [README](https://github.com/mojealterego/New-Math-Engine/blob/main/README.md)
- [EXECUTION_STATUS v65](https://github.com/mojealterego/New-Math-Engine/blob/main/releases/v65/EXECUTION_STATUS.md)
- [PR_TASK_QUEUE_SPEC v65](https://github.com/mojealterego/New-Math-Engine/blob/main/releases/v65/PR_TASK_QUEUE_SPEC.md)
- [RESEARCH_PLAN v65](https://github.com/mojealterego/New-Math-Engine/blob/main/releases/v65/RESEARCH_PLAN.md)
- [V48_SOURCE_RECONCILIATION](https://github.com/mojealterego/New-Math-Engine/blob/main/releases/v65/V48_SOURCE_RECONCILIATION.md)
- [pra65_task_queue.py](https://github.com/mojealterego/New-Math-Engine/blob/main/src/msc2020-00a05/pra65_task_queue.py)
- [v65_task_queue.py](https://github.com/mojealterego/New-Math-Engine/blob/main/src/msc2020-00a05/v65_task_queue.py)
- [verify_gentzen65.py](https://github.com/mojealterego/New-Math-Engine/blob/main/src/msc2020-00a05/verify_gentzen65.py)
- [verify_gentzen65_machine.py](https://github.com/mojealterego/New-Math-Engine/blob/main/src/msc2020-00a05/verify_gentzen65_machine.py)
- [run_v65_checks.py](https://github.com/mojealterego/New-Math-Engine/blob/main/src/msc2020-00a05/run_v65_checks.py)

Stan v65 wynikający bezpośrednio z EXECUTION_STATUS:
- 7 definicji PR i manifest 22 celów fundamentu istnieją w źródle; generator dowodów/sufiks certyfikatu nie istnieje.
- 10 zobowiązań rzeczywistej maszyny jest zapisanych; nie ma certyfikatu maszynowego.
- Bramka fundamentu wymaga dokładnego certyfikatu bazowego v64.
- Bramka maszynowa jest osobna i wymaga najpierw zaliczonej bramki fundamentu.
- Repozytorium wskazuje status IN PROGRESS — NOT ACCEPTED.
- Brak udokumentowanego pozytywnego przebiegu pełnej regresji v65 i kumulatywnego replay.
- Puste wyniki zapytań GitHub Actions nie są wynikiem PASS.
- run_v65_checks.py rozdziela testy, replay fundamentu i replay maszyny.

Brakujący artefakt bazowy:
- nazwa: gentzen64_syntax_reflect_certificates.json;
- oczekiwany SHA-256: 5d332d36ef28cae433a9f6653756bbe3add68f764e14aba550b0f2302d326286;
- raport v65 stwierdza, że certyfikat nie znajduje się w śledzonym drzewie;
- manifest v64 wskazuje archiwum reprodukcyjne w dwóch woluminach. Archiwum należy odzyskać i zweryfikować bez regenerowania ani zastępowania certyfikatu.

README repozytorium opisuje v64 jako ostatnie wydanie z odtworzonym kumulatywnym certyfikatem: 1762 nazwane twierdzenia, 170260 wierszy dowodu, 397 definicji PR i 63/63 testów ukierunkowanych. Jednocześnie pełne G1 pozostaje otwarte (kod 2), a pełny replay wymaga archiwum. Są to deklaracje dokumentacji wydania; nie zostały ponownie uruchomione w ramach tego przeglądu.

**Mapowanie do ALETHEIA:** bramka wydania v65 = BLOCKED; konkretne nieudowodnione cele = OPEN. Definicje i modele hostowe mogą być artefaktami źródłowymi/wykonawczymi, ale nie FORMALLY_CHECKED.

### 2.3 Problemy-milenijne / TRS

Przejrzane źródła:
- [integrated-study/README](https://github.com/mojealterego/Problemy-milenijne/blob/main/integrated-study/README.md)
- [INTEGRATION_MATRIX.md](https://github.com/mojealterego/Problemy-milenijne/blob/main/integrated-study/INTEGRATION_MATRIX.md)
- [CLAIM_LEDGER.md](https://github.com/mojealterego/Problemy-milenijne/blob/main/integrated-study/CLAIM_LEDGER.md)
- [verify_integrated.py](https://github.com/mojealterego/Problemy-milenijne/blob/main/integrated-study/verify_integrated.py)

Potwierdzone elementy:
- ResearchClaim obejmuje twierdzenie, dziedzinę, przeciwdziedzinę, założenia, definicje, źródła, wyprowadzenie, typ dowodu, artefakty, testy, kontrprzykłady, zależności, status i ograniczenia.
- Statusy rozróżniają definicje, dowody, rachunki skończone, certyfikaty przedziałowe, wyniki numeryczne, symulacje, wyniki warunkowe, hipotezy, obalenia i problemy otwarte.
- Macierz opisuje łańcuchy integracji SAT/topologia/geometria informacji, CCM/RH, BSD, Hodge, przepływy i koszt/P vs NP.
- Kontrprzykłady są obowiązkową częścią walidacji.
- Lokalna bramka inwentaryzuje testy, kompiluje źródła Python i wykrywa projekty Lean.

Rejestr twierdzeń jawnie pozostawia otwarte m.in. P ≠ NP, globalną identyfikację operatora i Xi dla RH, ogólną hipotezę Hodge'a, pełną BSD, globalną regularność Naviera–Stokesa, lukę masową Yang–Mills i uniwersalny funktor TRS.

**Mapowanie do ALETHEIA:** wyniki skończone i numeryczne muszą zachować dokładny zakres wejścia, parametry, seed, normalizację, wersję algorytmu, artefakt i ograniczenia. Kontrprzykład dla zbyt silnego kryterium obala to kryterium, nie automatycznie cały problem matematyczny.

## 3. Repozytoria na koncie mojealterego

Poniższy rejestr obejmuje repozytoria wskazane w katalogu audytowym. fork=true pochodzi z metadanych GitHub; nie oznacza automatycznej synchronizacji z upstream ani braku lokalnych zmian.

### 3.1 Własne repozytoria matematyczne i bezpośrednio powiązane

| Repozytorium | Stan GitHub | Rola i decyzja |
|---|---|---|
| [New-Math-Engine](https://github.com/mojealterego/New-Math-Engine) | private, non-fork, Python, main, bez licencji | Główny formalny silnik; adapter certyfikatów/replay, obecnie v65 BLOCKED |
| [Problemy-milenijne](https://github.com/mojealterego/Problemy-milenijne) | private, non-fork, Python, main, bez licencji | Badania i eksperymenty; adapter ResearchClaim i artefaktów |
| [Matematyka](https://github.com/mojealterego/Matematyka) | private, non-fork, main, bez licencji | Taksonomia MSC2020; README opisuje 6022 kody docelowe i 6006 zgodnych identyfikatorów; odbiór końcowy 0/6022. Deklarowane 613/613 testów wykonawczych nie oznacza certyfikacji matematycznej |
| [omega-x-neuromesh](https://github.com/mojealterego/omega-x-neuromesh) | public, non-fork, C++, MIT | Sąsiedni system AI/Unreal z ograniczoną walidacją geometrii; nie jest ogólnym silnikiem matematycznym |
| [Knowledge-projects](https://github.com/mojealterego/Knowledge-projects) | private, non-fork, Jupyter/Python, bez licencji | Hub wiedzy zawierający dział matematyki i indeksy źródeł; warstwa odkrywania/proweniencji, nie niezależny solver |

### 3.2 Forki i upstream — nie liczyć jako autorskich silników

| Fork na koncie | Upstream | Licencja z metadanych | Potencjalna rola |
|---|---|---|---|
| [mathlib4](https://github.com/mojealterego/mathlib4) | leanprover-community/mathlib4 | Apache-2.0 | Biblioteka matematyczna Lean |
| [lean4](https://github.com/mojealterego/lean4) | leanprover/lean4 | Apache-2.0 | Kompilator i kernel Lean |
| [batteries](https://github.com/mojealterego/batteries) | leanprover-community/batteries | Apache-2.0 | Rozszerzenia biblioteki standardowej Lean |
| [mathematics_in_lean](https://github.com/mojealterego/mathematics_in_lean) | leanprover-community/mathematics_in_lean | Apache-2.0 | Materiały i przykłady formalizacji |
| [mathematics_dataset](https://github.com/mojealterego/mathematics_dataset) | google-deepmind/mathematics_dataset | Apache-2.0 | Benchmark/zadania matematyczne |
| [mathematics_conjectures](https://github.com/mojealterego/mathematics_conjectures) | google-deepmind/mathematics_conjectures | Apache-2.0 | Zbiór hipotez; wymaga audytu schematu i pochodzenia |
| [AQuA](https://github.com/mojealterego/AQuA) | google-deepmind/AQuA | NOASSERTION | AQUA-RAT: około 100 tys. zadań algebraicznych z uzasadnieniami. Dataset, nie formalny checker; licencję rozstrzygnąć przed redystrybucją |
| [phasecoder](https://github.com/mojealterego/phasecoder) | google-deepmind/phasecoder | Apache-2.0 | Przestrzenne rozumienie audio; wykluczyć z katalogu repozytoriów matematycznych |
| [iris-lean](https://github.com/mojealterego/iris-lean) | leanprover-community/iris-lean | Apache-2.0 | Ekosystem/formalizacja Lean; wymaga osobnego audytu zawartości i zależności |
| [NavierStokesAndEuler](https://github.com/mojealterego/NavierStokesAndEuler) | openai/NavierStokesAndEuler | Apache-2.0 | Formalizacje Lean dotyczące określonych wyników NS/Eulera; nie utożsamiać z rozwiązaniem pełnego problemu milenijnego |
| [alphageometry2](https://github.com/mojealterego/alphageometry2) | google-deepmind/alphageometry2 | Apache-2.0 | Symboliczny solver geometrii olimpijskiej DDAR; adapter wyników po kontroli śladu i warunków |

Status forków potwierdzono polami parent i source GitHub API. Nie wykonano pełnego diffu ahead/behind, audytu licencji plik po pliku ani reprodukcji wszystkich projektów.

## 4. Korekty klasyfikacji

1. **AQuA nie jest ALETHEIA i nie jest silnikiem dowodzenia.** To AQUA-RAT — zbiór zadań algebraicznych z odpowiedziami i uzasadnieniami. Tekstowe uzasadnienie nie jest certyfikatem.
2. **PhaseCoder nie jest repozytorium matematycznym.** Dotyczy lokalizacji źródeł dźwięku i przestrzennych embeddingów audio.
3. **OMEGA-X NeuroMesh jest systemem kontrolnym AI/Unreal z ograniczoną geometrią**, a nie ogólną biblioteką matematyczną.
4. **Forki Lean, Mathlib, AlphaGeometry2 i NavierStokesAndEuler są zewnętrznymi źródłami/upstream**, mimo że znajdują się na koncie mojealterego.
5. **Obecność projektu w Knowledge-projects nie potwierdza implementacji ani odbioru** — repozytorium samo deklaruje ten rozdział odpowiedzialności.

## 5. Docelowy kontrakt integracyjny

Adaptery nie powinny importować kodu NME/TRS bezpośrednio do domeny ALETHEIA. Należy zachować granicę procesu i artefaktów:

1. **Source snapshot:** owner/repo, branch, commit SHA, ścieżka artefaktu, blob SHA, upstream i licencja.
2. **Input identity:** kanoniczny hash wejścia, parametry, wersje źródeł, seed i środowisko.
3. **Claim envelope:** claim_id, treść, ClaimKind, status źródłowy, założenia, zakres i ograniczenia.
4. **Artifact envelope:** typ artefaktu, URI/ścieżka, rozmiar, SHA-256, wersja formatu i wynik walidacji integralności.
5. **Verifier envelope:** nazwa, wersja, build hash, rodzina weryfikatora, dependencies, kod wyjścia, surowy raport i skrót raportu.
6. **ALETHEIA attestation:** podpis Ed25519 związany z claim_hash, input_hash, artifact_hash, build hash weryfikatora i wynikiem.
7. **Ledger:** zapis przez EvidenceLedger.append lub append_if_current, z kluczem idempotencji i zachowaniem historii.

### Minimalne mapowanie statusów

| Status źródłowy | Status w ALETHEIA bez podpisanej atestacji |
|---|---|
| v65 IN PROGRESS / NOT ACCEPTED | BLOCKED dla bramki wydania |
| Cel formalny bez certyfikatu | OPEN |
| Kod/definicja/host-side model bez replay | OPEN |
| Wynik z jawnymi dodatkowymi założeniami | CONDITIONAL |
| Rachunek skończony lub wynik numeryczny bez atestacji | OPEN albo CONDITIONAL z odpowiednim ClaimKind |
| Nieznany format, brak pliku, niezgodny hash lub skrócony log | BLOCKED |

Nie mapować PROVED z pliku źródłowego automatycznie na FORMALLY_CHECKED. Status formalny wymaga zweryfikowanej atestacji z zaufanego rejestru.

## 6. Kolejność implementacji

### Etap A — adapter New Math Engine
- parser wersjonowanych manifestów wydań i raportów bramek;
- walidator ścieżek, rozmiarów, SHA-256, schematów JSON i duplikatów kluczy;
- ścisłe rozróżnienie definitions, host tests, proof certificate, kernel replay i accepted goal;
- fail-closed przy braku v64 base certificate lub replay;
- brak możliwości ustawienia statusu podwyższonego bez atestacji.

### Etap B — adapter Problemy-milenijne / TRS
- importer ResearchClaim;
- zachowanie zakresu, założeń, kontrprzykładów, ograniczeń i dependencies;
- rozdzielenie wyników exact finite / interval / numerical / simulated / conditional / conjecture / open;
- przechowywanie wyników bez sztucznego scalania ich w twierdzenia globalne.

### Etap C — adapter Matematyka / MSC2020
- import kodu, poziomu taksonomii, nazwy i źródła;
- kontrola 6006 vs 6022 i jawny rejestr brakujących/niezgodnych identyfikatorów;
- brak generowania fikcyjnych kodów;
- niezależna wersja rejestru i hash importu.

### Etap D — źródła zewnętrzne i benchmarki
- Lean/Mathlib/Batteries jako środowisko formalne, z przypiętym lean-toolchain i wersją Mathlib;
- AlphaGeometry2 jako geometryczny generator kandydatów/śladów;
- AQuA i Mathematics Dataset jako datasety ewaluacyjne;
- NavierStokesAndEuler jako osobny projekt formalny;
- kontrola upstream, licencji, buildów i lokalnych modyfikacji każdego forka.

## 7. Bramka odbiorowa adapterów

Każdy adapter musi mieć:
- testy jednostkowe normalizacji rekordów i statusów;
- testy negatywne uszkodzonych/niekompletnych manifestów;
- SHA-256 mismatch, brakujący artefakt i niezgodną wersję;
- JSON duplicate-key / non-finite / zbyt głębokie zagnieżdżenie;
- path traversal, symlinki i pliki poza rootem;
- idempotencję i współbieżny append_if_current;
- weryfikację podpisu Ed25519 i odrzucenie niezaufanego build hash;
- testy offline z symulacją timeoutów, brakujących plików i błędów odczytu;
- raport uruchomienia z commit SHA, wersjami, czasem i skrótem artefaktów.

Nie wolno uznać testów parsera za dowód matematyczny. Nie wolno uznać atestacji podpisanej przez ten sam, nieweryfikowany proces, za niezależny dowód.

## 8. Ograniczenia audytu

- To audyt zdalnego stanu GitHub i zawartości wskazanych plików; nie wykonano checkoutu lokalnego.
- Nie wykonano lokalnego pytest/unittest, kompilacji Lean/Rocq ani replay certyfikatów. Środowisko robocze nie ma połączenia DNS z github.com, więc nie udało się pobrać repozytoriów do lokalnego uruchomienia.
- Nie wykonano pełnego audytu upstream ahead/behind, historii wszystkich forków, licencji wszystkich plików ani wszystkich repozytoriów konta — zakres własnych projektów ograniczono do nazw wskazanych w dostarczonym katalogu.
- Nie zmieniono kodu NME, TRS ani ALETHEIA. Ten commit dodaje wyłącznie raport audytowy.
- Żaden status produkcyjny ani matematyczny nie został podniesiony.

**Status raportu:** AUDIT SOURCES READ / LOCAL EXECUTION NOT RUN / ADAPTERS NOT IMPLEMENTED.

## 9. Aktualizacja wykonania raportu — 2026-12-24

Raport został zapisany na gałęzi `main` w commicie:

- commit raportu: `49a7ac5acbeb3715639682ed0f82824331294f7c`;
- blob raportu: `f998cb0641a03d38e2439bf66f6441631fb5a2a2`;
- commit dodający link w README: `84fb1dfffb3bfd8730e0fe49233d484da4a534b2`;
- blob README po zmianie: `401fd73bf6f4fd2eb7a5807ebc6996801e7f0ca6`.

Obecny odczyt `main` potwierdził obecność raportu i linku w README. Pełne drzewo ALETHEIA ma teraz 52 wpisy; tabela w sekcji 2 opisuje stan bazowy sprzed dodania raportu i linku (51 wpisów oraz ostatni wcześniejszy push 2026-12-13).

Ta aktualizacja nie zmienia oceny technicznej: adaptery nie zostały zaimplementowane, a testy integracyjne, kompilacja Lean/Rocq i replay certyfikatów nie zostały uruchomione. Commit zawiera dokumentację audytową, nie integrację wykonawczą.


## 10. Aktualizacja integracji manifestu — 2026-12-27

Dodano do ALETHEIA domenowy moduł `src/aletheia/domain/tool_manifest.py` oraz kontraktową suite `tests/test_tool_manifest.py`.

**Zaimplementowane:**
- strict JSON decoding: UTF-8, duplicate-key rejection, NaN/Infinity rejection, invalid Unicode rejection, depth and byte bounds;
- canonical JSON i SHA-256 manifestu;
- version 1 i ścisłe allowlisty pól;
- HTTPS-only URI dla źródeł i dowodów licencji, bez userinfo, query, fragmentów, IP literal i lokalnych hostów;
- zgodność GitHub owner/repository URL z manifest identity;
- bezpieczny względny artifact_path bez traversal, drive paths, backslashes i ambiguous segments;
- snapshot_complete wymaga commit SHA, artifact path i blob SHA;
- command_argv jest ograniczoną tablicą danych; manifest nie uruchamia procesu;
- spójność requires_network/network_mode i deterministic replay;
- stały zakaz trust status promotion; formal_kernel/independent_verifier wymagają verifier identity i build hash;
- redistribution_reviewed wymaga SPDX expression oraz HTTPS evidence URL;
- bez nowej zależności runtime.

**Testy:** 34 metody jednostkowe/kontraktowe dodane w `tests/test_tool_manifest.py`. Nie uruchomiono ich pełnym runnerem. Nie ma jeszcze aplikacyjnego rejestratora manifestu, importera plików NME ani replay Lean/Rocq. Implementacja walidacji manifestu nie jest dowodem poprawności narzędzia matematycznego.

**Stan odbioru:** IMPLEMENTED / TESTS AUTHORED / EXECUTION NOT RUN / NME REPLAY NOT IMPLEMENTED.


## 11. Aktualizacja rejestracji manifestu w Evidence Ledger — 2026-12-28

Dodano `src/aletheia/application/tool_manifest_registry.py` i publiczne eksporty z `aletheia.application`.

**Zachowanie:**
- wejściem jest wyłącznie `ValidatedMathematicalToolManifest`; alternatywne `register_json` najpierw uruchamia domenowy walidator;
- use case buduje `EvidenceRecord` z `ClaimKind.DEFINITION`, stałym producerem i statusem `OPEN`;
- pełny manifest wraz z kanonicznym digestem, wersją rejestracji i trust-boundary statement trafia do metadanych EvidenceRecord;
- idempotency key jest domenowo separowany i deterministycznie wyliczany z SHA-256 manifestu;
- replay odczytuje pierwotny event przez zweryfikowany łańcuch ledgeru i zwraca oryginalny record/sequence z disposition `REPLAYED`, także gdy retry ma inny timestamp;
- współbieżne identyczne rejestracje zbiegają się do jednego eventu; konflikt, malformed metadata lub niezgodność idempotency index/event kończy się odmową;
- use case nie akceptuje caller-supplied statusu, atestacji ani dowolnego idempotency key.

**Suite:** 10 metod testowych w `tests/test_tool_manifest_registry.py`, w tym pamięciowy zapis, replay z innym czasem, różne wersje, konflikt z obcym eventem, malformed registration metadata, współbieżność i trwałość po SQLite reopen. Metody są zapisane, ale nieuruchomione.

**Inwentaryzacja `main`:** 352 metody testowe w 19 modułach: 34 walidatora manifestu, 10 rejestracji manifestu i 54 witness. To liczba zdefiniowanych metod, nie wynik wykonania.

**Granica statusu:** rejestracja potwierdza jedynie akceptację metadanych przez walidator i zapis w ledgerze. Nie potwierdza istnienia narzędzia, autentyczności builda, prawa do redystrybucji ani poprawności matematycznej. Importer NME, artefakty certyfikatów i kernel replay pozostają niezaimplementowane.

**Odbiór:** IMPLEMENTED / TESTS AUTHORED / EXECUTION NOT RUN / NME IMPORTER AND REPLAY NOT IMPLEMENTED.

## 12. Importer przypiętych źródeł New Math Engine — 2026-12-28

Dodano generyczny pipeline importu repozytoriów Git w ALETHEIA. Nie kopiuje on prywatnych danych, commitów ani wewnętrznych ścieżek repozytorium źródłowego do publicznego ALETHEIA.

**Moduły:**
- `domain/git_snapshot.py`: pełne drzewo Git, prawidłowe nagłówki Git tree/blob, re-weryfikacja root/subtree/blob SHA, liniowa walidacja katalogów nadrzędnych, limit 128 segmentów ścieżki, odmowa truncation, duplicate paths, symlinków i gitlinków.
- `application/ports.py`: porty `RepositorySnapshotSource` i `ArtifactStore`.
- `infrastructure/github_repository_source.py`: read-only GitHub HTTPS API, full commit SHA pin, no proxy/redirect, TLS 1.2+, strict JSON/base64, limitowane odpowiedzi i wybrane bloby.
- `infrastructure/filesystem_artifact_store.py`: atomowy, niezmienny content-addressed storage SHA-256 z read-back verification i ochroną symlinków.
- `application/repository_importer.py`: jawna selekcja plików, allowlista i limity przed zapisem, idempotentny Evidence Ledger append OPEN.
- `application/new_math_engine_profile.py`: profil NME, walidacja wybranych ścieżek przed siecią, exact hydrated blob set, pinned source service.
- `application/nme_import_cli.py`: lokalne CLI `aletheia-import-nme`, lokalny SQLite ledger/artifact store, token tylko z `GITHUB_TOKEN` lub `GH_TOKEN`, umask 077 dla nowych plików DB/WAL, brak wykonywania źródeł.
- `docs/REPOSITORY_IMPORTER.md`: runbook operacyjny.

**Limity profilu:** 10 000 wpisów drzewa, 64 wybrane pliki, 2 MiB na plik, 8 MiB łącznie. Dozwolone ogólne prefiksy to `README.md`, `releases/` i `src/`; każda ścieżka musi być jawnie wskazana przez operatora. Allowlista i limity liczby plików są sprawdzane przed requestami blobów.

**Testy autorowane:** 79 metod w 6 modułach: 19 Git snapshot, 10 filesystem artifact store, 21 GitHub source adapter, 12 repository importer, 11 NME profile/service i 6 CLI. Nie uruchomiono ich na bieżącym HEAD. Łączna inwentaryzacja `main`: 431 metod w 25 modułach (definicje testów, nie wynik wykonania).

**Weryfikacja źródła:** pełne drzewo Git badanego snapshotu źródłowego zostało niezależnie przeliczone poza publicznym repo ALETHEIA i zgodne z identyfikatorem drzewa podanym dla przypiętego commita. Dla wybranych plików ponownie obliczone Git blob SHA zgodziły się z indeksami Git. Nie jest to wykonanie testów źródłowych, import do lokalnej bazy użytkownika ani dowód matematyczny.

**Granica statusu:** import rejestruje wyłącznie pochodzenie i integralność bajtów. EvidenceRecord zawsze ma status OPEN; pliki nie są wykonywane. Brak automatycznej promocji, interpretacji licencji, build verification, proof-certificate validation i Lean kernel replay.

**Odbiór:** IMPLEMENTATION WRITTEN / 77 TEST METHODS AUTHORED / EXECUTION NOT RUN / LOCAL IMPORT NOT EXECUTED / NME CERTIFICATE AND KERNEL REPLAY NOT IMPLEMENTED.

**Dodatkowy hardening snapshot verifier:** usunięto kwadratowy skan sprawdzający, czy blob jest katalogiem nadrzędnym. Warunek jest wykrywany w istniejącej kontroli rodzica opartej na mapie ścieżek. Dodano limit 128 segmentów ścieżki, aby ograniczyć głębokość rekurencyjnego haszowania drzewa. Dwie dodatkowe metody testowe pokrywają blob-as-parent i nadmierną głębokość. Testy są zapisane, nieuruchomione.
