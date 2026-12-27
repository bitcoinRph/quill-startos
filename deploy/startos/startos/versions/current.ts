import { IMPOSSIBLE, VersionInfo } from '@start9labs/start-sdk'

export const current = VersionInfo.of({
  version: '0.2.2:0',
  releaseNotes: {
    en_US:
      'Notes are not written by themselves if the switch is off. Version 0.2.2 saved it as off even if you never chose that. An update keeps it off. In Quill → Actions → Configure Notes LLM, choose a model and turn on Write notes automatically. ' +
      'Fixes for lost words and wrong status: a recording goes on after a short network drop, a stopped meeting stays stopped, a full disk no longer leaves a meeting stuck, and old words are kept when their audio is gone. Security: secret tokens no longer appear in the log, and an imported session can no longer reach files outside its own folder. If you ever passed an API key in an address (?token=), create a new key.',
    es_ES:
      'La versión 0.2.2 desactivó las notas automáticas incluso si no lo elegiste. La actualización no las activa. En Quill → Acciones → Configure Notes LLM, elige un modelo y activa Write notes automatically. ' +
      'Corrige palabras perdidas y estados erróneos: la grabación continúa tras un corte breve de red, una reunión detenida sigue detenida, un disco lleno ya no deja una reunión bloqueada y se conservan las palabras cuyo audio ya no existe. Seguridad: los tokens secretos ya no aparecen en el registro y una sesión importada ya no puede acceder a archivos fuera de su carpeta. Si alguna vez incluyó una clave de API en una dirección (?token=), cree una nueva.',
    de_DE:
      'Version 0.2.2 hat automatische Notizen auch ohne Ihre Wahl ausgeschaltet. Beim Update bleiben sie aus. Wählen Sie in Quill → Aktionen → Configure Notes LLM ein Modell und schalten Sie Write notes automatically ein. ' +
      'Behebt verlorene Wörter und falsche Statusanzeigen: Die Aufnahme läuft nach einer kurzen Netzunterbrechung weiter, ein beendetes Meeting bleibt beendet, eine volle Festplatte lässt kein Meeting mehr hängen, und Wörter bleiben erhalten, wenn ihre Tonaufnahme fehlt. Sicherheit: Geheime Tokens stehen nicht mehr im Protokoll, und eine importierte Sitzung erreicht keine Dateien außerhalb ihres Ordners mehr. Falls Sie je einen API-Schlüssel in einer Adresse (?token=) verwendet haben, erstellen Sie einen neuen.',
    pl_PL:
      'Wersja 0.2.2 wyłączyła automatyczne notatki nawet bez Twojej decyzji. Aktualizacja tego nie zmienia. W Quill → Akcje → Configure Notes LLM wybierz model i włącz Write notes automatically. ' +
      'Poprawki utraconych słów i błędnych stanów: nagrywanie trwa po krótkiej przerwie w sieci, zatrzymane spotkanie pozostaje zatrzymane, pełny dysk nie blokuje już spotkania, a słowa zostają, gdy ich nagranie zniknęło. Bezpieczeństwo: tajne tokeny nie trafiają już do dziennika, a zaimportowana sesja nie sięga do plików poza swoim folderem. Jeśli klucz API był kiedykolwiek podany w adresie (?token=), utwórz nowy.',
    fr_FR:
      'La version 0.2.2 a désactivé les notes automatiques même sans choix de votre part. La mise à jour ne les active pas. Dans Quill → Actions → Configure Notes LLM, choisissez un modèle et activez Write notes automatically. ' +
      'Corrige des mots perdus et des états erronés : l’enregistrement continue après une brève coupure réseau, une réunion arrêtée le reste, un disque plein ne bloque plus une réunion et les mots sont conservés quand leur audio a disparu. Sécurité : les jetons secrets n’apparaissent plus dans le journal et une session importée ne peut plus atteindre de fichiers hors de son dossier. Si vous avez déjà mis une clé API dans une adresse (?token=), créez-en une nouvelle.',
  },
  migrations: {
    up: async ({ effects }) => {},
    down: IMPOSSIBLE,
  },
})
