# Katalog adapterów matematycznych ALETHEIA

**Źródło bazowe:** plik katalog_repozytoriow_matematycznych (2).md, stan opracowania 24.12.2026.
**Cel:** przełożyć katalog repozytoriów i narzędzi na uporządkowaną mapę integracji ALETHEIA.
**Status:** katalog architektoniczny, JSON Schema v1, domenowy parser/walidator, aplikacyjna rejestracja manifestów i kod importera przypiętych źródeł NME są zaimplementowane. Importer ma adapter GitHub, pełną weryfikację Git tree/blob SHA, magazyn artefaktów SHA-256, profil allowlisty i lokalne CLI. Testy są napisane, ale nieuruchomione; rzeczywisty import do lokalnej bazy i kernel replay pozostają otwarte. Rejestracja i import zawsze tworzą status OPEN.

## 1. Reguła integracji

ALETHEIA jest neutralną warstwą rejestracji twierdzeń, artefaktów, uruchomień i atestacji. Nie zastępuje kernelów dowodowych ani solverów. Adapter może:
1. wygenerować kandydata, ślad, wynik numeryczny lub certyfikat;
2. znormalizować dane do wersjonowanego envelope;
3. uruchomić niezależny verifier/replay;
4. dostarczyć raport weryfikacji do polityki ALETHEIA.

Sam status zwrócony przez zewnętrzne narzędzie, exit code = 0, README, benchmark, nazwa pliku lub podpis producenta nie oznacza poprawności twierdzenia. Status zaufania nadaje wyłącznie VerificationPolicy na podstawie artefaktu i atestacji z zaufanego rejestru.

Repozytoria z katalogu pozostają osobnymi upstreamami lub forkami. Nie kopiujemy ich do monorepo i nie modyfikujemy ich kodu przy implementacji adaptera. Integracja odbywa się przez procesy, CLI/API, stabilne formaty artefaktów i przypięte identyfikatory źródła.

## 2. Źródła własne i ich role

| Źródło z katalogu | Rola w ALETHEIA | Tryb integracji | Zasada zaufania |
|---|---|---|---|
| New-Math-Engine | definicje PR, manifesty celów, generowanie/replay certyfikatów | adapter źródłowy NME | cel formalny jest OPEN/BLOCKED do czasu odtworzenia certyfikatu przez właściwy kernel |
| Problemy-milenijne | ResearchClaim, hipotezy, założenia, kontrprzykłady, wyniki TRS | adapter badań/artefaktów | wyniki skończone, numeryczne, warunkowe i globalne muszą mieć odrębne typy i zakresy |
| mathlib4, lean4, batteries, mathematics_in_lean | środowisko formalne Lean | przypięty toolchain/upstream | fork nie jest niezależnym kernelem; konieczna kontrola upstream, commit SHA, toolchain i licencji |
| mathematics_dataset, mathematics_conjectures | dane treningowe, benchmarki, katalog hipotez | import datasetu | dane i odpowiedzi nie są dowodami; wymaga się provenance, licencji i hashy |
| iris-lean, NavierStokesAndEuler | źródła formalizacji do analizy | adapter artefaktów Lean po audycie | wynik lokalny nie może być rozszerzony na pełny problem milenijny bez zgodnego zakresu twierdzenia |
| alphageometry2 | generator konstrukcji i śladów geometrii | generator kandydata | dowód geometrii wymaga osobnego replay/normalizacji w zaufanym backendzie |
| AQuA, omega-x-neuromesh, phasecoder | wpisy oznaczone w katalogu do weryfikacji lub jako wsparcie | nie podłączać do krytycznej ścieżki bez audytu README/kodu/licencji | status z katalogu zachować jako „do weryfikacji”; nie zgadywać funkcji na podstawie nazwy |
| Knowledge-projects, Matematyka | repozytoria wspierające / wymagające potwierdzenia | indeks źródeł i taksonomia po potwierdzeniu | brak automatycznego założenia, że repozytorium jest źródłem prawdy lub kompletne |

## 3. Formalne kernele dowodowe

Katalog obejmuje Lean 4/Mathlib4, Rocq/MathComp, Isabelle, Metamath, HOL Light/HOL4, Agda, F* i Why3.

| Rodzina | Kandydat bazowy | Zadanie adaptera | Dowód akceptacji |
|---|---|---|---|
| Lean 4 | leanprover/lean4, leanprover-community/mathlib4 | odtworzyć projekt z przypiętym lean-toolchain, manifestem zależności i build digest; skompilować dokładnie wskazany plik/target | log kernel replay, commit, toolchain, hash wejścia i artefaktu |
| Rocq | rocq-prover/rocq, math-comp/math-comp | osobny adapter, niezależny od Lean | zakończony replay przez Rocq z przypiętą wersją i importami |
| Isabelle | mirror-isabelle | sesja i teoria w wersjonowanym środowisku | zakończona sesja, identyfikator heap/build oraz artefakt |
| Metamath | metamath/set.mm | kontrola proof string i biblioteki aksjomatów | verifier Metamath, wersja bazy i odtworzony dowód |
| HOL/Agda/F*/Why3 | odpowiednie upstreamy katalogu | późniejsze adaptery oparte na kontrakcie FormalProofArtifact | tylko wynik właściwego kernel/checkera |

**Kolejność:** Lean 4 jako pierwszy backend ze względu na obecność New Math Engine i Mathlib4; następnie Rocq/MathComp jako odrębny backend. Pozostałe kernele pozostają kandydatami i nie są częścią minimalnego odbioru pierwszego adaptera.

LeanDojo, Aesop, DeepSeek-Prover-V2, Atlas Lean, AlphaGeometry2, Graph of Thoughts oraz inne systemy generujące taktyki/ślady są źródłami kandydatów i strategii. Nie mogą zastępować końcowego kernel replay. Dataset miniF2F, Formal Papers i Mathematics Dataset są materiałem ewaluacyjnym, nie zaufanym checkerem.

## 4. Algebra komputerowa i obliczenia symboliczne

Katalog wymienia SymPy, SageMath, Oscar.jl, GAP, PARI/GP, FLINT, Singular, Macaulay2, CoCoA, SymEngine, GiNaC, FriCAS, Reduce, Mathics, Cadabra, Galgebra i clifford.

Adapter CAS powinien:
- zapisywać dokładną wersję, build, moduły, wejście kanoniczne i parametry;
- rozróżniać wynik uproszczenia, rozwiązanie symboliczne, warunek istnienia, warunek dziedziny i wynik heurystyczny;
- zachowywać warunki, dziedziny, gałęzie pierwiastków, osobliwości i przypadki brzegowe;
- wymagać niezależnej kontroli równoważności przekształcenia lub kernel replay, gdy wynik ma podnosić status dowodu.

Wynik CAS bez certyfikatu pozostaje OPEN lub CONDITIONAL. W pierwszej kolejności warto zdefiniować wspólny kontrakt i testy kontraktowe, a nie od razu implementować wszystkie systemy.

## 5. Arytmetyka dokładna i numeryka certyfikowana

Katalog rozróżnia NumPy/SciPy/JAX/PyTorch/Julia, Arb, MPFR i mpmath, a także Eigen/Armadillo/Blaze oraz biblioteki HPC.

| Klasa | Przykładowe narzędzia | Dopuszczalny wynik |
|---|---|---|
| obliczenia numeryczne | NumPy, SciPy, JAX, PyTorch, Julia, Eigen | NUMERICAL z precyzją, parametrami, seedem i estymacją błędu |
| dowolna precyzja bez certyfikatu przedziałowego | mpmath, wybrane ścieżki CAS | wynik numeryczny; sama liczba cyfr nie jest certyfikatem |
| arytmetyka z kontrolą zaokrągleń/przedziałów | Arb, MPFR oraz Coq AERN / formalizowane obliczenia Lean | kandydat na INTERVAL_CERTIFIED, po sprawdzeniu formatu certyfikatu i niezależnym verifierze |
| symulacje PDE/HPC | PETSc, Trilinos, MFEM, deal.II, FEniCSx, Dedalus, OpenFOAM, Clawpack, Devito, JAX-CFD | wynik symulacji o jawnej dyskretyzacji, siatce, tolerancji, warunkach brzegowych i błędzie; nie dowód globalnej regularności/istnienia |

Pierwszy prototyp numeryczny powinien wykorzystywać oddzielne interfejsy NumericalBackend i IntervalCertificateVerifier. NIE wolno mapować wyniku SciPy/JAX/HPC na FORMALLY_CHECKED ani na certyfikat przedziałowy bez niezależnej kontroli.

## 6. Optymalizacja i badania operacyjne

Katalog obejmuje OR-Tools, Cbc, HiGHS, SCIP, CVXPY, JuMP, Ipopt, CasADi, NLopt, Optax, Nevergrad, BoTorch i Ax.

Każde zadanie optymalizacyjne wymaga envelope:
- kanonicznego opisu modelu, zmiennych, ograniczeń, funkcji celu i jednostek;
- hashy danych wejściowych i parametrów, wersji solvera, tolerancji i limitu czasu;
- statusu solvera (optimal/feasible/infeasible/unbounded/unknown), wartości celu i boundów;
- certyfikatu dualnego/Farkasa lub innego certyfikatu, jeśli solver go dostarcza;
- niezależnej weryfikacji certyfikatu i ponownego sprawdzenia ograniczeń.

OPTIMAL zwrócone przez solver jest deklaracją narzędzia, nie automatycznym dowodem globalnej optymalności. Optax, Nevergrad i BoTorch są przede wszystkim narzędziami optymalizacji/eksperymentów; ich wyniki pozostają numeryczne lub warunkowe, chyba że osobny certyfikat zostanie sprawdzony.

## 7. Geometria, topologia, grafy i teoria liczb

Katalog wymienia CGAL, Shapely/GeoPandas, GUDHI, Ripser, Dionysus, NetworkX, igraph, graph-tool, nauty/Traces, AlphaGeometry, Polymake, PARI/GP, FLINT, GMP, NTL, cado-nfs, Msieve i Galois.

Adaptery mają zachować:
- dokładną reprezentację obiektu (współrzędne wymierne/zmiennoprzecinkowe, graf, kompleks, ciało skończone);
- algorytm i wersję, seed, parametry, normalizację i zakres;
- rozróżnienie wyniku dokładnego, numerycznego, heurystycznego i statystycznego;
- niezależny verifier dla certyfikatu (np. relacje grafowe, rozkład na czynniki, konstrukcja geometryczna, wynik homologii).

Nie tworzyć jednego ogólnego statusu „solver matematyczny”. Każda dziedzina ma własny typ artefaktu i specyficzne warunki poprawności.

## 8. Datasety, benchmarki i literatura

Źródła: Mathematics Dataset, miniF2F, Formal Papers, Mathematics in Lean, Mathematics Conjectures, OpenAlex oraz katalogi/wyszukiwania zbMATH Open.

Importer datasetów powinien zapisać:
- pełny adres źródła, właściciela, upstream/fork, commit/release i licencję;
- dataset version, split, identyfikator rekordu, SHA-256 surowego rekordu i transformacji;
- zasady deduplikacji, filtracji i normalizacji;
- rozdzielenie danych treningowych, walidacyjnych i testowych;
- informację, że treść zadania/odpowiedź nie jest sama w sobie dowodem.

OpenAlex i zbMATH są źródłami metadanych/bibliografii, nie źródłami formalnej prawdziwości twierdzenia. Benchmark mierzy zachowanie na określonym zbiorze, nie rozstrzyga problemu ogólnego.

## 9. Wspólny envelope źródła i wykonania

Każdy przyszły adapter ma zwracać wersjonowany envelope zawierający co najmniej:

| Pole | Wymaganie |
|---|---|
| source.repository | owner/repo, origin (first-party/fork/upstream/mirror/dataset), upstream, branch/ref, commit SHA |
| source.artifact | ścieżka, blob SHA, format, rozmiar i licencja |
| input | canonical input hash, parametry, seed, wersja schematu oraz środowisko |
| execution | narzędzie, wersja, build hash, kod wyjścia, czas, limity, stan offline/timeout |
| claim | claim id/hash, kind, scope, assumptions, conditions i limitations |
| result | typ wyniku, status narzędzia, surowy raport, output hash i URI artefaktu |
| verification | verifier, rodzina, wersja/build, dependencies fingerprint, replay status i verifier report hash |
| provenance | license, upstream, sposób pozyskania i kompletność snapshotu |

Nie ufać polom zadeklarowanym przez generator; niezależny importer musi ponownie obliczyć hashe, zweryfikować ścieżki, granice i format.

## 10. Kolejność wdrażania adapterów

1. NME manifest/replay — JSON Schema v1, domenowa walidacja, idempotentna rejestracja metadanych OPEN, importer przypiętych commitów i wybranych artefaktów z re-weryfikacją Git tree/blob SHA oraz lokalne CLI są zaimplementowane. Otwarte pozostają wykonanie testów, rzeczywisty lokalny import, licencja/build fingerprint i proof certificate/kernel replay.
2. TRS/Problemy-milenijne — ResearchClaim, założenia, kontrprzykłady, zakres i ograniczenia.
3. MSC2020/Matematyka — taksonomia i spójność identyfikatorów; import nie generuje brakujących kodów.
4. Lean 4 + Mathlib4 — pinned toolchain i kernel replay.
5. Rocq + MathComp — odrębny backend formalny i niezależny test kontraktu.
6. Arb/MPFR / certyfikowana numeryka — tylko tam, gdzie jest weryfikowalny certyfikat przedziałowy.
7. CAS (SymPy/Sage/Oscar) — wyniki symboliczne z kontrolą równoważności.
8. Optymalizacja (HiGHS/SCIP/OR-Tools) — model envelope i niezależny verifier boundów/certyfikatów.
9. Geometria/topologia/PDE/teoria liczb — moduły domenowe według kolejnych wymagań badawczych.
10. Datasety/benchmarki/literatura — provenance i ewaluacja, bez nadawania statusu dowiedzionego.

Każdy adapter przechodzi ten sam szablon testów: pozytywny replay, błędny hash, brak artefaktu, niezgodna wersja, złośliwa ścieżka/symlink, zły format, timeout, offline, powtórzenie/idempotencja, współbieżność i redakcja sekretów. Brak któregokolwiek warunku kończy się BLOCKED/ERROR, nie PASS.

## 11. Otwarte kwestie katalogu

Katalog ma charakter szeroki, ale nie wyczerpujący. Wpisy oznaczone „do weryfikacji” wymagają audytu README, drzewa, upstream/fork, licencji i utrzymania. Matematyka i Knowledge-projects wymagają odrębnego potwierdzenia statusu zgodnie z katalogiem. Nie należy traktować nazw komponentów/projektów jako potwierdzenia osobnych repozytoriów.
