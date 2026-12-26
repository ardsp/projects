# Building TPSA

## Required toolchain

TPSA currently targets Fallout 4 Old-Gen runtime 1.10.163 and F4SE 0.6.23.

The selected CommonLibF4 AV upstream currently requires:

- CMake 4.5+
- Visual Studio 2026 MSVC toolset (MSVC 19.52+) or a sufficiently recent clang-cl
- vcpkg, configured as `VCPKG_ROOT`

CommonLibF4 is linked statically, but the F4SE runtime remains required in-game.

## Prepare the dependency

From the TPSA directory, clone CommonLibF4 AV into the expected external dependency directory:

```bat
git clone --recurse-submodules https://github.com/LucaDotGit/CommonLibF4 extern/CommonLibF4
```

Do not place CommonLibF4 inside the TPSA source folder itself; the expected path is exactly `TPSA/extern/CommonLibF4`.

## Configure and build

```bat
cmake -S . -B build -A x64 -DCMAKE_TOOLCHAIN_FILE="%VCPKG_ROOT%\scripts\buildsystems\vcpkg.cmake"
cmake --build build --config Release
```

The plugin output is staged under `package/F4SE/Plugins/TPSA.dll`.

## Current code status

The current native source is a load-validation stub only. It rejects any runtime other than 1.10.163 and does not yet modify the player's skeleton. This is intentional: a transform prototype must not be written until the correct third-person animated parent node and safe post-animation update point have been confirmed.

## Upstream references

- CommonLibF4 AV: https://github.com/LucaDotGit/CommonLibF4
- F4SE 0.6.23 for Fallout 4 1.10.163: https://f4se.silverlock.org/
