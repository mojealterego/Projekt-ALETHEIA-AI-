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
- trwały adapter SQLite w trybie WAL z transakcjami i unikalnymi kluczami idempotencji;
- blokady SQL UPDATE/DELETE, walidację skrótu przy odczycie i odtworzenie po ponownym otwarciu;
- zweryfikowane kopie SQLite oraz odtworzenie do nowej ścieżki bez nadpisywania istniejących plików;
- lokalne testy pozytywne, negatywne, awaryjne i współbieżności — 38 testów, 100% pokrycia instrukcji i gałęzi.

## Granice zaufania

- `CONJECTURE`, `NUMERICAL`, `EXACT_FINITE`, `INTERVAL_CERTIFIED` i `THEOREM` są odrębnymi typami twierdzeń; nie wolno utożsamiać obliczenia skończonego z dowodem ogólnym.
- `FORMALLY_CHECKED` i `INDEPENDENTLY_CHECKED` są deklaracjami stanu weryfikacji, a nie dekoracją. Produkcyjny system będzie mógł je nadawać wyłącznie na podstawie zweryfikowanych artefaktów i polityki danego backendu.
- Analogiczne relacje, korelacje numeryczne i hipotezy warunkowe nie stają się implikacjami logicznymi.
- Zmiana statusu ma być nowym zdarzeniem w ledgerze, a nie nadpisaniem historii.

## Szybki start

Wymagany jest Python 3.11 lub nowszy.

```sh
sh scripts/verify.sh
```

Skrypt nie wymaga zewnętrznej infrastruktury. Do kontroli 100% pokrycia instrukcji i gałęzi zainstaluj opcjonalne zależności: `python -m pip install -e '.[dev]'`.

## Układ

```text
src/aletheia/
  domain/          # typy i niezmienne reguły domenowe
  application/     # przypadki użycia i porty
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

## Status

Wersja robocza fundamentu: `0.1.0`. SQLite zapewnia trwały, lokalny zapis transakcyjny oraz zweryfikowany backup/restore. To nadal nie jest rozproszony ledger: brakuje łańcucha hashy, podpisów, polityki pochodzenia statusów i runnera migracji kolejnych wersji.
