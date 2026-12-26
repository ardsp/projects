# Building TPSA

## Required toolchain

The current CommonLibF4 AV branch is used because it explicitly includes Fallout 4 Old-Gen 1.10.163 support. Its current upstream build requirements are stricter than older CommonLibF4 snapshots:

- CMake 4.5+
- Visual Studio 2026 MSVC toolset (MSVC 19.52+) or a sufficiently recent clang-cl
- vcpkg, configured as `VCPKG_ROOT`
- Fallout 4 1.10.163 and F4SE 0.6.23 for runtime testing

The F4SE runtime remains required even though CommonLibF4 is linked statically.

## Prepare

From the TPSA directory:

```bat
git submodule update --init --recursive
cmake -S . -B build -A x64
cmake --build build --config Release
```

If CMake cannot locate vcpkg dependencies, configure with the vcpkg toolchain file:

```bat
cmake -S . -B build -A x64 -DCMAKE_TOOLCHAIN_FILE="%VCPKG_ROOT%\scripts\buildsystems\vcpkg.cmake"
cmake --build build --config Release
```

The plugin output is staged under `package/F4SE/Plugins/TPSA.dll`.

## Current code status

The current native source is a load-validation stub only. It rejects any runtime other than 1.10.163 and does not yet modify the player's skeleton. This is intentional: a transform prototype must not be written until the correct third-person animated parent node and safe post-animation update point have been confirmed.
