import { IMPOSSIBLE, VersionInfo } from '@start9labs/start-sdk'

export const current = VersionInfo.of({
  version: '0.2.0:0',
  releaseNotes: {
    en_US:
      'Quill 0.2. The transcript now appears while people speak. Quill separates and names speakers by voice, and remembers a voice when you ask. With a notes LLM it writes notes that link to the recording, answers questions about your meetings, and tracks action items and people. New: calendar feeds with auto-join, rooms on your Jitsi server inside Quill, bot chat commands, share links, delivery to chat webhooks and email, and a new web app. Quill downloads two small voice models (about 47 MB) on the first start.',
    es_ES:
      'Quill 0.2. La transcripción aparece ahora mientras las personas hablan. Quill separa y nombra a los hablantes por la voz, y recuerda una voz cuando usted lo pide. Con un LLM de notas escribe notas enlazadas a la grabación, responde preguntas sobre sus reuniones y sigue las tareas y las personas. Novedades: calendarios con unión automática, salas de su servidor Jitsi dentro de Quill, comandos de chat para el bot, enlaces para compartir, envío a webhooks de chat y por correo, y una nueva aplicación web. Quill descarga dos modelos de voz pequeños (unos 47 MB) en el primer inicio.',
    de_DE:
      'Quill 0.2. Das Transkript erscheint jetzt, während gesprochen wird. Quill trennt und benennt Sprecher anhand der Stimme und merkt sich eine Stimme, wenn Sie es wünschen. Mit einem Notizen-LLM schreibt Quill Notizen mit Verweisen auf die Aufnahme, beantwortet Fragen zu Ihren Besprechungen und verfolgt Aufgaben und Personen. Neu: Kalender mit automatischem Beitritt, Räume Ihres Jitsi-Servers direkt in Quill, Chat-Befehle für den Bot, Freigabelinks, Versand an Chat-Webhooks und per E-Mail sowie eine neue Web-App. Quill lädt beim ersten Start zwei kleine Stimmmodelle (etwa 47 MB) herunter.',
    pl_PL:
      'Quill 0.2. Transkrypcja pojawia się teraz w trakcie rozmowy. Quill rozdziela i nazywa mówców na podstawie głosu oraz zapamiętuje głos, gdy o to poprosisz. Z modelem LLM do notatek pisze notatki z odnośnikami do nagrania, odpowiada na pytania o spotkania oraz śledzi zadania i osoby. Nowości: kalendarze z automatycznym dołączaniem, pokoje na Twoim serwerze Jitsi wewnątrz Quill, polecenia czatu dla bota, linki do udostępniania, wysyłka do webhooków czatu i e-mailem oraz nowa aplikacja internetowa. Przy pierwszym uruchomieniu Quill pobiera dwa małe modele głosu (około 47 MB).',
    fr_FR:
      'Quill 0.2. La transcription apparaît maintenant pendant que les personnes parlent. Quill sépare et nomme les intervenants d’après leur voix, et mémorise une voix quand vous le demandez. Avec un LLM de notes, il rédige des notes liées à l’enregistrement, répond aux questions sur vos réunions et suit les actions et les personnes. Nouveautés : calendriers avec participation automatique, salles de votre serveur Jitsi dans Quill, commandes de chat pour le bot, liens de partage, envoi vers des webhooks de chat et par e-mail, et une nouvelle application web. Quill télécharge deux petits modèles de voix (environ 47 Mo) au premier démarrage.',
  },
  migrations: {
    up: async ({ effects }) => {},
    down: IMPOSSIBLE,
  },
})
