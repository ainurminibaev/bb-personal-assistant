# Speech service

One speech-to-text service per server. The BB microphone, Telegram bridge and agents share the local models.
The entry point is `voice-to-text <audio-file> [--source bb|bot] [--lang auto|ru|tt|en|ar]`.

## Order

| Order | What happens |
|---|---|
| `codex-first`, source `bb` | The BB microphone and `bb voice transcribe` try Codex with the caller's login. On an error, empty text or no login they fall back to the local models. |
| `codex-first`, source `bot` (default) | With both profiles and `--lang auto`, identify the language first. For Tatar or the Turkic matches below, use the multilingual model with Codex as a fallback. For other languages, try Codex first and reuse the language result if a local fallback is needed. A failed language-ID request or a single installed profile uses the BB order. |
| `local-only`, either source | Audio stays on the server and only the local models run. |

With both local profiles, a Russian probability at or above `SPEECH_RU_MIN` (default `0.60`) selects GigaAM for
local transcription. A lower value selects the multilingual model. In bot mode, a language-ID result of `tt` puts
the multilingual model first. So does a Russian probability below the threshold when the winning label is one of
the [Turkic labels in VoxLingua107](https://huggingface.co/speechbrain/lang-id-voxlingua107-ecapa/blob/main/label_encoder.txt)
(`az`, `ba`, `kk`, `tk`, `tr`, `tt`, `uz`). The language service already groups several of those labels into
`tt`, so a `tt` result can represent related speech. When Codex goes first and returns Turkic text in Latin script,
the router uses the multilingual model if installed, in either source mode.

An explicit language bypasses language ID. `--lang tt|ar` goes straight to the multilingual model when it is
installed. Telegram uses `--lang auto` and the default bot source. The `voice-to-text` log records the mode and
route, plus the language-ID result or error and elapsed time when a bot request uses language ID.

## Profiles

| Profile | Model | Disk | Memory while working |
|---|---|---|---|
| `ru` (default) | GigaAM v3 e2e CTC (Sber, MIT), ONNX int8 + language ID VoxLingua107 (SpeechBrain, Apache-2.0) | ~0.5 GB | up to 0.8 GB |
| `multi` | omniASR CTC 300M v2 (Apache-2.0), int8 — Tatar, English, Arabic and others | ~1.6 GB | up to 1.5 GB |

Models start on the first request (systemd socket on loopback) and exit when idle (Russian after 10 minutes,
multilingual after 2): no memory is used at rest. The first request after a pause waits for the model to load
(Russian ~4 s, multilingual ~25 s).

## Install

On the server, as root:

```sh
deploy/speech/install.sh --organization <organization repository>/organization.yml
```

The organization file chooses the profiles and the order; the language of the organization is the default
language. Options `--profiles`, `--order`, `--lang`, `--ru-port`, `--multi-port` override it.

```yaml
language: ru
speech:
  profiles: [ru, multi]
  order: codex-first
```

Models are downloaded from their original sources (Hugging Face) at pinned revisions and checked by checksum; the
Russian models are converted to ONNX once in a temporary environment that is removed afterwards. Without network,
or when a source is unreachable, the service gets the state `needs_setup` with the reason — the installer does not
fail. The state is in `/var/lib/bb-speech/state.json` and in `setup.py tools status`.

Then point the bridge at the router: setting "voice router path" = `/usr/local/bin/voice-to-text`. Agents under
their own accounts need the model ports allowed in their firewall (`install-agent.sh --allow-port`).

`install.sh router` updates the router by itself. `install.sh status` prints the state.
`install.sh remove [--purge]` removes the service (with `--purge` — models and settings too).
