# Engine version

| Item | Value |
| --- | --- |
| Engine | Godot **4.7.2-stable** |
| Build | `Godot_v4.7.2-stable_linux.x86_64` (standard build, no C#) |
| Released | 2026-08-18 |
| Language | typed GDScript |
| Renderer | Forward+ (default), Compatibility (launch option) |
| Project file | `project.godot` (`config/features = ["4.7", "Forward Plus"]`) |

The binary is downloaded by `tools/fetch_engine.sh` into `.tools/`, which is
git-ignored. It is a build tool, not source.

## Why 4.7.2

It was the current stable release when this build was made. Nothing in the
project uses a feature newer than 4.2, so a 4.2 or later 4.x binary can run the
suite; only 4.7.2 was used for the results in the README.

## What is not pinned

- The GPU driver (NVIDIA proprietary on the development machine).
- Export templates. No export template set was installed, so no `.pck` or
  executable bundle was produced here. See "What was not verified" (section 11)
in the README.
- Godot 4.7.2 is **not** in this repository. `tools/fetch_engine.sh` downloads it,
  and `.tools/` is git-ignored. Clone the repository, then run that script once.
- The `project.godot` file **is** in the repository. A `.gitignore` rule (`*.godot`)
  hid it for a while; the rule now has an exception for it.
- Python (only used by `tools/*.py` for asset preparation).
