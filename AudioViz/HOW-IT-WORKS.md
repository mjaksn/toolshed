# How AudioViz works

## Overview

AudioViz is one self-contained HTML file, `audioviz.html`: no libraries, no build step, about 800 lines of HTML, CSS and JavaScript. It reads audio with the Web Audio API and draws with WebGL 2. The look comes from the same trick MilkDrop used: every frame starts from the previous frame, slightly zoomed, rotated and warped, then dimmed, and new waveforms are drawn on top. Old images keep flowing away while new ones arrive, which produces the trails and tunnels.

Each animation frame runs the same five steps:

1. **Analyze** the audio: band levels, waveform, spectrum and onset detection.
2. **Ask the current preset** for this frame’s parameters (zoom, rotation, decay, waves, shapes).
3. **Warp pass**: draw the previous frame into a second buffer through the preset’s warp shader.
4. **Draw pass**: add the waveforms and shapes to that buffer with additive blending.
5. **Composite pass**: copy the buffer to the screen with tone mapping, mirroring and the color palette, then swap the two buffers.

```mermaid
flowchart LR
    A["Audio input<br/>mic, Spotify tab, file or demo"] --> B["Analysis<br/>bands, waveform, spectrum, onsets"]
    B --> C["Preset frame()<br/>zoom, rotation, decay, waves, shapes"]
    C --> D["Warp pass<br/>reads the old frame, zooms, warps, dims it"]
    D --> E["Draw pass<br/>adds waves and shapes with additive glow"]
    E --> F["Composite<br/>tone map, echo, palette, to the screen"]
    E -. "buffers swap: the next frame warps this one" .-> D
```

The buffer the draw pass writes becomes the input of the next frame’s warp pass, which is where the trails come from.

The loop is capped near 60 frames per second, so motion speed is the same on 120 Hz displays. Per-frame values like zoom and decay are also scaled by the real frame time, so a slow frame doesn’t slow the motion down.

```js
function loop(now){
  requestAnimationFrame(loop);
  if(now - last < 1000/63) return;          // cap near 60 fps
  const dt = Math.min(0.1, (now - last)/1000); last = now; t += dt;
  analyze(dt);                               // step 1
  if(S.rotate && started && t - presetStart > S.dwell){
    if(!S.beatSync || onsetNow || t - presetStart > S.dwell + 4) nextPreset(1);
  }
  render(dt);                                // steps 2 to 5
}
```

## Audio input

Every source feeds one small Web Audio graph: source, then a gain node (the Input gain slider), then an AnalyserNode. The analyser also connects to the speakers through a muted gain node, because some browsers only process nodes that lead to the output.

```js
actx = new AudioContext();
gainNode = actx.createGain();
analyser = actx.createAnalyser();
const mute = actx.createGain(); mute.gain.value = 0;
gainNode.connect(analyser); analyser.connect(mute); mute.connect(actx.destination);
```

There are four sources:

| Source | How it’s captured | Heard through speakers? |
| --- | --- | --- |
| Spotify tab | `getDisplayMedia` tab capture with audio | Yes, Spotify keeps playing |
| Microphone | `getUserMedia` | No, it’s the room sound |
| Audio file | `<audio>` element through `createMediaElementSource` | Yes |
| Demo signal | Oscillators and filtered noise scheduled in Web Audio | No, it’s silent |

The microphone turns off echo cancellation, noise suppression and auto gain, because those filters flatten music and make beats harder to find.

**Spotify tab.** Spotify’s Web Playback SDK plays protected (DRM) audio that a page can’t read, so the visualizer captures the browser tab instead. Chrome and Edge let a page ask for another tab’s video and audio. The page keeps only the audio track and asks the browser not to mute the tab locally.

```js
const s = await navigator.mediaDevices.getDisplayMedia({
  video: { displaySurface: 'browser', frameRate: 1, width: 320, height: 240 },
  audio: { echoCancellation: false, noiseSuppression: false,
           autoGainControl: false, suppressLocalAudioPlayback: false },
  selfBrowserSurface: 'exclude', surfaceSwitching: 'include'
});
const at = s.getAudioTracks()[0];          // missing if 'share tab audio' was off
srcNode = actx.createMediaStreamSource(new MediaStream([at]));
srcNode.connect(gainNode);
```

The video track is required by the API, so it’s requested at 1 frame per second and tiny to keep its cost low. If the audio track ends (the person stops sharing), the page shows a short message and drops back to no input.

### How browser tab sharing works

The browser, not the page, picks the tab. Tab audio comes from the Screen Capture API, the same general-purpose API video calls use to share a screen. A page can only ask for “a display surface”. It can’t name a tab, list the open tabs or read their titles. Nothing here is specific to Spotify: the same steps capture any tab, window or screen.

1. **The page asks.** It calls `navigator.mediaDevices.getDisplayMedia()`. The call must come from a click or key press (a “transient activation”), otherwise the browser refuses with an `InvalidStateError`. That’s why sharing starts from a button.
2. **The browser shows its own picker.** The window is drawn by the browser outside the page, with panes for tabs, windows and entire screens. The page can’t see or change what’s in it.
3. **The person chooses.** When a tab is picked, Chrome and Edge show an “Also share tab audio” switch. Switching it off returns video only.
4. **The page gets a stream.** The promise resolves to a `MediaStream` with one video track and, if audio was allowed, one audio track. Besides those tracks the page learns almost nothing about the source. A cancel rejects with `NotAllowedError`.
5. **The browser keeps control.** While sharing, it shows a sharing indicator with a Stop button, and the shared tab is marked. Stopping ends the tracks, which fires each track’s `ended` event.

The options a page passes are hints about how the picker looks. They can’t narrow the choices: the spec says options are applied only after the person has chosen.

| Option | What it does | Value here |
| --- | --- | --- |
| `video.displaySurface` | Which pane the picker opens on | `'browser'`, so tabs show first |
| `selfBrowserSurface` | Whether the requesting tab is offered | `'exclude'`, which avoids sharing the visualizer into itself |
| `surfaceSwitching` | Shows a “Share this tab instead” button during sharing | `'include'` |
| `preferCurrentTab` | Offers the requesting tab as the main choice | `false` |
| `systemAudio` | Whether whole-system audio is offered when sharing a screen | `'include'` |
| `audio.suppressLocalAudioPlayback` | Whether the captured tab is muted on your speakers | `false`, so Spotify stays audible |

A few rules hold for every page:

- **Video is required.** The API always returns a video track, and `video: false` throws a `TypeError`. AudioViz asks for a tiny 1-frame-per-second video and ignores it.
- **Permission is asked every time.** Browsers never remember a yes for screen sharing, so each new share opens the picker.
- **Frames need permission from their parent.** A page inside an `<iframe>` can share only if the parent page allows the `display-capture` permission. Without it the call fails with `NotAllowedError`, which is why a copy of the page embedded in another site may be refused.
- **Audio support varies.** Chrome and Edge on a computer offer tab audio. Whether window or whole-screen audio is offered depends on the operating system. Firefox and Safari return no audio track.

AudioViz handles the two common failure cases by checking for the audio track and listening for the share ending:

```js
const at = s.getAudioTracks()[0];
if(!at){                                   // 'Also share tab audio' was off
  s.getTracks().forEach(x => x.stop());
  fail('That share had no sound. Choose the Spotify tab again and keep "Also share tab audio" on.');
  return;
}
at.addEventListener('ended', () => {       // Stop sharing was pressed, or the tab closed
  stopSource(); toast('Tab sharing stopped.');
});
```

### Demo signal

A 124 BPM pattern is scheduled 250 ms ahead with a 40 ms timer: a pitched-down sine kick every beat, a band-passed noise snare, high-passed noise hi-hats and a filtered sawtooth bass line, over a quiet detuned pad. It only goes to the analyser, so nothing plays out loud.

## Audio analysis

Each frame reads two arrays from the analyser: the time-domain waveform (`getFloatTimeDomainData`, one value per sample) and the spectrum in decibels (`getFloatFrequencyData`, one value per FFT bin). The FFT window size setting is the analyser’s `fftSize`, from 256 to 32768 samples. A larger window resolves bass notes better but reacts more slowly. Spectrum smoothing is the analyser’s `smoothingTimeConstant`.

**Silence gate.** The RMS level of the waveform drives a gate between 0 and 1. Below about 0.0012 RMS everything reads as silence, so room noise doesn’t make the visuals twitch.

```js
const rms = Math.sqrt(sumOfSquares / L);
gate += (smoothstep(0.0012, 0.006, rms) - gate) * 0.25;
```

**Bass, mid and treble.** Each bin’s decibel value becomes a linear magnitude, and its power is added to one of three bands: under 250 Hz, 250 Hz to 2 kHz, and 2 to 10 kHz. Like MilkDrop, the band values are relative to their own 5-second average, so 1.0 means normal loudness for this song and 2.0 means twice as loud as usual. That keeps presets reacting the same way to quiet and loud music. Each band has a fast copy (about 50 ms) and a slower attenuated copy (about 300 ms) that presets use for smooth motion.

```js
const raw = [Math.sqrt(bass), Math.sqrt(mid), Math.sqrt(treb)];
for(let j = 0; j < 3; j++){
  if(gate > 0.5) band.avg[j] += (raw[j] - band.avg[j]) * kAvg;   // 5 s average
  const rel = clamp(raw[j] / (band.avg[j] + 1e-9), 0, 3) * gate;
  band.fast[j] += (rel - band.fast[j]) * kFast;                   // ~50 ms
  band.att[j]  += (rel - band.att[j])  * kAtt;                    // ~300 ms
}
```

The smoothing constants come from `1 - Math.exp(-dt / tau)`, which gives the same response at any frame rate.

**Waveform.** Like an oscilloscope trigger, the code finds the first point where the signal crosses zero going up and reads 256 points from there. That keeps the drawn waveform from jittering sideways between frames. An automatic level control scales the trace so quiet and loud input draw at a similar size.

**Spectrum.** The bins are grouped into 64 bars spaced logarithmically from 40 Hz to 14 kHz, which matches how we hear pitch. Each bar takes the loudest bin in its range, maps -95 to -30 dB onto 0 to 1, and falls back slowly after a peak.

## Onset detection

An onset is the start of a new sound, such as a kick, a snare or a chord change. Onsets trigger the beat pulse (`A.beat` jumps to 1 and fades over about 160 ms), the screen flash, some preset changes, and the beat-synced preset switch. Detection has two parts: a detection function that rises when something new starts, and an adaptive threshold that decides when it rose enough.

**Detection functions.** The Onset detection method setting picks one of four:

| Method | What it measures | Good for |
| --- | --- | --- |
| Spectral flux | Sum of how much each bin got louder since the last frame, on a log scale | Most music; the default |
| Energy rise | Increase in total power, relative to its 2-second average | Loud, simple beats |
| High-frequency content | Increase in power weighted by bin number, so highs count more | Hi-hats, snares, percussive tracks |
| Bass energy rise | Increase in power under 250 Hz | Kick drums in electronic music |

```js
const d = Math.log1p(1000 * v) - Math.log1p(1000 * prevMag[i]);
if(d > 0) flux += d;                  // only rises count, per bin
// ...
switch(S.onset){
  case 'energy': d = Math.max(0, E - prevE)  / (avgE + 1e-12); break;
  case 'hfc':    d = Math.max(0, Hf - prevH) / (avgH + 1e-12); break;
  case 'bass':   d = Math.max(0, b - prevB)  / (avgB + 1e-12); break;
  default:       d = flux / n * 10;
}
```

The analyser only gives magnitudes, not phase, so phase-based and complex-domain methods aren’t possible here.

**Adaptive threshold.** The page keeps the detection values from the last few seconds (the Threshold window setting). The threshold is their mean plus k standard deviations, where k is the Onset threshold setting. An onset fires when the value is above the threshold, still rising, the gate says there’s sound, and enough time has passed since the last onset (the Minimum gap setting).

```js
const thr = mean + S.sensitivity * sd;
if(cnt > 6 && gate > 0.5 && d > thr && d >= dPrev &&
   (now - lastOnset) * 1000 >= S.minGap){
  lastOnset = now; A.onsets++; A.beat = 1; onsetNow = true;
}
```

Because the threshold follows the recent history, it adapts to quiet passages and loud drops without manual tuning. The meter in Settings plots the detection value, the dashed threshold line and a pink tick for each onset, which makes tuning by eye easy.

## Feedback rendering

The picture lives in two textures of the same size, A and B. Each frame reads one and writes the other, then they swap (ping-pong). They are half-float (`RGBA16F`) when the GPU supports rendering to them, which avoids the banding and stuck dim pixels that 8-bit buffers get after many dimming passes. The textures are smaller than the screen by the Render scale setting, and the composite pass scales them up.

**The warp shader** runs once per pixel of the new frame and decides where in the old frame to read from. Reading from closer to the center makes the image grow outward (zoom), reading from a rotated position spins it, and so on. The steps, in order:

1. Center the coordinate and correct for aspect ratio so circles stay round.
2. Divide by the zoom and rotate by the rotation angle.
3. Add a slow sine-wave wobble scaled by `uWarp`.
4. Run the preset’s own `motion()` function (see Presets).
5. Wrap the result (clamp, mirror or repeat), sample the old frame, blend in a small blur.
6. Rotate the hue slightly, then multiply by the decay and subtract a tiny floor so trails fade fully to black.

```glsl
void main(){
  vec2 p = vUv - 0.5; p.x *= uAspect; p -= uCenter;
  float r = length(p); float ang = atan(p.y, p.x);
  p /= uZoom;
  float c = cos(uRot), s = sin(uRot); p = mat2(c, s, -s, c) * p;
  p += uWarp * 0.004 * vec2(sin(uTime*0.83 + p.y*7.0 + p.x*3.0),
                            cos(uTime*0.71 + p.x*6.0 - p.y*4.0));
  p = motion(p, r, ang);                       // preset-specific
  p += uCenter; p -= uShift; p.x /= uAspect;
  vec2 uv = wrapUv(p + 0.5);
  vec3 col = texture(uPrev, uv).rgb;
  // ...4-tap blur mixed in by uBlur...
  col = hueRot(col, uHue);
  col = max(col * uDecay - uFloor, 0.0);
  o = vec4(min(col, vec3(6.0)), 1.0);
}
```

The floor matters most for 8-bit buffers. Without it, a value of 1/255 times 0.97 rounds back to 1/255 forever and leaves a faint ghost image. Mirror wrap is the default because it lets zooming presets pull in reflected edges instead of a hard border.

**Frame-rate independence.** The preset’s per-frame numbers assume 60 fps. The code raises zoom and decay to the power of `k = dt * 60` and multiplies rotation, warp and hue by `k`, so a slow frame moves as far as it should.

```js
const k = clamp(dt * 60, 0.25, 4);
gl.uniform1f(U(prog,'uZoom'),  Math.pow(f.zoom ?? 1, k));
gl.uniform1f(U(prog,'uRot'),   (f.rot || 0) * k);
gl.uniform1f(U(prog,'uDecay'), Math.pow(decay, k));
```

## Presets

A preset is a plain JavaScript object with four parts: a name, a wrap mode, a GLSL `motion()` body, and a `frame(a, t)` function. `frame` runs every frame with the audio state `a` and the time `t` in seconds, and returns that frame’s parameters. Anything it leaves out falls back to a default.

```js
{ name: 'Kaleido Pulse', wrap: 'mirror',
  motion: `float seg = 6.2831853 / uQ.x;
           float a = atan(p.y, p.x); float rr = length(p);
           a = mod(a, seg); a = abs(a - seg*0.5) + uQ.y;
           return rr * vec2(cos(a), sin(a));`,
  frame: (a, t) => {
    const n = [5, 6, 8][Math.floor(a.onsets / 24) % 3];   // segment count changes every 24 onsets
    return {
      zoom: 1.018 + 0.03*a.bassAtt + 0.03*a.beat, decay: 0.958, hue: 0.006, blur: 0.15,
      q: [n, t*0.04, 0, 0],                                  // passed to the shader as uQ
      waves:  [{ mode: 'circle', rgb: hsv(t*0.06, 0.8, 1), amp: 0.18, size: 0.2, rot: -t*0.4 }],
      shapes: [{ sides: 6, rad: 0.12 + 0.12*a.bass, ang: t*0.7,
                 border: [...hsv(t*0.06 + 0.33, 0.7, 1), 0.9] }]
    };
  } }
```

The `motion` string is pasted into the middle of the warp shader and compiled as that preset’s own program. This one folds every angle into one slice and mirrors it, so the feedback image becomes a kaleidoscope with 5, 6 or 8 segments. The first preset is compiled at startup and the rest in the background, 30 ms apart, so switching never stalls. A preset whose shader fails to compile is skipped.

**Parameters `frame` can return:**

| Field | Meaning | Default |
| --- | --- | --- |
| `zoom` | Above 1 grows outward, below 1 pulls inward | 1 |
| `rot` | Rotation per frame, in radians | 0 |
| `warp` | Strength of the sine wobble | 0 |
| `decay` | How much of the old frame survives each frame | 0.98 |
| `hue` | Hue rotation per frame, in radians | 0 |
| `blur` | 0 to 1 blend with a 4-tap blur | 0 |
| `cx`, `cy` | Moves the center of zoom and rotation | 0 |
| `q` | Four free values for the preset’s `motion()` | 0 |
| `echo`, `echoZoom`, `flip` | Mirror overlay in the composite pass | off |
| `flash` | How strongly onsets flash the screen | 0.4 |
| `waves`, `shapes` | What to draw this frame | none |

**The eight presets.** Tunnel Bloom zooms outward around a circular waveform. Spiral Drift swirls inward with a mirrored line wave. Starburst draws the spectrum as radial bars with a ripple. Liquid Scope warps an X-Y oscilloscope trace. Kaleido Pulse is the example above. Vortex Rain pulls dots into a wandering center while the image falls. Fire Cascade pushes the bottom spectrum upward in warm colors. Plasma Bloom spins three filled triangles through a plasma warp with a mirror echo.

The Trail length setting rescales every preset’s decay with `decay = 1 - (1 - decay) / trail`, so longer trails work the same way for all presets.

## Waves and shapes

WebGL draws lines only 1 pixel wide on most systems, so every line is built by hand from triangles. For each segment between two points, the code takes the direction, turns it 90 degrees to get a normal, and builds a rectangle of two triangles that is `w` wide. The ends are stretched a little so neighboring segments overlap and corners don’t show gaps.

```js
for(let i = 0; i < segs; i++){
  const j = (i + 1) % n, x0 = pts[2*i], y0 = pts[2*i+1], x1 = pts[2*j], y1 = pts[2*j+1];
  const dx = x1 - x0, dy = y1 - y0, l = Math.hypot(dx, dy) || 1e-6;
  const nx = -dy/l * hw, ny = dx/l * hw;           // normal, half the width long
  // two triangles: (p0+n, p0-n, p1+n) and (p0-n, p1-n, p1+n)
}
```

All vertices go into one growing `Float32Array` (position x and y, then red, green, blue and alpha per vertex) and are drawn in a single call with additive blending, `blendFunc(SRC_ALPHA, ONE)`. Additive blending means overlapping light adds up and glows, as it did in MilkDrop. Points are built in an aspect-corrected space where y runs from -1 to 1, and x is divided by the aspect ratio only at the end, so circles stay round on any screen.

**Glow.** Each wave is drawn twice: a pass 3.5 times wider at 16% opacity, then the thin line at full opacity.

**Wave modes:**

| Mode | Data | Drawing |
| --- | --- | --- |
| `circle` | Waveform | Closed ring; radius pushed in and out by each sample; the last 24 points blend into the first so the ring closes |
| `line` | Waveform | Horizontal trace across the screen, optionally rotated |
| `scope` | Waveform | X-Y plot of each sample against one 20 samples later, which gives Lissajous loops |
| `spectrum` | Spectrum | 64 bars as a line mirrored out from the center |
| `bars` | Spectrum | 64 radial bars on each side of a circle |
| `dots` | Waveform | Every second ring point as a small glowing square |

**Shapes** are regular polygons with a number of sides, a radius, a position and an angle. A filled shape is a triangle fan from the center color to the edge color, which usually fades to transparent so the shape looks soft. A bordered shape gets the same glowing thick outline as a wave.

## Composite, tone mapping and palettes

The last pass copies the feedback buffer to the screen. It’s the only pass that touches the visible canvas, and nothing it does feeds back into the next frame, so its effects never pile up.

```glsl
vec3 c = texture(uTex, vUv).rgb;
if(uEchoA > 0.001){                          // mirror echo
  vec2 q = (vUv - 0.5) * uFlip / uEchoZ + 0.5;
  c = mix(c, texture(uTex, clamp(q, 0.0, 1.0)).rgb, uEchoA);
}
c = 1.0 - exp(-c * 1.35 * uBright);          // tone map
if(uPalA > 0.001){                           // palette remap
  float l  = clamp(max(c.r, max(c.g, c.b))*0.55 + dot(c, vec3(0.2126, 0.7152, 0.0722))*0.45, 0.0, 1.0);
  float tt = uPalShift > 0.0 ? abs(mod(l + uPalShift, 2.0) - 1.0) : l;
  vec3 pc  = texture(uPal, vec2(tt*0.996 + 0.002, 0.5)).rgb * smoothstep(0.0, 0.06, l);
  c = mix(c, pc, uPalA);
}
c += uFlash * vec3(0.07, 0.05, 0.09);        // onset flash
vec2 d = vUv - 0.5; c *= 1.0 - 0.55*dot(d, d);   // soft vignette
```

**Echo.** A second, flipped and optionally zoomed copy of the frame is blended in. With a horizontal flip at 50% this makes a perfectly symmetric picture, which Spiral Drift uses.

**Tone mapping.** Additive drawing into a half-float buffer can go well past 1.0. Instead of clipping, `1 - exp(-c)` rolls bright areas smoothly toward white and keeps their color. The Brightness setting scales the input to that curve.

**Palettes.** Each palette is a list of color stops, from dark to light, baked into a 256 by 1 pixel texture when first used. The composite pass works out how bright each pixel is, mixing its brightest channel with standard luminance so saturated colors still count as bright. It then looks that brightness up in the palette texture. Dark pixels stay dark through the `smoothstep`, so the background stays black.

```js
const PALETTES = [
  { name: 'Original', stops: null },           // keep the preset's own colors
  { name: 'Inferno',  stops: ['#000004','#3b0f70','#8c2981','#de4968','#fe9f6d','#fcfdbf'] },
  { name: 'Ice',      stops: ['#000000','#06173a','#1857a8','#3fc3e8','#c8f6ff','#ffffff'] },
  // ... 11 in total
];
function palIndexFor(pi){ const v = S.palettes[PRESETS[pi].name]; return typeof v === 'number' ? v : 0; }
```

The choice is saved per preset, keyed by the preset’s name. Palette strength is `uPalA`, the blend between the original colors and the palette. Palette cycling adds a slowly growing offset, `uPalShift`, before the lookup, and folds it back and forth so colors flow through the gradient without a hard jump. Hovering over a palette in the dropdown sets a temporary preview index that the composite pass uses instead of the saved one.

The remap happens after the feedback loop, so changing a palette recolors the existing trails at once instead of waiting for new ones to replace them.

## Controls, settings and preset rotation

**Settings binding.** Every control in the settings panel carries a `data-k` attribute naming its key in one settings object, `S`. One loop wires them all: it sets the control from `S`, updates `S` when the control changes, saves `S` to `localStorage`, and calls `onSetting(k)` for keys that need extra work, such as rebuilding the analyser buffers after an FFT size change or resizing the render targets after a scale change.

```js
document.querySelectorAll('[data-k]').forEach(el => {
  const k = el.dataset.k;
  if(el.type === 'checkbox') el.checked = !!S[k]; else el.value = String(S[k]);
  el.addEventListener(el.type === 'range' ? 'input' : 'change', () => {
    S[k] = el.type === 'checkbox' ? el.checked : el.type === 'range' ? +el.value : el.value;
    save(); onSetting(k);
  });
});
```

Adding a new setting takes one HTML control with a `data-k`, a default in `DEFAULTS`, and an optional label format in `FMT`.

**Preset rotation.** When rotation is on and the dwell time has passed, the loop switches to the next preset (or a random different one when shuffling). With Wait for an onset to switch turned on, it holds the change until the next onset so the cut lands on a beat, but never more than 4 seconds past the dwell time. The feedback buffer is not cleared on a switch, so the old picture morphs into the new preset instead of cutting to black.

**Controls.**

| Input | Action |
| --- | --- |
| Left and Right arrows, Space, swipe | Previous or next preset |
| 1 to 8 | Jump to a preset |
| C, palette button | Next palette, or open the palette dropdown |
| R | Rotation on or off |
| S | Settings panel |
| F, double-click | Full screen |
| H | Hide the controls |
| Esc | Close the panel and dropdowns |

The control bar and cursor hide after 2.6 seconds without mouse movement, unless the pointer is over the bar or the palette dropdown is open. Full screen uses `requestFullscreen` on the whole page, with the WebKit prefix as a fallback. Inside an embedded frame the browser may refuse it, and the page then suggests opening it in its own tab.

## Limits and ideas for extending it

**Known limits:**

- Tab audio capture works in Chrome and Edge on a computer. Firefox and Safari don’t share tab audio, and phones don’t offer it.
- If Spotify’s protected playback ever blocks tab capture, the shared tab will be silent and the visuals stay flat. The microphone is the fallback.
- When the page is embedded in another site, the browser may block the microphone, tab sharing or full screen. Opening the page in its own tab avoids that.
- The Spotify tab gives sound only. Song titles and playback controls would need the Spotify Web API with a sign-in and a registered app.
- The page hasn’t been run in a live browser yet. Its code was checked for syntax and reviewed by reading.

**Ideas for extending it:**

- **Preset blending.** MilkDrop crossfaded between presets. One way: render the old and new warp passes into separate buffers for a second or two and mix them in the composite pass.
- **Custom presets in the browser.** The preset format is already data plus a GLSL string. A small editor panel could compile a new `motion()` body live and save it to `localStorage`.
- **Per-pixel color effects.** A second preset-defined GLSL function in the composite pass would allow effects like MilkDrop’s composite shaders without touching the feedback loop.
- **Tempo tracking.** Feeding the onset times into an autocorrelation would give a BPM estimate, so presets could move in time with the beat between onsets.
