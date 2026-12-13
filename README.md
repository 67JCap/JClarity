 JClarity

Slang-compiled GLSL shader previewer, multi-layer timeline studio, shader sandbox, and media export pipeline with hot reload and an MCP server.

## Features

- **Multi-Layer Timeline Studio**: Compose video, image, and test-card clips across layers with blend modes (`normal`, `add`, `screen`, `multiply`), opacity, per-clip shader chains, and master post-processing passes.
- **Interactive Canvas Transforms**: Scale, move (`X`/`Y`), and rotate clips directly on the preview canvas (or via clip inspector controls) with matching server-side export.
- **Shader Sandbox**: Edit `.slang` / `.glsl` shaders with live WebGL2 preview, parameter annotations (`@ui`), and hot reload.
- **Export & MCP**: Render to PNG, GIF, WebM, MP4, or image sequences via ModernGL + FFmpeg, or drive pipelines via REST and the built-in `/mcp` server.

## Prerequisites

- **Python 3.10+**
- **`slangc` (Slang Compiler) — must be installed separately**:
  JClarity does not bundle `slangc` inside the Python package. Install the [Slang release](https://www.google.com/search?q=https%3A%2F%2Fgithub.com%2Fshader-slang%2Fslang%2Freleases) for your OS and either:
  - add `slangc` to your system `PATH`,
  - place it in `.tools/slang/`,
  - set `JCLARITY_SLANGC_PATH=/path/to/slangc`, or
  - configure `slangc_path` in `jclarity.toml`.
- **FFmpeg / FFprobe** (required for video/audio decoding and export): install system-wide on `PATH`, or install the optional `imageio-ffmpeg` extra.

## Installation & Quick Start

```bash
pip install -e .
# Optional: bundled ffmpeg if not installed system-wide
pip install -e ".[ffmpeg]"
```

Run the server and open Studio in your browser (`http://127.0.0.1:8420`):

```bash
python run.py --open
```

Verify environment (`slangc`, `ffmpeg`, OpenGL context):

```bash
python run.py --check
```
