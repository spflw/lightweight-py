# lightweight (Python)

Run `./build.sh` to build `dist/lightweight` with PyInstaller. The build uses the shared
Python source in `../../src/freehand` and the dependencies pinned in `../../uv.lock`.

- `entry.py`: binary entry point for this edition.
- `build/`: temporary PyInstaller files.
- `dist/`: standalone binary; building does not install it or touch user settings.
