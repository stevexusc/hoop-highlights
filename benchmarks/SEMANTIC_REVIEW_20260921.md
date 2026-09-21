# Semantic review and trajectory-filter pilot

## Evidence and scope

Reviewed timestamped original-video frame strips for all 13 normal-speed selections.
Edits 8 and 10 remain excluded. Labels are **AI-reviewed proposals**, not human-confirmed
training labels. No model was trained and no player identity was assigned.

Ten selections appear to contain a single main shot; edits 1, 9 and 15 contain apparent
multiple-attempt/rebound sequences requiring separate event labels. Several legible
jerseys read black/red #32. The user subsequently confirmed this jersey as the reel target
for September 20; individual event attributions remain unconfirmed. Approximate
rim-review intervals and visual notes are in the ignored private dataset. Coarse sampled
frames cannot establish exact basket instants; inferred makes remain `likely_make`.

## Whole-source pilot: DJI source 0087

Ran the existing trajectory verifier on **all 42 frozen proposals** for the first source,
using original media, static first-frame rim geometry, retries and uncertainty retention.
Selected edit times were not used to choose or filter proposals. This pilot covers two
human selections, not all 13 or a held-out game.

| Policy after trajectory analysis | Planned clips | Selected-time coverage | Edits >=90% covered | Review seconds |
| --- | ---: | ---: | ---: | ---: |
| Keep uncertain + accepted crossings | 26 | 95.478% | 2/2 | 358.280 |
| Accepted crossings only | 3 | 0% | 0/2 | 30.000 |

Both policies use the existing opt-in 2-second extra lead-in and 20-second merge cap.
The verifier classified 3 proposals as crossing and 39 as uncertain/no crossing observed.
Those classifications are algorithm outputs, **not manually verified basket truth**.

## Decision

Do **not** enable verified-only filtering: this pilot loses both wanted selections.
Static geometry is a known risk because camera framing shifts; this experiment does not
isolate drift from ball tracking/occlusion failures. Retaining uncertain events is essential.
Production behavior remains unchanged. The 210-clip full-game plan has not been reduced
to an accurate player-specific reel by this work.

Next: use the confirmed black/red #32 target; inspect dense per-attempt rim frames; test per-segment
or automatically tracked rim calibration across whole sources; re-run this audit and
require selected-play retention before filtering. Evaluate another game before changing
defaults. Never use the selected windows themselves as an inference-time filter.
