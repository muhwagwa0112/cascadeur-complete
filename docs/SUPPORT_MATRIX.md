# Support matrix policy

The package targets only Cascadeur `2026.1.3.0.15619` (catalog baseline) and
`2026.2.3.0.16863` on Windows. Evidence never carries over between builds. It is a verified
subset until every official user-facing feature has a dedicated adapter, exact
postcondition, and live evidence on the applicable license/dependency matrix.

Statuses have strict meanings:

- `supported`: adapter and current version-matched live evidence exist.
- `not_implemented`: product feature is inventoried but has no executable adapter.
- `ui_only`: known UI route without a verified automation/postcondition contract.
- `license_gated`: requires a Cascadeur license not present in the test environment.
- `dependency_gated`: requires an external application/plugin not present in the test environment.
- `unhealthy`: adapter is declared but current live evidence is absent or stale.
- `unsupported`: the exact target version does not expose the feature.

Tool availability, Python symbol discovery, a queued request, export-file creation,
or manual instructions do not qualify as support. External DCC routes require
target-side import/connection and animation validation.

The release pipeline may publish gated rows, but it must not label them supported
or claim complete product coverage. Detailed product-feature generation is owned
by the versioned feature manifest in the runtime implementation.

## How evidence is produced

- Every bridge handler declares the postconditions it asserts
  (`@handler(..., postconditions=...)`); the host adds the ones it verifies
  itself (stable output files, scene tabs that stay active after Cascadeur's UI
  settles, owned file dialogs, rendered-window changes for view toggles, playhead
  motion). `tests/test_postcondition_contract.py` fails if any catalog
  postcondition is asserted by neither side.
- Adapter-bound features are declared once in
  `src/cascadeur_complete/adapter_bindings.py`;
  `scripts/sync_adapter_catalog.py` writes them into the product catalog and
  `scripts/render_feature_reference.py` renders the skill reference.
- Live scenarios (`src/cascadeur_complete/live_scenarios*.py`) open pinned
  fixtures from the Cascadeur installation, drive each feature through the
  public prepare/commit contract and record evidence only when every catalog
  postcondition is observed. `scripts/sync_live_catalog.py` binds each
  catalog row to its scenario and fixture; changing either invalidates earlier
  evidence.

## Running live validation

```powershell
uv run python scripts/fetch_live_fixtures.py        # builds fixtures with the local Blender
uv run python scripts/live_validate.py --all --skip-verified
uv run python scripts/support_report.py             # writes docs/SUPPORT_STATUS.md
```

The run drives Cascadeur's UI (foreground window, tab switching, file dialogs),
so do not use the machine while it runs. Fixtures are opened read-only; the first
protected change branches the scene into a snapshot working copy.

## Settings, render switches and scene environment

`csc` writes no settings, so the host drives two parts of the UI
(`src/cascadeur_complete/settings_ui.py`). Clicks are posted to Cascadeur's
window; they neither move the mouse nor need the foreground.

- **Settings window** (`settings_get`, `settings_set`, and the per-viewport-mode
  switches `filament_shadows`, `filament_ambient_occlusion`, `filament_bloom`,
  `filament_dynamic_lights`). Its export lists every setting with type, range and
  choices. A change edits that export, imports it and exports again: the requested
  settings must hold and no other setting may differ, otherwise the first export
  is imported back. Importing a file with only the changed keys is not safe:
  Cascadeur then clears the autosave folder.
- **Scene settings panel** (`filament_environment_*`, `composition` layout). The
  map, light intensity, direction and color are compared with
  `scene_settings.json` of the saved scene. Cascadeur does not store the map
  rotation, so that one is verified in the panel field only.

Scene Linking and video mocap remain `ui_only`.

Video export is not UI-only: File > Export > Video opens Cascadeur's own
"Export video" form, which the host fills after verifying its layout, then waits
for the rendered file (`export_video`, `render_video`). The `RenderToFile`
Python route stays unused because it crashes 2026.1.

Blend Shape sliders have a data route: an FBX imported with blend shapes stores
each channel as an animated `<channel>_Weight` datum on a `Blendshape <name>`
Dynamic behaviour (`common/mesh.py`), so `blend_shape` writes those weights on a
frame and reads them back. It is verified on 2026.2.3 only (see the 2026.1.3 findings).

## Findings on 2026.1.3.0.15619

- **License gate.** Cascadeur itself shows "Feature not available" (Upgrade /
  Sync / Close) for USD and glTF/GLB export under this machine's license, although
  `is_pro_features_available()` reports Pro and the same exports worked under
  Basic on 2026.1.2. The host closes the gate (Close only; Upgrade and Sync are
  account actions left to the user), cancels the unclaimed request and returns
  `LICENSE_GATED`. Imports are validated from Blender-built fixtures instead.
- **Timeline cycles.** The broken layer invariants after `Timeline.Create cycle`
  ("checkCycles: no keys", "checkAnimatedSettings") came from this bridge, not from
  Cascadeur; see the 2026.2.3 findings. Every timeline edit (cycle, bake, stretch, interval edit/copy) now
  proves that Cascadeur still saves the scene, and rolls back otherwise, so
  a failed edit is reported instead of breaking the scene.
- **Blend shapes.** Importing a blend-shape FBX through the Python FBX loader
  crashed 2026.1.3; `blend_shape` is excluded from `--all` runs
  (`crash_risk`) and stays unverified.
- **Playback.** The playhead is part of the scene revision, so playback toggles
  are bound to the scene identity only (host and bridge both restrict this to
  `timeline.playback`). Opening a scene while playback runs crashed Cascadeur.
- **Crash resilience.** `scripts/live_validate.py` relaunches Cascadeur after a
  crash and marks the scenario that crashed.
- **API document gaps.** `csc.layers.Editor.normalize_sections` takes the domain
  scene and `csc.model.DataViewer.get_all_data_id` takes an object id, although
  `api_document.py` shows neither argument; the shipped scripts are authoritative.
- **Not observed on this build.** `layer_activate`, `control_picker`,
  `collision_clean` and `prototype_com_remove` had adapters but no live evidence;
  the 2026.2.3 findings explain why.

## Findings on 2026.2.3.0.16863

- **Moved commands.** Center-of-mass, collision, IK and animation helper commands
  live in the `scripts` package, are dispatched as `Scripts.<name>` instead of
  `Commands.<name>`, and declare `name()`/`description()` instead of
  `command_name()`/`command_description()`. Discovery and the bridge accept both.
- **IK chains.** The engine no longer has `ChainIK`. Its replacement,
  `ClassicChain`, links `TriangleRelaxationFrame` owners, which exist only on rigs
  made by Cascadeur's new rig generator (`use_new_generator`, off by default). `ik`
  is verified on such a rig and refuses every other rig before touching the scene:
  Cascadeur's own `IK.Add Relaxation To Selected` crashed the application on the
  default Cascy sample, and adding the parts in one edit exhausted memory.
- **Point constraints.** Rigs with `major_version` 2 use a separate constraint
  implementation; both paths are verified. Cascadeur refuses points that are linked
  rigidly to their parent box.
- **AutoPhysics snap.** A new `Apply AutoPhysics` window asks which frames receive
  the result. The host answers it from the `frames` argument: `keys` (default)
  presses `Only keys`, `all` presses `All Frames`.
- **Moved API.** `calc_skinned_mesh` (used by `mesh_sample`) is in `csc.domain`; it is
  the only `csc` symbol the bridge uses that 2026.2 removed from its 2026.1 place.
- **Renamed UI.** The glTF windows are `Export Glb/Gltf` and
  `Import Glb/Gltf/Vrm(a)`; Root Motion is the `Motion Generation` action.
- **Reading cycles corrupted the layer.** `CyclesViewer.get_cycles_in_frames`
  returns cycles the layer still owns. When Python collected them, the scene could
  no longer be saved and Cascadeur crashed soon after, so both `cycle` and the
  read-only `cycle_query` damaged scenes that contain cycles. `find_cycle` returns
  copies; the bridge now walks the frames with it.
- **Track selection.** Timeline folders select as a group, so choosing one track of
  a character selected all of them and a menu action edited every track. The bridge
  unlinks the folders (`set_uncheckable_folder_id`) for the action and links them
  again; `layer_activate` and `timeline_range` leave them unlinked and report which.
- **Tool windows.** `csc.tools.ControlPicker.activate` is a Rig Mode hook and
  `Window.Node editor turn on` opens nothing; neither shows a window.
  `Window.Control picker` and `Window.Node editor` toggle them, and the host verifies
  the window itself.
- **AutoPosing state.** `AutoPosingTool.deactivate` removes the AutoPosing setup of
  the whole character, whichever controllers it is given, and `activate` restores it
  only within the session and only when it gets every scene object.
  `auto_posing_state` now says so and is verified from the saved scene; before, its
  `active` direction failed and its `inactive` direction could not be undone.
- **Collision cleaning and foot fixing** edit frames other than the current one,
  which the scene revision does not cover. Both compare every frame of the interval.
- **Composition guides** are independent toggles in the Scene settings panel and
  draw only through a scene camera.
- **View toggles** were compared on a copy of the screen, so another application in
  front of Cascadeur or its own notification popup could pass for a change. The
  window now draws itself into the comparison, without taking the foreground, and a
  small change has to last longer than the popup.
- **Blend shapes** import and edit without the 2026.1.3 crash.
