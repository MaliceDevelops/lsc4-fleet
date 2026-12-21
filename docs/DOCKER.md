# Compiling inside Docker

The fleet can run every compile in a container, so neither the compiler nor the code a model wrote runs on your PC.
Set these by hand in `settings.json` (the settings page keeps them when it saves) and restart the fleet:

| Setting | Default | What it does |
|---|---|---|
| `sandbox` | empty | The Docker image to compile in. Empty: compile on this PC with the `xdk` folder, as before. |
| `sandbox_volume` | `xdk-work` | The Docker volume that holds your extracted XDK. |
| `sandbox_warm` | 0 | How many containers to keep open for compiles. 0: a new container for each one. |

The sandbox is one more wall, never instead of one: every check of a source (its text, its `#include` lines, the flags in
`matches.csv`) runs before a container sees it, as it does for compiles on this PC. `docker` is then one of the programs
the fleet runs, so the settings page asks you to OK it, and asks again after Docker updates.

You build the image and the volume yourself, from your own XDK. Nothing of either is in this repo. The fleet expects:

- in the volume, `stage1/XDK/`, the folder with `bin/win32/cl.exe` and `include/`;
- in the image, `bash`, `/usr/bin/python3` with `capstone` and `pefile`, and for the deep search on misses
  `tree-sitter==0.27.0` and `tree-sitter-cpp==0.23.4` (without them that search and the records
  of what closed a match don't run; the Settings check, the log and `fleet.py --status` say so), Wine, and a Wine prefix made when the image was
  built (`WINEPREFIX`), owned by the image's user;
- in the image, `/opt/xdk/xbox-cl`: a script that turns `/` paths into `Z:\` paths, sets `INCLUDE` on a line of its own
  (`export INCLUDE=...`), and runs `cl.exe` under Wine. The fleet replaces that line with the XDK's `include\xbox` alone,
  so a source that compiles here compiles on everyone's PC.

Containers have no network and no capabilities. The C++ clone, the XDK and the game image are mounted read-only.

## Containers kept open

A new container takes 3-5 s per compile, nearly all of it starting Wine. An open one takes about 0.4 s and writes nothing
to the disk: its Wine prefix and its temporary files are in RAM, about 1.3 GB each.

- Another one starts only while the others are busy and more than 10 GB of memory is free. One closes after 10 idle
  minutes, or as soon as less than 7 GB is free.
- Each source gets its own folder with only the checked repo files it includes, deleted after the compile.
- A compile that runs for too long ends, and the model is told so.
- An EXACT from an open container is compiled again in a new one, and only that answer counts.
- When an open container fails, it is closed and rests for 30 seconds or more. New containers do its work meanwhile.
- They end with the fleet, also when its process is killed.

Full checks, the settings page and `fleet.py`'s own tests always use new containers.

`python -I scripts/sandbox.py --compare 82172778 82A137C0` compiles matched rows of your clone both ways, as they are
and with an error in them, and stops at the first difference.
