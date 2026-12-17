# Contributing to JetDraft

Bring questions, ideas and short demonstrations to [Discussions](https://github.com/JetDraft/studio/discussions). For a reproducible bug, [open an issue](https://github.com/JetDraft/studio/issues/new/choose) with steps someone can follow in a clean workspace. To work on an existing task, pick a [good first issue](https://github.com/JetDraft/studio/contribute) and leave a comment before you start.

## Pick a first task

- Reproduce a timeline or audio bug with generated test patterns. Record the exact steps and timecode.
- Check the [installation guide](INSTALL.md) on a new machine. Tell us what the guide assumed.
- Improve a translation. Keep placeholders and user-written scripts intact. Update the seven dictionaries in `src/locales` when adding interface strings.
- Suggest a change to shot planning, a keyboard shortcut or an accessible alternative to a pointer action. Show which editing step it would save.

## Work on a branch

Fork the repository, clone your fork and create a branch for your change. Follow the [development setup](INSTALL.md#3-install-project-local-dependencies-and-build) to install dependencies and build the editor. Use `npm run dev` for the development UI on port 5211 and API on port 5212. Its workspace is `.data-dev/`. No provider tokens or customer projects are needed.

```sh
npm run build
npm test
npm run fixtures
.venv/bin/python -B -m unittest discover -s test
```

On Windows use `npm.cmd` and `.venv\Scripts\python.exe`. The fixture script uses FFmpeg to make short test signals in the ignored `public/media/` directory. Never commit it. Run `python scripts/check_source.py` from a Git checkout to review tracked paths.

## Submit a change

Open one small pull request per change. Link the issue, describe the author workflow, add a regression test and report what you checked. Use only self-created, shareable examples. For visible UI changes include a cropped screenshot from an empty workspace without prompts, private files or personal data.

Do not add model weights, provider credentials, private logs, copyrighted examples, prompts from client projects or copied provider code. Explain the origin and license of any new dependency. By contributing, you confirm you can submit your contribution under Apache-2.0. See [community rules](CODE_OF_CONDUCT.md) and [security reporting](SECURITY.md).
