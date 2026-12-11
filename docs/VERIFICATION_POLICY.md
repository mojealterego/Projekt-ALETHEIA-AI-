# Polityka pochodzenia i statusów weryfikacji

## Cel i zasada fail-closed

Model generatywny nie może samodzielnie ustawić statusu `FORMALLY_CHECKED`, `INDEPENDENTLY_CHECKED` ani `REFUTED`. Zmiana statusu wymaga poświadczeń podpisanych przez weryfikatory zarejestrowane w zaufanej konfiguracji ALETHEIA. Domyślna, pusta konfiguracja odrzuca każdy z tych statusów.

## Tożsamość weryfikatora

Rejestr `TrustedVerifier` wiąże:
- stabilny `verifier_id`;
- wersję i skrót SHA-256 builda;
- rodzinę/rodzaj weryfikatora;
- jawne identyfikatory jego zależności;
- 32-bajtowy publiczny klucz Ed25519.

ALETHEIA przechowuje wyłącznie publiczny klucz. Prywatny klucz pozostaje w domenie konkretnego weryfikatora, poza tym repozytorium i poza rekordem dowodowym. Testy używają kluczy deterministycznych wyłącznie do odtwarzalności i nie są kluczami produkcyjnymi.

## Podpisane poświadczenie

`VerificationAttestation` podpisuje kanoniczny JSON zawierający:
- `claim_hash` — stabilny skrót treści twierdzenia, niezależny od statusu i samego poświadczenia;
- `input_hash` i `artifact_hash`;
- `verifier_id`, wersję i skrót builda;
- wynik `ACCEPTED` albo `REFUTED`;
- czas wystawienia i identyfikator algorytmu Ed25519.

Weryfikacja obejmuje podpis, tożsamość w rejestrze, wersję, build i zgodność skrótu twierdzenia. Pełne poświadczenie trafia do zastrzeżonej przestrzeni metadanych rekordu. Każdy odczyt przez `EvidenceLedger.records()` weryfikuje je ponownie.

## Reguły statusów

| Status | Warunek |
|---|---|
| OPEN / BLOCKED / CONDITIONAL | Dostępne bez atestacji; nie oznaczają dowodu |
| FORMALLY_CHECKED | Co najmniej jedna poprawna atestacja ACCEPTED od zarejestrowanej rodziny `formal` |
| INDEPENDENTLY_CHECKED | Co najmniej dwie akceptujące atestacje, różne rodziny, różne buildy i rozłączne, jawnie zadeklarowane zależności |
| REFUTED | Co najmniej jedna poprawna atestacja REFUTED od zarejestrowanej rodziny `adversarial` |

Nieznany podpisujący, obca wersja/builda, niepoprawny podpis, podmienione twierdzenie, duplikat weryfikatora lub niekompletna koperta powodują odrzucenie. Rekordy z niskim poziomem zaufania nie mogą zawierać koperty weryfikacyjnej. Użytkownik ani generator nie może sam wypełniać zastrzeżonych metadanych.

## Niezależność — ważne ograniczenie

Polityka wymusza odrębne rodziny i buildy oraz niepokrywające się identyfikatory zależności. Nie dowodzi jednak, że deklaracje są prawdziwe ani że implementacje nie mają wspólnych ukrytych zależności. Rzeczywista niezależność wymaga inwentaryzacji łańcuchów budowania, bibliotek, jąder, danych treningowych i metod weryfikacji.

## Zakres bezpieczeństwa, którego jeszcze brakuje

- rotacja, unieważnianie i okres ważności kluczy;
- sprzętowy lub zewnętrzny magazyn kluczy prywatnych;
- zaufany czas/znacznik czasu oraz polityka świeżości atestacji;
- rejestr przezroczystości i audyt zmian konfiguracji zaufania;
- globalny łańcuch hashy zdarzeń i eksport audytowy;
- przypięte, podpisane metadane pochodzenia builda i powtarzalny build weryfikatora.

Do czasu implementacji tych funkcji status ma znaczenie wyłącznie w granicach lokalnie skonfigurowanego rejestru zaufania. Podpis potwierdza, że posiadacz zarejestrowanego klucza podpisał określony wynik; sam w sobie nie dowodzi poprawności matematycznej artefaktu.
