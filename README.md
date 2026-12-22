# The Cat Clearly Did Not Knock Over That Mug

A single-file, pure-standard-library Python illustration for the
"The Cat Clearly Did Not Knock Over That Mug" bounty.

![entry](out/entry.png)

*A prim orange tabby sits with its paws neatly together, staring straight up at
you with enormous, glossy, completely innocent eyes — while right beside it a
favourite heart mug lies on its side, coffee pooling, dripping and splashing
across the table. One tiny coffee drop sits on the cat's paw. A pair of
coffee paw-prints leads quietly away. Look at that face. Obviously it was the
mug's own fault.*

## Running

```bash
# grader invocation (writes /output/entry.png)
python3 -P -s main.py

# local run (output directory override)
MAKEFUN_OUTPUT_DIR=out python3 -P -s main.py
```

* Output: `<out_dir>/entry.png` — 1024x1024, 8-bit RGB PNG, ~230 KiB (limit 1 MiB).
* Default output directory: `/output` (created if missing). Set
  `MAKEFUN_OUTPUT_DIR` to override it. On this machine:

  ```cmd
  set MAKEFUN_OUTPUT_DIR=out && python main.py
  ```

* No third-party packages, no network, no files read at runtime. Only
  `math`, `os`, `struct`, `time`, `zlib`.
* Runtime: ~2.3–2.8 s total on a laptop CPU (2048x2048 render ~0.8 s,
  downsample + colour grade ~1.6 s, PNG encode ~0.05 s).

## Files

| Path | Purpose |
| --- | --- |
| `main.py` | The whole entry: rasterizer, scene, PNG encoder. |
| `out/entry.png` | Local reference render (produced by `main.py`). |
| `README.md` | This file. |
| `LICENSE` | MIT licence. |
| `.makefun/owner.json` | Bounty owner wallet record. |

## How it works

Everything is drawn procedurally — there are no bitmaps anywhere.

1. **Rasterizer (`Canvas`)** — three byte planes (R, G, B) at **2048x2048**
   (2x supersampling). Flat spans are written with bytearray slice
   assignment, so the inner loops run at C speed; alpha blending uses
   `bytes.translate()` with cached 256-entry lookup tables. Primitives are
   given in 1024-space design units and scaled internally:
   * `poly` – even-odd scanline polygon fill (used for blobs, rotated mug parts,
     hearts, leaves, clipped ear interiors, crescent stripes, …)
   * `ellipse` – analytic per-scanline ellipse (bodies, eyes, droplets, pads)
   * `rrect` – rounded rectangles (picture frame, mat, pot, handle)
   * `stroke` – thick polyline as a chain of round dabs (tail, legs, handle)
   * `taper` – round-dab stroke whose width tapers along the path (coffee
     rivulets)
   * `thinline` – thin polyline that walks the long axis of every segment
     (whiskers, mouth, toe lines, steam wisps, specular streaks)
   * `glow` – soft radial blob made of 12–44 nested ellipses with staggered
     alpha, giving ring-free soft shadows and shading
   * `vgrad` – vertical gradient (wall, table top to bottom)
2. **Vector helpers** — Catmull-Rom → cubic Bezier flattening for organic
   curves, ellipse/rounded-rect/heart polygon builders, arc-band crescents
   (flank stripes), rotated-quad builder (tail rings), palette mixing,
   lighten/darken.
3. **Scene** — painted in painter's order:
   wall gradient + window-light glows + faint diagonal light shafts →
   framed fish portrait → wooden table (plank gradient, alternating plank
   tones, seams, per-plank wood grain and knots, soft cast shadows) →
   cat's ground shadow → potted succulent → coffee evidence (irregular blob
   puddle with outline, inner depth glows, meniscus, glossy highlights,
   tapered rivulet sneaking toward the cat, rivulet running off the bottom
   edge with a pool, splash droplets on the table, airborne droplets, two
   coffee paw-prints leading away) → tipped mug (rotated rounded-rect body,
   terracotta band + pinstripes, heart motif, handle loop, rim + dark coffee
   at the open mouth, specular streaks, contact shadows) → the cat → steam →
   sun wash.
4. **The cat** — orange tabby built from overlapping shapes: tail with ring
   markings curled behind the haunch, body + haunch, clean crescent flank
   stripes kept inside the fur, pale bib, two front legs with a soft crease,
   round paws with toe lines and a single coffee droplet on the right paw;
   slightly drooped-back ears with pink interiors and fur tufts; wide-cheeked
   head with an "M" forehead pattern and cheek stripes; cream muzzle; huge
   eyes (cream sclera, amber iris ring, big dark pupil shifted up so a white
   crescent shows below = looking up at the viewer, deep pupil core, three
   glossy highlights, dark upper lid); small raised brows; pink triangle nose
   with highlight; philtrum and tiny "w" mouth; three whiskers per side;
   soft cheek blush.
5. **Composite + PNG** — the 2048x2048 planes are box-downsampled 2x2 to
   1024x1024 while a smooth radial window-light grade (warm, upper-left),
   a gentle vignette and a final contrast curve are applied. The PNG is then
   encoded by hand: `struct`-packed `IHDR`/`IDAT`/`IEND` chunks with CRC32,
   `zlib.compress(level=9)`, scanline filter type 0.

## Design notes

* **Palette**: warm cream wall, terracotta pot/band, honey-to-walnut wood,
  deep coffee browns with pale caramel gloss, and an orange tabby as the
  single saturated focal point. Outlines are darker shades of their own fill
  (brown-orange on fur, umber on coffee, taupe on the mug) — never pure black.
* **Lighting**: one soft window light from the upper-left; everything is
  lit from that side (glows on the left of the cat, shade on the right,
  cast shadows fall down-right). The vignette/grade is applied in the
  post pass so flat areas stay band-free.
* **Storytelling**: the meme is carried by contrast — the crime scene
  (tipped mug, pooling coffee, airborne drops, the rivulet creeping toward
  the cat, the paw-prints walking away) versus the cat's wide, glossy,
  upward gaze and tucked, neat paws. The only evidence against the cat is a
  single tiny droplet on its paw and one paw-print in the spill.
* **Iteration**: after the first render the face was enlarged and re-lit,
  the eye look-up (pupil offset), the mug's rim/coffee mouth, the puddle and
  the rivulets were reworked. A second pass replaced lumpy dab-stroke
  stripes/rings with clean polygons, moved the cat's contact shadow beneath
  the spill, smoothed the steam, split the shadow pass from the cat pass and
  added the wall light shafts.


[![make.fun](https://make.fun/badge/u-bryanphan-the-cat-clearly-did-not-knock-over-that-f5637f22.svg)](https://make.fun/bounty/u-bryanphan-the-cat-clearly-did-not-knock-over-that-f5637f22?utm_source=github&utm_medium=readme&utm_campaign=u-bryanphan-the-cat-clearly-did-not-knock-over-that-f5637f22)
[![rank](https://make.fun/badge/u-bryanphan-the-cat-clearly-did-not-knock-over-that-f5637f22/Colckheng/cat-mug-entry/rank.svg)](https://make.fun/bounty/u-bryanphan-the-cat-clearly-did-not-knock-over-that-f5637f22/leaderboard?utm_source=github&utm_medium=readme&utm_campaign=u-bryanphan-the-cat-clearly-did-not-knock-over-that-f5637f22)
[![reward](https://make.fun/badge/u-bryanphan-the-cat-clearly-did-not-knock-over-that-f5637f22/Colckheng/cat-mug-entry/reward.svg)](https://make.fun/bounty/u-bryanphan-the-cat-clearly-did-not-knock-over-that-f5637f22?utm_source=github&utm_medium=readme&utm_campaign=u-bryanphan-the-cat-clearly-did-not-knock-over-that-f5637f22)
