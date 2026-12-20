# AudioViz

A music visualizer in one HTML file, in the style of the feedback visualizers
that shipped with old desktop media players. It listens to a microphone, to
audio playing in another browser tab such as the Spotify web player, or to a
local audio file, and draws waveforms and spectra into a buffer that is
zoomed, rotated, warped and faded every frame, so each picture flows into the
next.

No libraries and no build step: everything is in `audioviz.html`, using the
Web Audio API for analysis and WebGL 2 for drawing. Settings are kept in the
browser's local storage. Sound never leaves the browser.

## What it does

- Eight presets, stepped through by hand or rotated automatically after a
  dwell time you choose, optionally waiting for a beat before switching.
- Eleven colour palettes, chosen per preset from a dropdown with previews,
  with a strength slider and slow colour cycling.
- Analysis settings: FFT window size from 256 to 32768, spectrum smoothing,
  onset detection by spectral flux, energy rise, high-frequency content or bass
  energy rise, the onset threshold, the minimum gap between onsets and the
  threshold window, with a live meter for tuning them.
- Full screen, render scale, trail length, brightness and beat flash.

## What it needs

A browser with WebGL 2, served from `https://` or `http://localhost`, because
browsers only allow microphone and tab capture on a secure origin. Opened
straight from disk as a `file://` page, the demo signal and audio files still
work but the microphone and tab capture may not.

- **Microphone:** any current desktop or mobile browser.
- **Another tab's audio (Spotify web player and the like):** Chrome or Edge on
  a computer. Firefox and Safari do not share tab audio.

## How to run it

Serve the directory and open the page, for example:

```
cd AudioViz
python -m http.server 8000
```

then browse to `http://localhost:8000/audioviz.html`. Hosting the single file
anywhere that serves `https://` works the same way.

On the start screen, pick a source:

- **Visualize a Spotify tab:** play something in the Spotify web player in
  another tab, press the button, choose that tab in the browser's share window
  and keep "Also share tab audio" switched on. The browser, not the page,
  decides which tab is shared.
- **Start with microphone:** play music near the computer.
- **Try the demo signal:** a built-in, silent 124 BPM beat for trying it out.
- **Play an audio file:** pick a file from disk; it plays and is visualized.

## Keys

| Key | Action |
| --- | --- |
| Left and Right arrows, Space | Previous or next preset |
| 1 to 8 | Jump to a preset |
| C | Next colour palette |
| R | Rotation on or off |
| S | Settings |
| F, or double-click | Full screen |
| H | Hide the controls |
| Esc | Close settings and the palette list |

On a touch screen, swipe left or right to change preset.

## How it works

[HOW-IT-WORKS.md](HOW-IT-WORKS.md) walks through the audio graph, the
analysis, onset detection, the feedback shader, the preset format, the line
geometry, tone mapping and palettes, with the relevant code.

## Tests

None. The page has not yet been run against a live browser in CI, and there is
no `ci.json`.
