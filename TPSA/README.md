# Third Person Sight Alignment (TPSA)

A native F4SE plugin project for Fallout 4 runtime **1.10.163** (F4SE **0.6.23**).

## Intended behavior

TPSA provides one global, real-time vertical adjustment for the player's third-person aiming pose. The arms and weapon must move together, and the adjustment applies to every weapon.

## Planned controls

- Increase vertical offset
- Decrease vertical offset
- Reset offset to zero
- Toggle adjustment on/off

The default key bindings and step size will be configurable. The chosen offset will persist between sessions.

## Runtime dependencies

- Fallout 4 1.10.163
- F4SE 0.6.23
- Address Library for F4SE Plugins (matching the 1.10.163 runtime)

No Papyrus extender is planned for the initial implementation. Garden of Eden Papyrus Extender or Lighthouse Papyrus Extender will only be considered if a concrete Papyrus-side requirement emerges.

## Development status

**Early native prototype.** A load-validation F4SE plugin source and CMake build definition are now present. The source rejects runtimes other than 1.10.163, but it does not yet modify the player's skeleton. No compiled DLL or ESP is provided at this stage.

The critical engineering task is identifying and validating the correct third-person animation/skeleton transform to offset. TPSA must not guess a node name or apply a cumulative per-frame translation. The eventual implementation must preserve the animated base transform, apply the configured offset exactly once per update, and restore cleanly when disabled or when the relevant actor/3D is unavailable.

## Planned layout

- `src/` — native F4SE plugin
- `config/` — default INI and key bindings
- `docs/` — reverse-engineering notes and in-game test protocol
- `docs/BUILDING.md` — dependency setup and build instructions

## Compatibility policy

The first supported runtime is strictly Fallout 4 1.10.163. The plugin should reject unsupported runtimes rather than risk writing to incorrect engine structures.
