# apeSketch for Android

Decision: [ADR 0017](../AProjects/adrs/0017-android-app-tablet-owned-notes.md).
Plan: [specs/android-app.md](../AProjects/specs/android-app.md).

**Now: phase A0, the ink trial.** One screen that saves nothing, with our ink and
Google's `androidx.ink` one at a time, to compare with the board in Chrome.
Only the S Pen draws; fingers and palms are ignored.

| Module | Holds |
|---|---|
| `ink` | The brush of `brush.js` / `ink.js`, ported to plain Kotlin. Tested on the JVM against `tests/fixtures/brush_cases.json` |
| `app` | The Android screens |

## Build

Needs a JDK 21 and the Android SDK (platform 37, build tools). Point
`JAVA_HOME` at the JDK and put `sdk.dir=...` in `local.properties` (not tracked).

```powershell
.\gradlew :ink:test              # the brush against the board's own output
.\gradlew :app:assembleRelease   # app\build\outputs\apk\release\app-release.apk
adb install -r app\build\outputs\apk\release\app-release.apk
```

Judge latency on the release build only: a debug build is slower.

## Filming the trial

- Choose by hand between our ink (the board's brush) and Smooth ink (`SmoothInk.kt`,
  a trial: it matches no fixture and the board does not have it). Film the winner.
- Compare it with `androidx.ink` and the board in Chrome, all with the default
  2.5 px pen. The app shows the screen's rate; it must say 120 Hz.
- Film ours and Google's twice, with prediction off and on. Off compares the
  drawing paths. On is what the person feels, but the predictions differ: ours
  is capped at 24 px ahead like the board's, Google's is not.
- Chrome over USB, without opening the LAN: start a host on a scratch root, then
  `adb reverse` its HTTP and WebSocket ports and open `http://localhost:<port>/`.

## Changing the brush

`brush.js` and `ink.js` come first. Then regenerate the fixture (the command is
at the top of `tests/js/brush_cases.mjs`), and make `:ink:test` pass.
`tests/test_brush_cases.py` fails while the fixture is stale.

Not ported: the chalk brush, the chisel tip, dashes and arrow heads.
