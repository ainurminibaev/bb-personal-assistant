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

## Long recordings

The BB core gives a voice transcription 70 seconds (BB 0.52); the BB microphone accepts up to 25 MB, about 26 minutes
of Chrome's 128 kbit/s Opus. The service fits long recordings into that:

- **Codex.** The cloud refuses a recording of ~30 minutes as a whole (HTTP 500) and takes 8 minutes in ~10 s. A
  recording longer than `SPEECH_CODEX_WHOLE_MAX_SEC` (600) is cut without re-encoding into pieces of about
  `SPEECH_CODEX_PIECE_SEC` (300), at the quietest moment near each boundary while that search stays within
  `SPEECH_QUIET_BUDGET_SEC` (3), and the pieces go in parallel (`SPEECH_CODEX_PARALLEL`, 4): 25–29 minutes in ~20 s.
  If a piece fails, the whole recording goes to the local models. An access key past its expiry is not used: the
  audio is not sent and the log says `codex login expired`.
- **Local models.** The audio is decoded once into 16-bit samples (30 minutes = 58 MB) and turned into float
  one ~22-second chunk at a time; language ID decodes only the first 20 seconds. The Russian model uses 3 threads
  on a server with 4+ cores. On a busy 4-core server this is ~15× real time: 8 minutes in ~40 s fit the BB limit,
  25 minutes (~2.5 minutes of work) do not.
- **A retry never starts over.** The same audio sent again while it is being recognised joins the running job; a
  finished result stays in the model's memory for `RESULT_TTL_SEC` (15 minutes, only while the process lives,
  never on disk). If BB gave up on a long recording, «Retry» in the composer gets the text as soon as the first
  attempt finishes, or at once.

## A recording without speech

When every engine returns an empty text, the router measures the recording (`ffmpeg volumedetect`, first 2
minutes) and logs the reason chain and the level: `ERROR empty transcript (route=… reason='codex failed: empty …')
level_max=-67dB … silent`. A loudest moment at or below `SPEECH_SILENT_MAX_DB` (−40 dB; speech peaks around −20…−3)
means the microphone recorded no voice: another input device, muted, no access. If Codex already returned an empty
text for such a recording, the local models are not started (an answer in ~1 s instead of loading a model). The
router exits with code 3 and the last stderr line `NO_SPEECH: <message>`; the BB speech service shows that message
(«В записи тишина — микрофон не записал голос … проверьте микрофон») instead of `speech_service_failed`.
Language ID on such a recording gives a random language with low confidence (e.g. `jw 0.15`, Russian 0.06).

## Profiles

| Profile | Model | Disk | Memory while working |
|---|---|---|---|
| `ru` (default) | GigaAM v3 e2e CTC (Sber, MIT), ONNX int8 + language ID VoxLingua107 (SpeechBrain, Apache-2.0) | ~0.5 GB | up to 0.8 GB (limit 1.2 GB) |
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
