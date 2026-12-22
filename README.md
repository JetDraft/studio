![JetDraft — From idea to screen · A whale glides above sunlit clouds](docs/jetdraft-banner.webp)

### A free, open-source video editor built for AI filmmaking

Direct each shot, compare takes and edit picture and sound on one timeline

[![Open live demo](docs/live-demo.svg)](https://jetdraft.com/)

**Edit and export to MP4 for free** on your computer without an account, subscription or API key. AI generation is off by default. AI providers may charge for generation

[Install](INSTALL.md) · [First edit](docs/FIRST_EDIT.md) · [Contribute](CONTRIBUTING.md) · [Roadmap](docs/ROADMAP.md) · [Security](SECURITY.md) · [mail@jetdraft.com](mailto:mail@jetdraft.com)

## Give your coding agent the install guide

On your editing computer, give this prompt to a coding agent with terminal access.

> Install the studio locally from https://github.com/JetDraft/studio in a new folder. Read INSTALL.md at the selected revision first. Use editing mode on loopback, verify the UI and API, and give me the local URL, revision and restart instructions. Stop if access fails. Do not read secrets, set up hosting, enable paid services or overwrite existing work.

For a manual install, follow [INSTALL.md](INSTALL.md). You need Git, Node.js 24.14 or later within 24.x, Python 3.12 and FFmpeg with FFprobe. Use a short project path on Windows.

## What you can do

- Break a script into shots. Record the action, timing, camera, continuity and character references for each shot.
- Bring in footage you have the right to use. Compare takes, trim your selection, mix voice, effects and music, and export MP4.
- Connect your own providers later for generation. Inspect requests and estimates before submitting. Charges and usage rights depend on the selected provider.
- Use the local [production API](docs/API.md) to inspect projects and build your own agent workflows. Installing the editor needs no production API token.

A new installation starts empty. Your media and edits live under `.data/`. Keep that directory private and back it up with the server stopped. The four sample films are part of the browser demo.

## Help shape

Join [Discussions](https://github.com/JetDraft/studio/discussions) to share a cut or suggest a workflow. To contribute a translation, a bug report or code, pick a [good first issue](https://github.com/JetDraft/studio/contribute) and read the [contributor guide](CONTRIBUTING.md).

## License

Project code and documentation use [Apache-2.0](LICENSE). [Notices](NOTICE) and [third-party terms](THIRD_PARTY.md) cover the project name, mark and separately licensed components. No hosted service, commercial model, training dataset or film library is included.
