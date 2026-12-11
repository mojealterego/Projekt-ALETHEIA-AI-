# ALETHEIA — Proof-Carrying Intelligence Fabric

ALETHEIA ma przekształcać wynik systemu AI z odpowiedzi tekstowej w **audytowalny obiekt wiedzy**: twierdzenie, jawne założenia, źródła, artefakty dowodowe, status weryfikacji i możliwość odtworzenia procesu.

Najważniejsza zasada projektu:

> Model może zaproponować twierdzenie. O statusie twierdzenia rozstrzygają jawne kryteria i niezależne weryfikatory — nigdy sama pewność wypowiedzi modelu.

## Stan repozytorium

To repozytorium jest docelowym miejscem rozwoju ALETHEIA. Prace są prowadzone na `main`; nie zakładamy scalania trzech projektów źródłowych w jeden kod.

Pierwszy pionowy wycinek obejmuje:
- niezmienny, typowany rekord dowodowy;
- deterministyczną serializację, kanoniczny JSON i SHA-256;
- interfejs repozytorium oddzielający domenę od infrastruktury;
- pamięciowy adapter do symulacji i testów;
- trwały adapter SQLite w trybie WAL, z transakcjami i wersjonowanymi migracjami v0→v3;
- blokady SQL UPDATE/DELETE, checksumy migracji, kontrolę migracji v1/v2→v3 i odtworzenie po ponownym otwarciu;
- zweryfikowane kopie SQLite oraz odtworzenie do nowej ścieżki bez nadpisywania istniejących plików;
- globalny łańcuch hashy SHA-256, powiązanie linków z rekordami bazowymi, canonical JSON audit export i niezależny verifier eksportu;
- podpisane poświadczenia Ed25519 wiążące twierdzenie, wejście, artefakt i build weryfikatora;
- fail-closed rejestr zaufanych weryfikatorów oraz ponowna walidacja podpisów przy odczycie ledgeru;
- jawny automat stanów twierdzenia, niezmienność tożsamości hipotezy, terminalny status REFUTED i transakcyjny compare-and-append dla wielu połączeń;
- lokalne testy pozytywne, negatywne, awaryjne, migracji i współbieżności — 145 testów, 100% pokrycia instrukcji i gałęzi.

## Granice zaufania

- `CONJECTURE`, `NUMERICAL`, `EXACT_FINITE`, `INTERVAL_CERTIFIED` i `THEOREM` są odrębnymi typami twierdzeń; nie wolno utożsamiać obliczenia skończonego z dowodem ogólnym.
- `FORMALLY_CHECKED`, `INDEPENDENTLY_CHECKED` i `REFUTED` wymagają podpisanych poświadczeń z przypiętych kluczy publicznych Ed25519; domyślna konfiguracja odrzuca te statusy.
- Analogiczne relacje, korelacje numeryczne i hipotezy warunkowe nie stają się implikacjami logicznymi.
- Zmiana statusu ma być nowym zdarzeniem w ledgerze, a nie nadpisaniem historii.

## Szybki start

Wymagany jest Python 3.11 lub nowszy. Zależność kryptograficzna Ed25519 i narzędzia deweloperskie instalują się z pakietu projektu.

```sh
python -m pip install -e '.[dev]'
sh scripts/verify.sh
```

Weryfikacja działa lokalnie i nie wymaga zewnętrznej infrastruktury. Gdy pakiet `coverage` jest dostępny, skrypt wymaga 100% pokrycia instrukcji i gałęzi.

## Układ

```text
src/aletheia/
  domain/          # typy i niezmienne reguły domenowe
  application/     # przypadki użycia, cykl życia twierdzeń i porty
  infrastructure/  # adaptery pamięciowy i SQLite
tests/             # testy logiki krytycznej i trwałości
docs/              # architektura, granice integracji, roadmapa, bezpieczeństwo
scripts/           # lokalna weryfikacja
```

## Dokumentacja

- [Architektura i kontrakty](docs/ARCHITECTURE.md)
- [Granice integracji z projektami źródłowymi](docs/INTEGRATION_BOUNDARIES.md)
- [Roadmapa](docs/ROADMAP.md)
- [Model zagrożeń](docs/SECURITY_MODEL.md)
- [Polityka pochodzenia i statusów](docs/VERIFICATION_POLICY.md)

## Status

Wersja robocza fundamentu: `0.1.0`. SQLite zapewnia lokalną trwałość, wersjonowane migracje i zweryfikowany backup/restore; zdarzenia są łączone SHA-256 i eksportowane do niezależnego audytu. Rejestr weryfikatorów używa podpisów Ed25519. To nadal nie jest rozproszony ledger ani produkcyjna infrastruktura kluczy; SQLite compare-and-append serializuje przejścia między niezależnymi połączeniami; adapter pamięciowy pozostaje ograniczony do jednego procesu: brakuje zewnętrznego zakotwiczenia korzenia, rotacji/unieważniania kluczy, zaufanego czasu atestacji oraz rotacji i awaryjnego odzyskiwania kluczy.
