import { IMPOSSIBLE, VersionInfo } from '@start9labs/start-sdk'

export const current = VersionInfo.of({
  version: '0.1.3:1',
  releaseNotes: {
    en_US:
      'Fixes the speech model download, which failed its integrity check after the publisher replaced the model files. Frees about 1 GB of RAM when Quill is idle, makes paged transcript reads for agents and Granola-compatible tools much faster, and makes the package smaller.',
    es_ES:
      'Corrige la descarga del modelo de voz, que fallaba la comprobación de integridad después de que el editor sustituyera los archivos del modelo. Libera cerca de 1 GB de RAM cuando Quill está inactivo, acelera mucho la lectura paginada de transcripciones para agentes y herramientas compatibles con Granola, y reduce el tamaño del paquete.',
    de_DE:
      'Behebt den Download des Sprachmodells, der die Integritätsprüfung nicht bestand, nachdem der Herausgeber die Modelldateien ersetzt hatte. Gibt etwa 1 GB RAM frei, wenn Quill im Leerlauf ist, beschleunigt das seitenweise Lesen von Transkripten für Agenten und Granola-kompatible Werkzeuge deutlich und verkleinert das Paket.',
    pl_PL:
      'Naprawia pobieranie modelu mowy, które nie przechodziło kontroli integralności po tym, jak wydawca podmienił pliki modelu. Zwalnia około 1 GB pamięci RAM, gdy Quill jest bezczynny, znacznie przyspiesza stronicowany odczyt transkrypcji przez agentów i narzędzia zgodne z Granola oraz zmniejsza rozmiar pakietu.',
    fr_FR:
      'Corrige le téléchargement du modèle vocal, qui échouait au contrôle d’intégrité depuis que l’éditeur avait remplacé les fichiers du modèle. Libère environ 1 Go de RAM quand Quill est inactif, accélère nettement la lecture paginée des transcriptions pour les agents et les outils compatibles Granola, et réduit la taille du paquet.',
  },
  migrations: {
    up: async ({ effects }) => {},
    down: IMPOSSIBLE,
  },
})
