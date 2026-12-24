import { IMPOSSIBLE, VersionInfo } from '@start9labs/start-sdk'

export const current = VersionInfo.of({
  version: '0.2.1:0',
  releaseNotes: {
    en_US:
      'The Jitsi bot now waits up to 30 minutes by default for the host to open the room. This also works for calendar meetings. In Configure Jitsi Bot, you can change the wait or set a local address for the media bridge.',
    es_ES:
      'El bot de Jitsi espera por defecto hasta 30 minutos a que el anfitrión abra la sala. También funciona para reuniones del calendario. En los ajustes del bot puede cambiar la espera o indicar una dirección local para el puente multimedia.',
    de_DE:
      'Der Jitsi-Bot wartet jetzt bis zu 30 Minuten, bis der Gastgeber den Raum öffnet. Das gilt auch für Kalendertermine. In den Bot-Einstellungen können Sie die Wartezeit ändern oder eine lokale Adresse für die Medienbrücke angeben.',
    pl_PL:
      'Bot Jitsi domyślnie czeka do 30 minut, aż gospodarz otworzy pokój. Dotyczy to też spotkań z kalendarza. W ustawieniach bota można zmienić czas oczekiwania lub podać lokalny adres mostka multimediów.',
    fr_FR:
      'Le bot Jitsi attend par défaut jusqu’à 30 minutes que l’hôte ouvre la salle. Cela vaut aussi pour les réunions du calendrier. Dans les réglages du bot, vous pouvez changer ce délai ou indiquer une adresse locale pour le pont multimédia.',
  },
  migrations: {
    up: async ({ effects }) => {},
    down: IMPOSSIBLE,
  },
})
