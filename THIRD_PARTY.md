# Components and provenance

The Apache-2.0 license at the root applies to JetDraft's code and documentation. Preserve copyright and license notices when redistributing. Review the terms of the exact versions you ship. This inventory does not license any external service or model.

## In this tree

- [YuNet face detector](https://github.com/opencv/opencv_zoo/tree/main/models/face_detection_yunet) by Shiqi Yu. Unmodified `server/analysis/face_detection_yunet_2023mar.onnx`, [MIT license](server/analysis/YUNET-LICENSE.txt), SHA-256 `8f2383e4dd3cfbb4553ea8718107fc0423210dc964f9f4280604804ed2552fa4`. Used locally for landmark detection.
- The optional scene analysis adapter references [TransNetV2](https://github.com/soCzech/TransNetV2). Its [MIT notice](server/analysis/TransNetV2-LICENSE.txt) is retained for attribution. Additional code and weights are not bundled.
- `docs/jetdraft-banner.webp` is a JetDraft README illustration generated from the project’s Sky Tide artwork and logo. It is separate from the Apache-2.0 license for code and documentation.
- `public/mark.svg` identifies JetDraft. The project name and mark remain separate from the code license. Do not imply affiliation, sponsorship or endorsement. Replace the file with your own branding in a separately named distribution. No films, reference art, fonts, trained voice samples or third-party style thumbnails are checked in. Test patterns are created locally.

## Installed at build time

| Component | Purpose | Upstream terms |
| --- | --- | --- |
| React, React DOM and Scheduler | Interface | [MIT](https://github.com/facebook/react/blob/main/LICENSE) |
| Lucide React | UI symbols | [ISC and upstream Feather notices](https://lucide.dev/license) |
| Inter via Fontsource | Local typeface | [SIL Open Font License 1.1](https://github.com/rsms/inter/blob/master/LICENSE.txt) |
| Babylon.js core | Motion stage | [Apache-2.0](https://github.com/BabylonJS/Babylon.js/blob/master/license.md) |

`package-lock.json` lists npm dependencies and integrity values. The build copies their applicable license texts to `dist/THIRD-PARTY-NOTICES.txt` along with JetDraft's license and notice. Keep these files in redistributed frontend builds.

## Installed separately

Python dependencies are installed from their original wheels with their own notices. See [direct dependencies](requirements.in) and [locked wheel hashes](requirements.txt). They include FastAPI, Starlette, Uvicorn, HTTPX, cryptography, Pillow, OpenCV, NumPy, ONNX Runtime, Playwright and document readers. Some wheels contain other libraries with additional terms. Check the installed license files before packaging a runtime. This source repository does not redistribute wheels, a Python runtime or a browser binary.

[FFmpeg and FFprobe](https://ffmpeg.org/legal.html) are external programs. Their licenses and codec conditions depend on the build. Review them separately before distributing binaries. Optional provider integrations use descriptive product and API names. Their terms, usage limits and fees are independent. Review the upstream model card and license before downloading models, including [Depth Anything V2 Small](https://huggingface.co/onnx-community/depth-anything-v2-small) for depth maps. Credentials, footage and voice permissions are the operator's responsibility.
