# Physically Based for RenderMan

**Real-world material values for PxrSurface in Maya.**

Browse the [Physically Based](https://physicallybased.info) material database from inside Maya and set up a `PxrSurface` from measured values in one click: metals with real complex IOR, glass and liquids with Beer–Lambert interior absorption, scattering media, skin subsurface and thin-film iridescence. Everything is converted to your scene's rendering space (ACEScg or linear sRGB).

Two more tabs light the scene: **Sun & Sky**, a sun with the real circumsolar aureole (soft shadow tails) that can also be extracted from an HDRI, and **Atmosphere**, a haze or fog volume set by the visibility distance, from a smoky room to a clear sky.

Author: **Julien Duval** · Version **1.3.0** · License **MIT** · [Download](https://github.com/lekastor/pb_renderman/releases/latest) · [Changelog](CHANGELOG.md)

![Stanford dragons shaded with Physically Based for RenderMan: skin, honey, blue plastic, glass, gold, soap bubbles and reference balls](docs/images/render_sample.jpg)

*Dragons shaded with the tool, mixing materials straight from the Physically Based database (gold) and the shared MyLibrary presets (blue plastic…). Rendered in RenderMan by Julien Duval.*

![The Physically Based for RenderMan window in Maya](docs/images/ui.png)

---

## Requirements

- Maya 2022 or later (Python 3, PySide2 or PySide6)
- RenderMan for Maya 24 or later (developed and tested with 27.2, 27.3 and 28.0). *Render Thumbnail* uses the Preset Browser's internals, which RenderMan may change between versions: if a version breaks it, the error says so and the rest of the tool keeps working.
- Internet access on first launch (the database is then cached for a week)

## Installation

1. Copy the `pb_renderman` folder into your Maya scripts folder:
   - Windows: `Documents\maya\scripts\` (all versions) or `Documents\maya\<version>\scripts\`
   - macOS: `~/Library/Preferences/Autodesk/maya/scripts/`
   - Linux: `~/maya/scripts/`

   ```
   scripts/
     pb_renderman/
       __init__.py
       pb_renderman.py
       pb_sun.py      (Sun & Sky tab: Physically Based Sun)
       pb_hdri.py     (Sun & Sky tab: sun from HDRI)
       pb_atmo.py     (Atmosphere tab: fog volume)
       README.txt
       pb_renderman.png, pb_renderman_150.png, pb_renderman_200.png, pb_renderman.svg   (icon)
       presets/   (shared presets, copied into MyLibrary at launch)
   ```
2. Create the shelf button (once), in the Script Editor (Python tab):
   ```python
   import pb_renderman
   pb_renderman.install_shelf_button()
   ```
   A button with the tool's icon is added to the current shelf; Maya saves it when it quits.
3. Click the button to open the tool.

The button runs `import pb_renderman; pb_renderman.show()`, which you can also run from the Script Editor. It reloads the tool each time, so an updated `pb_renderman.py` is picked up without restarting Maya.

If an older single-file version (`scripts\pb_renderman.py`) was used in the current Maya session, delete that file and restart Maya once.

## Usage

1. Pick a material in the list (search by name or tag). Two menus filter the list: **Physically Based** (the database categories) and **MyLibrary** (your categories); the **Hide** checkbox next to each one hides its materials. The panel shows the database render, the values and exactly what will be set.
2. Choose an action:
   - **Apply to Selected Materials**: updates the `PxrSurface` nodes that are selected, or assigned to the selected objects. Creates nothing.
   - **Create & Assign Material**: creates a new `PxrSurface` + shading group and assigns it to the selected objects or faces (or creates it unassigned).

Every action is a single undo step. Attributes connected to a texture or pattern are never overwritten.

### MyLibrary: your own presets

The **MyLibrary** category lists your own PxrSurface presets, stored in their own folder, shared by all Maya versions and kept apart from Maya's preset folders:
`Documents\maya\physicallybased_MyLibrary\` (Maya's user folder)

- They are applied exactly as saved, with the same two buttons. Only *Non-directional (faster SSS / Glass Single Scatter)* applies to them; the other options do not.
- **Save Selected to MyLibrary…** saves the selected PxrSurface (or the one assigned to the selected object) as a new preset. The files use Maya's attribute-preset format (`.mel`), so you can also copy one into Maya's own preset folder if you want it in the Attribute Editor's *Presets* menu.
- **Update Selected to MyLibrary…** overwrites the preset picked in the list with the selected PxrSurface, keeping its name, category and thumbnail file (render the thumbnail again to refresh it).
- **Categories**: the *New Category*, *Rename Category* and *Delete Category* buttons under the list manage them (Rename and Delete act on the category picked in the MyLibrary menu). A category is a subfolder of the library; deleting one moves it, with its presets, to `_trash`. New presets are saved in the category picked in the menu.
- **Right-click a MyLibrary preset** in the list: Rename…, Render Thumbnail, Move to category or Delete…. Render Thumbnail and Move to category act on all the selected presets (Ctrl / Shift-click), and Move to category can create a new category on the way. Renaming and moving also take the preview images.
- **Delete…** (right-click) moves the preset (and its preview image) to the `_trash` subfolder of the library, so it can be restored.
- **Render Thumbnail** renders the selected preset in RenderMan's own Preset Browser preview scene (same scene and renderer, lit by RenderMan's factory Annecy HDRI, +0.5 stop), at 256 px (the browser renders 128 px) with up to 512 samples, converted to Maya's display/view transform, and saves it next to the `.mel` as a `.png`. Ctrl / Shift-click several presets to render their thumbnails one after the other (Esc cancels). Tick *Draft quality* for faster, noisier thumbnails (4–64 samples, pixel variance 0.1). You can also use your own `.png` or `.jpg` with the same name as the `.mel`.
- MyLibrary is available even when the database cannot be downloaded.

### Shared presets

The tool ships with presets by **Julien Duval** (reference balls, plastics, ceramic, skin, glass, liquids…) in its `presets` folder, laid out like MyLibrary (category subfolders, `.mel` + `.png`). At launch they are copied into your MyLibrary:
- a new shared preset is added, unless you already have a preset with the same name;
- an updated shared preset replaces your copy only if you have not modified it;
- a shared preset you deleted or modified is left alone.

What was installed is tracked in `physicallybased_MyLibrary\.pb_shared_presets.json`.

![The shared MyLibrary presets, rendered with RenderMan's Preset Browser scene](docs/images/mylibrary_presets.jpg)

### Options

| Option | Default | What it does |
|---|---|---|
| Color space | auto | Detected from Maya's rendering space (ACEScg or linear sRGB). The Maya rendering space is shown below it. |
| Specular roughness | 0.45 | Default roughness. Transmissive materials use 0.001. |
| Database value if meaningful | on | Uses the database roughness when it is not 0 or 0.5 (generic placeholders), e.g. brick 1.0, paper 0.8. |
| SSS scale (mm) | 10 | Multiplier on the database subsurface radius (mm) → `subsurfaceDmfp`. |
| Extinction scale (cm) | 1 | Multiplier on interior extinction. Coefficients are treated as per cm: 1 for a scene in cm, 100 in meters. |
| Non-directional (faster SSS / Glass Single Scatter) | off | Replaces directional scattering by isotropic scattering: reduced scattering with `g` = 0 in the glass interior, Directionality 0 for subsurface and single scatter. Similar look, much faster. Also applies to MyLibrary presets (the files are not changed). |
| Reset other attributes to defaults | on | *Apply* only: resets every unconnected attribute to its default before applying. |

Click an option's name to reset it to its default value (or right-click the name or the control).

**Help** menu: the *User Guide* (F1), links to MyLibrary, the Physically Based website and GitHub, and *About* (version, credits, license).

## How materials are mapped

**Opaque dielectrics**: `diffuseColor` from the database color, Primary Specular in GGX with physical Fresnel and the database IOR.

**Metals**: Primary Specular with physical Fresnel and per-channel complex IOR (n, k) in the scene's color space. When the database n, k do not match the material color (tinted variants such as anodized aluminum), n, k are derived from color + edge tint with Gulbrandsen's inverse mapping.

**Transmissive materials** (glass, water, liquids, plastics, gems): the Glass lobe only, for refraction *and* reflection. The Primary Specular is left untouched and the diffuse color is not changed. The tint comes from the interior:
- `extinction` from the database volume coefficients, or from color + transmission depth (Beer–Lambert, `σ = −ln(color) / depth`)
- `ssAlbedo` and `g` (the interior *g0* parameter) from the database scattering and anisotropy
- `multiScatter` enabled whenever the single-scatter albedo is above 0

**Subsurface**: `subsurfaceColor` from the color, `subsurfaceDmfp` / `subsurfaceDmfpColor` from the database radius. Skin uses a Directionality of 0.8. Whenever subsurface is on (`subsurfaceGain` > 0, database materials and MyLibrary presets alike), *Resolve Self Intersections* is enabled.

**Thin film** (soap bubble, pearl, anodized titanium): Iridescence lobe in Physical mode with the database thickness. PxrSurface has no film IOR, so its face gain is set to the film's normal-incidence reflectance `((n − 1) / (n + 1))²`.

### Color space conversion

The database provides ACEScg and linear sRGB values for most colors and metals. When only sRGB exists, colors go through the Bradford sRGB → ACEScg matrix. Volume coefficients are never put through that matrix: extinction is converted through transmittance and albedo through the multiple-scattering diffuse reflectance, which are the quantities you actually see.

### Overrides

Three settings at the top of the script hold per-material overrides:
```python
SSS_DIRECTIONALITY  = {"Skin": 0.8}                    # by name prefix
FORCE_ISOTROPIC     = ("Blood", "Coffee")              # by name prefix
THIN_FILM_OVERRIDES = {"Titanium (Anodized)": 300.0}   # nm, by exact name
```
Blood and coffee are always rendered non-directional: they are dense and strongly forward-scattering (blood: g ≈ 0.99, about 900 scattering events per cm), so directional mode needs far too many light bounces to be usable.

## Sun & Sky tab: Physically Based Sun and sun from HDRI

`PxrDistantLight`'s *angleExtent* turns the sun into a uniform disk, so every shadow gets the same even penumbra ramp. The real sun is surrounded by the **circumsolar aureole**, light scattered by aerosols within a few degrees of the disk: real shadows have a crisp core and a long, soft tail.

![Shadow of a dragon rendered in RenderMan as the circumsolar ratio increases: the contact stays crisp, the edge gets a long soft tail](docs/images/sun_aureole.gif)

The **Sun & Sky** tab is for outdoor lighting: a sky (HDRI on a dome) and a sun light. It creates a sun that follows the Buie sunshape (Buie, Monger & Dey, *Solar Energy* 74, 2003), driven by a single value, the **circumsolar ratio** (CSR, the share of the sun's energy in the aureole): 0.02–0.05 for a clear sky, 0.1–0.2 hazy, 0.3–0.4 very hazy. At 0 it is a plain `PxrDistantLight`.

![The Sun & Sky tab in Maya](docs/images/ui_sun_sky.png)

**Create a sun**
- **Create Sun** makes `PxrDistant_sun` (light group `sun`) with its aureole lights, in `sun_grp`; one sun per scene: if there is one already, it selects it. Or select a `PxrDistantLight` and **Add Aureole to Selected Light**: it is renamed `PxrDistant_sun`, keeps its own light group if it has one, and its intensity is lowered by the aureole's share so that the total light does not change. **Remove Aureole** gives a plain `PxrDistantLight` back, with the same total light.
- The sun light stays an ordinary `PxrDistantLight` that you edit as usual (rotation, intensity, color...). Its shape gets two extra attributes, also in the channel box: **Circumsolar Ratio** and **Aureole Viewport Visibility**.

**Settings** (applied at once to the sun picked in the menu)
- **Sun diameter**: the sun light's angleExtent; the aureole scales with it.
- **Circumsolar ratio**: presets from *Very clear* (0.02) to *Extreme* (0.8), or any value up to 0.8 (applied on Enter). Above 0.4 is beyond Buie's measurements, for art direction. Changed in the tab, the sun's intensity is adjusted to keep the total light; changed in the channel box, it is not.
- **Aureole lights**: 0 to 5 (2 by default); more lights follow the profile more closely. 0 leaves the sun light alone, a plain `PxrDistantLight` (for example to keep only the sun extracted from an HDRI).
- **Connect Visibility** (on by default): hiding the sun light hides its aureole lights. Off: hide them on their own, e.g. to compare with the plain sun.
- **Show aureole lights in the viewport** (off by default): drives the *LOD Visibility* of the aureole light shapes; they render either way.

**How it works**
- The aureole lights (`PxrDistant_aureole1`, `PxrDistant_aureole2`...) follow the sun light through connections only: a parent constraint (orientation), the visibility, and one expression (`PxrDistant_sun_pbSunExpression`) that sets their angleExtent and intensity from the Buie profile in closed form and copies the other settings. Nothing to run before a render, batch and farm included. Don't edit the aureole lights. **Aureole specular** (0-1, on the sun light's shape, default 1): the aureole lights' specular is the sun's times it; lower it to keep the soft shadows but a crisp highlight (not physical). The sun is **normalized** (*Normalize* on): changing its angleExtent or the diameter changes the size of the sun, not the total light (a converted light keeps its look: its intensity is converted). The sun and its aureole lights sit in `sun_grp` (a light already in a group keeps it, and the aureole lights join it).
- **RIS and XPU.** XPU loads no custom C++ lights, hence stock lights. RenderMan picks one light per light sample, so the stack costs about the same rays as one light; the softer penumbra itself needs a few more samples to clean up.
- Use a sky **without** its sun: an HDRI that contains the sun already contains its aureole.

**Sun from HDRI**: pick a `PxrDomeLight` and **Extract Sun**. The tool finds the sun in the dome's HDRI, measures its direction, color, energy and circumsolar ratio against the sky around it, writes `<hdri>_nosun.exr` next to the HDRI (the disk and the aureole replaced by the surrounding sky; the original is never changed) and points the dome to it. It then creates a `PxrDistant_sun` aimed at the sun with the same energy, the dome's intensity, exposure and color included: the total light does not change, but the sun now has a real shadow edge and can be aimed, tinted or dimmed on its own. The replaced region reaches past the lens flare (star spikes, glare), found automatically (3.5 to 12 degrees), and the sky is rebuilt from its border with the gentle brightening towards the sun that it has outside. Before anything changes, Extract Sun warns and asks when the dome already shows a `_nosun` sky (re-extract from the original), when a `_nosun` file already exists (overwrite or reuse it), when the scene already has a Physically Based Sun (update it or create another one) and when other visible PxrDistantLights would add a second sun (hide them or keep them). Needs an unclipped HDRI (a clipped sun is detected and reported). Note: RenderMan's texture conversion stores HDRIs in half float, which clamps values above 65504; a bright sun loses energy there (0.6 stop on qwantani_noon_4k). The tool measures the full sun from the EXR and says how much the original dome was missing; the `_nosun` sky has no such peak. Images go through `rmanoiiotool`, shipped with RenderMan; only the region around the sun is read at full resolution.

**Preview and graph**: the shadow of an edge rising from the ground (contact on the left, far on the right), and the light received across a shadow edge, in stops, against a plain `PxrDistantLight`.

![Shadow of an edge rising from the ground: a plain PxrDistantLight, then the sun with a growing circumsolar ratio](docs/images/sun_shadow_preview.png)

![Light received across a shadow edge, in stops: a plain PxrDistantLight drops at once, the sun keeps a long soft tail](docs/images/sun_profile.png)

From a script:
```python
from pb_renderman import pb_sun
sun = pb_sun.create_sun(csr=0.15)                # or pb_sun.make_sun("sunLight1", csr=0.15)
pb_sun.update_sun(sun, csr=0.3, aureole_lights=3)   # same total light
pb_sun.remove_sun(sun)
```

## Atmosphere tab: fog volume

The **Atmosphere** tab puts a fog volume around the scene: a RenderMan volume box (the `renderBox` that RfM's *Create Volume Box* makes) with a homogeneous `PxrVolume`, so RIS and XPU. **Create Atmosphere** fits it around the visible geometry and the renderable cameras (the camera must be inside; Maya's *persp*, *top*... count only when no other camera is renderable); **Fit to Scene** fits it again. The **scene scale** says what one Maya centimeter stands for: *Real scale* for a scene modeled at true size, presets from 1 mm (miniature) to 10 m, or *Custom*. It is lit by your lights and the dome: the sky light gives distant haze its blue.

![Haze in the dragon scene](docs/images/atmosphere.jpg)

![Fog in a kitchen: sun beams through the windows](docs/images/atmosphere_indoor.jpg)

![The Atmosphere tab in Maya](docs/images/ui_atmosphere.png)

- **Visibility**, physically based, from a smoky room to a clear sky: the distance where a black object keeps 2 % of its contrast, as a weather report gives it. Type it in meters or kilometers (`200`, `200 m`, `1.5 km`) or pick a preset, from *Very dense fog* 5 m to *Very clear* 50 km. The extinction follows Koschmieder's law, σ = 3.912 / V, written to the `PxrVolume`'s *Density Float* per scene unit.
- The tab shows the haze by distance (log scale, with the box and the visibility marked) and how much contrast the fog takes across the box: at true scale, a 50 m set in 10 km haze loses about 2 %, hard to see. To exaggerate, lower the visibility: the number tells you how much.
- **Lights inside the fog** (equiangular sampling): on when lights sit inside the fog (a lamp in a room), off when the light comes from outside (sun, dome), as Pixar advises; set at creation from the lights found in the box. Pixar lists lights inside a homogeneous single-scattering volume as not shadowed correctly in XPU: check in RIS.
- **Fog color** (albedo: Maya's own color swatch and slider, live, with presets from white fog to smoke), **anisotropy** (presets from *Isotropic* 0 to *Fog, mist* 0.85, and *Fog, two lobes*: 0.8 forward plus -0.3 backward at 20 %, so the fog stays lit with the light behind the camera; 0.7 by default) and **multiple scattering** (softer, much slower) are the `PxrVolume`'s own.

The `PxrVolume` gets plain values, no input connection: for constant fog, Pixar recommends setting only its parameters (a connected density is rendered as a heterogeneous volume). The tab stores its settings on the box's shape and writes them to the `PxrVolume` when you change them. Keep the box out of RfM's volume aggregate sets (multiple scattering only): the tab warns if it is in one, or if something is connected to the density.

From a script:
```python
from pb_renderman import pb_atmo
fog = pb_atmo.create_atmosphere(visibility_km=0.05)   # 50 m: fog in a room
pb_atmo.update_atmosphere(fog, visibility_km=5.0, lights=False)
pb_atmo.fit_to_scene(fog)
```

## Known limitations

- **Volume units are inferred.** The database does not state the unit of its volume coefficients. Per cm matches the measured absorption of water and the glass/water/ice depths, but some liquids look about ten times off. Use *Extinction scale* to adjust.
- **RenderMan's built-in metal presets are defined in linear sRGB** and are not converted for ACEScg scenes, so they will differ slightly from this tool in an ACEScg scene. This tool's values are the color-managed ones.
- Per-channel (RGB) n, k and volume coefficients are an approximation of spectral data.

## Files

The database is cached in `Documents\maya\physicallybased_cache\` (or `MAYA_APP_DIR`, or the temp folder). Delete it at any time; it is rebuilt on the next launch.

Your presets live in `Documents\maya\physicallybased_MyLibrary\`. Back this folder up: it is your own data.

## Thanks

A special thank you to **Anton Palmqvist** and all the **contributors** of [Physically Based](https://physicallybased.info). This tool exists because they measured, gathered and freely shared these values with the CG community. If you find a missing material or a wrong value, consider [contributing to the database](https://github.com/AntonPalmqvist/physically-based-api).

## Credits

- Author: Julien Duval
- Developed with the assistance of Claude (Anthropic)
- Shared MyLibrary presets and thumbnails: Julien Duval (MIT, like the tool)
- Material data: [Physically Based API](https://api.physicallybased.info), CC0, by Anton Palmqvist and contributors

Independent project, not affiliated with or endorsed by Pixar, Autodesk or physicallybased.info. RenderMan is a trademark of Pixar; Maya is a trademark of Autodesk.

## License

MIT, see [LICENSE](LICENSE).
