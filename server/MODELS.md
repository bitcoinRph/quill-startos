# Speech models

Quill downloads its speech model files on first start and checks each one
against a pinned SHA-256. It tries three sources, in this order:

1. the `models-3` release of this repository (the mirror);
2. the `models-2` release of this repository (the previous mirror release: it
   holds every file except the small model, and it serves while `models-3` is
   not yet published);
3. the publisher's release in
   [k2-fsa/sherpa-onnx](https://github.com/k2-fsa/sherpa-onnx): `asr-models`
   for the speech models, `speaker-recongition-models` (the publisher's
   spelling) for the voice model, `speaker-segmentation-models` for the
   segmentation model.

The publisher replaces its files in place when it re-exports a model, and a
replaced file fails the pinned digest. The mirror keeps one fixed copy of each
file, so a change at the publisher cannot break an install.

| File | SHA-256 | Copied from |
| --- | --- | --- |
| `sherpa-onnx-nemo-parakeet-tdt-0.6b-v3-int8.tar.bz2` | `a2bc508667e1016024d4a335627c1f3d866a0b9e70a2279fed299b18e756e3d1` | publisher's export of 2026-12-14 |
| `sherpa-onnx-nemo-parakeet-tdt-0.6b-v2-int8.tar.bz2` | `6fc4426b54aa549a0019b8a75b8dea59164e71790a37ac56a045ad57f915f714` | publisher's export of 2026-11-07 |
| `sherpa-onnx-nemo-parakeet_tdt_transducer_110m-en-36000-int8.tar.bz2` | `f628312e9fdf8686374cb01a69425c41732529d540860311f16f37cbc32cfe9b` | publisher's file (108035095 bytes) |
| `silero_vad.onnx` | `9e2449e1087496d8d4caba907f23e0bd3f78d91fa552479bb9c23ac09cbb1fd6` | publisher's file |
| `nemo_en_titanet_small.onnx` | `ad4a1802485d8b34c722d2a9d04249662f2ece5d28a7a039063ca22f515a789e` | publisher's file (40257283 bytes) |
| `sherpa-onnx-pyannote-segmentation-3-0.tar.bz2` | `24615ee884c897d9d2ba09bb4d30da6bb1b15e685065962db5b02e76e4996488` | publisher's file (6958444 bytes); Quill keeps `model.onnx` from it |

The two speaker models are optional. Quill fetches them after the speech models, only
while voice identification is on (`speakers.enabled`). It never delays
`model_ready`, and a failed download only turns voice identification off (or, for the segmentation model, falls back to
clustering whole utterances), with
the reason shown on `GET /api/v1/voices`.

`server/models.sha256` holds the same digests in `sha256sum` format. The
`Model mirror` workflow publishes the release from it, and a test keeps it
equal to the pins in `server/quill_server/models.py`.

## Rules for the mirror

- Never replace a file in a `models-N` release.
- To adopt a new export: verify that it transcribes correctly, put its digest
  first in `models.py` and in `models.sha256`, raise the release tag to
  `models-N+1` in `models.py` and in `.github/workflows/models.yml`, then run
  the workflow.
- A new release carries every file of the one before it. The workflow copies
  those files from the previous release, not from the publisher, which may have
  replaced them since. `models-2` adds the two speaker models to the files of
  `models-1`; `models-3` adds the small model (`parakeet-tdt-110m-en-int8`) to
  the files of `models-2`.

## Licences and attribution

- **Parakeet TDT 0.6B v3 and v2.** The weights are NVIDIA's
  [parakeet-tdt-0.6b-v3](https://huggingface.co/nvidia/parakeet-tdt-0.6b-v3) and
  [parakeet-tdt-0.6b-v2](https://huggingface.co/nvidia/parakeet-tdt-0.6b-v2),
  trained by NVIDIA and licensed under
  [CC BY 4.0](https://creativecommons.org/licenses/by/4.0/). The ONNX exports
  were produced by the sherpa-onnx project (Apache-2.0). The mirrored archives
  are unmodified copies, and each one carries its own README. NVIDIA does not
  endorse this package.
- **Parakeet TDT 110M (English).** NVIDIA's `parakeet-tdt_ctc-110m`, trained on
  36,000 hours of English (punctuation and capitals), exported to ONNX by the
  sherpa-onnx project (Apache-2.0). The licence is stated on NVIDIA's model card
  (https://huggingface.co/nvidia/parakeet-tdt_ctc-110m): CC BY 4.0 as recalled,
  but the card was not reachable when this file was added and the archive
  carries no licence file, so this is not re-checked. The mirrored archive is an
  unmodified copy. NVIDIA does not endorse this package.
- **TitaNet-small.** NVIDIA's
  [speakerverification_en_titanet_large](https://huggingface.co/nvidia/speakerverification_en_titanet_large)
  family (the small variant), licensed under
  [CC BY 4.0](https://creativecommons.org/licenses/by/4.0/) and exported to ONNX
  by the sherpa-onnx project (Apache-2.0). Unmodified copy. NVIDIA does not
  endorse this package.
- **pyannote segmentation 3.0.** By CNRS, MIT licence
  ([pyannote/segmentation-3.0](https://huggingface.co/pyannote/segmentation-3.0)),
  exported to ONNX by the sherpa-onnx project. The mirrored archive is an
  unmodified copy and carries the licence.
- **Silero VAD.** By the [Silero Team](https://github.com/snakers4/silero-vad),
  MIT licence. Unmodified copy.
