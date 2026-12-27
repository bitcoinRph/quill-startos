import { IMPOSSIBLE, VersionInfo } from '@start9labs/start-sdk'

export const current = VersionInfo.of({
  version: '0.3.0:0',
  releaseNotes: {
    en_US:
      'Notes are not written by themselves if the switch is off. Version 0.2.2 saved it as off even if you never chose that. An update keeps it off. In Quill → Actions → Configure Notes LLM, choose a model and turn on Write notes automatically. ' +
      'New: record a call from your browser with your microphone and the call sound. Sound is saved as it arrives and can be recovered after a crash or a power cut. AI notes are now private drafts: check them, then click Save reviewed notes to publish. The checks miss mistakes, so read every task and number. Try a short recording first. Make a backup before you update, and do not update during a call.',
    es_ES:
      'La versión 0.2.2 desactivó las notas automáticas incluso si no lo elegiste. La actualización no las activa. En Quill → Acciones → Configure Notes LLM, elige un modelo y activa Write notes automatically. ' +
      'Novedades: grabe una llamada desde el navegador con su micrófono y el sonido de la llamada. El sonido se guarda a medida que llega y se puede recuperar tras un fallo o un corte de luz. Las notas de IA ahora son borradores privados: revíselas y pulse Save reviewed notes para publicarlas. Las comprobaciones no detectan todos los errores, así que lea cada tarea y cada cifra. Haga primero una grabación corta. Haga una copia de seguridad antes de actualizar y no actualice durante una llamada.',
    de_DE:
      'Version 0.2.2 hat automatische Notizen auch ohne Ihre Wahl ausgeschaltet. Beim Update bleiben sie aus. Wählen Sie in Quill → Aktionen → Configure Notes LLM ein Modell und schalten Sie Write notes automatically ein. ' +
      'Neu: Nehmen Sie ein Gespräch im Browser mit Ihrem Mikrofon und dem Ton des Gesprächs auf. Der Ton wird laufend gespeichert und lässt sich nach einem Absturz oder Stromausfall wiederherstellen. KI-Notizen sind jetzt private Entwürfe: Prüfen Sie sie und klicken Sie auf Save reviewed notes, um sie zu veröffentlichen. Die Prüfung übersieht Fehler, lesen Sie daher jede Aufgabe und jede Zahl. Machen Sie zuerst eine kurze Aufnahme. Erstellen Sie vor dem Update ein Backup und aktualisieren Sie nicht während eines Gesprächs.',
    pl_PL:
      'Wersja 0.2.2 wyłączyła automatyczne notatki nawet bez Twojej decyzji. Aktualizacja tego nie zmienia. W Quill → Akcje → Configure Notes LLM wybierz model i włącz Write notes automatically. ' +
      'Nowość: nagrywaj rozmowę w przeglądarce z mikrofonem i dźwiękiem rozmowy. Dźwięk jest zapisywany na bieżąco i można go odzyskać po awarii lub zaniku zasilania. Notatki AI są teraz prywatnymi szkicami: sprawdź je i kliknij Save reviewed notes, aby je opublikować. Kontrola nie wykrywa wszystkich błędów, dlatego przeczytaj każde zadanie i każdą liczbę. Najpierw zrób krótkie nagranie. Przed aktualizacją wykonaj kopię zapasową i nie aktualizuj w trakcie rozmowy.',
    fr_FR:
      'La version 0.2.2 a désactivé les notes automatiques même sans choix de votre part. La mise à jour ne les active pas. Dans Quill → Actions → Configure Notes LLM, choisissez un modèle et activez Write notes automatically. ' +
      'Nouveau : enregistrez un appel depuis le navigateur avec votre micro et le son de l’appel. Le son est enregistré au fur et à mesure et peut être récupéré après une panne ou une coupure de courant. Les notes de l’IA sont désormais des brouillons privés : vérifiez-les, puis cliquez sur Save reviewed notes pour les publier. Les contrôles laissent passer des erreurs, lisez donc chaque tâche et chaque chiffre. Faites d’abord un court enregistrement. Faites une sauvegarde avant la mise à jour et ne mettez pas à jour pendant un appel.',
  },
  migrations: {
    up: async ({ effects }) => {},
    down: IMPOSSIBLE,
  },
})
