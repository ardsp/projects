# TPSA implementation plan

## User-approved behavior

- Move the third-person arms and weapon together.
- Use one global vertical offset for all weapons.
- Adjust in real time.
- Persist the selected offset.
- Provide fine adjustment and reset controls.
- Initial target: Fallout 4 1.10.163 / F4SE 0.6.23.

## Technical approach

Use a native C++ F4SE plugin. Do not add a Papyrus extender unless a later feature actually needs one.

### Required investigation before writing to game transforms

1. Inspect the player third-person scene graph while idle, aiming, firing, reloading, and changing weapons.
2. Identify the common animated parent whose translation moves both arms/hands and the held weapon without moving the torso/head or breaking hand placement.
3. Determine whether the game rebuilds that node's local transform each animation update and identify a safe post-animation update point.
4. Verify the node and update timing across multiple weapon classes.
5. Confirm coordinate axes and units in-game; do not assume that the local Y axis is vertical.
6. Confirm that offsets are reapplied from the animated base pose, not accumulated onto the previous frame.
7. Restore the unmodified transform on disable, actor 3D teardown, and plugin shutdown where applicable.

### Safety requirements

- Never dereference a stale scene-graph pointer.
- Re-resolve the player's 3D after load/3D rebuild.
- Do nothing when the player, third-person root, or target node is unavailable.
- Clamp the configured offset to a conservative range.
- Do not modify first-person arms or camera transforms.
- Log diagnostics behind an INI debug option.

## Milestones

1. **Research scaffold:** repository structure, compatibility contract, and test plan.
2. **Scene-graph probe:** diagnostic-only build that reports candidate nodes and transforms; no movement.
3. **Transform prototype:** apply a temporary offset to a validated node.
4. **Controls and persistence:** hotkeys, configurable step size/range, INI persistence.
5. **Regression testing:** weapon swaps, aiming transitions, reloads, saves/loads, and 3D rebuilds.
6. **Release packaging:** MO2-ready archive and installation instructions.

## Test matrix

- Pistol, rifle, shotgun, heavy weapon, melee weapon.
- Hip fire and aimed fire.
- Standing, crouching, moving, sprinting.
- Reload, equip/unequip, weapon swap.
- Interior/exterior transition.
- Save/load and game restart.
- Toggle off/on and reset.
- Verify no first-person pose or camera change.
