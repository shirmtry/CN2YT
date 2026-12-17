# CN2YT Third-Party Notices

CN2YT is distributed with bundled third-party software. This file summarizes the components included in the Windows executable and their licenses. It is provided for attribution and notice purposes; the original license terms of each component apply. No license is granted for CN2YT's own source code beyond rights provided by applicable law or a separate written license from the copyright owner.

## Runtime and packaging

| Component | Version / note | License | Project |
|---|---|---|---|
| Python | 3.11 runtime bundled by PyInstaller | PSF License Agreement | https://docs.python.org/3/license.html |
| PyInstaller | 6.22.3 (bootloader + packaging tool) | GPL-2.0-or-later with PyInstaller bootloader exception | https://pyinstaller.org/en/stable/license.html |
| yt-dlp | 2026.12.12 | Unlicense | https://github.com/yt-dlp/yt-dlp |
| PyYAML | 6.0.5 | MIT | https://pyyaml.org/ |
| Requests | 2.34.2 | Apache-2.0 | https://github.com/psf/requests |
| deep-translator | 1.11.4 | MIT | https://github.com/nidhaloff/deep_translator |
| python-dotenv | 1.2.4 | BSD-3-Clause | https://github.com/theskumar/python-dotenv |
| croniter | 7.0.0 | MIT | https://github.com/pallets-eco/croniter |
| google-api-python-client | 2.204.1 | Apache-2.0 | https://github.com/googleapis/google-api-python-client |
| google-auth-oauthlib | 1.5.0 | Apache-2.0 | https://github.com/googleapis/google-auth-library-python-oauthlib |
| google-auth-httplib2 | 0.4.4 | Apache-2.0 | https://github.com/googleapis/google-auth-library-python-httplib2 |
| edge-tts | 7.4.2 | LGPL-3.0 | https://github.com/rany2/edge-tts |
| FastAPI | 0.168.1 | MIT | https://github.com/fastapi/fastapi |
| Starlette | 1.10.0 | BSD-3-Clause | https://github.com/Kludex/starlette |
| Uvicorn | 0.57.0 | BSD-3-Clause | https://uvicorn.dev/ |
| Pydantic | 2.14.4 | MIT | https://github.com/pydantic/pydantic |
| RapidOCR (rapidocr-onnxruntime) | 1.4.4, includes PP-OCR model files | Apache-2.0 | https://github.com/RapidAI/RapidOCR |
| ONNX Runtime | 1.32.0 | MIT | https://onnxruntime.ai/ |
| OpenCV (opencv-python) | 5.1.0.95 | Apache-2.0 | https://github.com/opencv/opencv-python |
| NumPy | 2.4.6 | BSD-3-Clause | https://numpy.org/ |
| Pillow | 13.0.0 | HPND / MIT-CMU | https://python-pillow.org/ |
| pyclipper | bundled with RapidOCR | MIT | https://github.com/fonttools/pyclipper |
| Shapely | bundled with RapidOCR | BSD-3-Clause | https://github.com/shapely/shapely |
| tqdm | bundled with RapidOCR | MIT / MPL-2.0 | https://github.com/tqdm/tqdm |
| six | bundled with RapidOCR | MIT | https://github.com/benjaminp/six |
| protobuf | bundled with ONNX Runtime / Google libs | BSD-3-Clause | https://github.com/protocolbuffers/protobuf |
| flatbuffers | bundled with ONNX Runtime | Apache-2.0 | https://github.com/google/flatbuffers |
| packaging | bundled | Apache-2.0 or BSD-2-Clause | https://github.com/pypa/packaging |
| certifi | bundled with Requests | MPL-2.0 | https://github.com/certifi/python-certifi |
| urllib3 | bundled with Requests | MIT | https://github.com/urllib3/urllib3 |
| charset-normalizer | bundled with Requests | MIT | https://github.com/jawah/charset_normalizer |
| idna | bundled with Requests | BSD-3-Clause | https://github.com/kjd/idna |
| click | bundled with Uvicorn | BSD-3-Clause | https://github.com/pallets/click |
| h11 | bundled with Uvicorn | MIT | https://github.com/python-hyper/h11 |
| httpx | 0.29.0 (test dependency; bundled only if imported) | BSD-3-Clause | https://github.com/encode/httpx |
| annotated-types | bundled with Pydantic | MIT | https://github.com/annotated-types/annotated-types |
| pydantic-core | bundled with Pydantic | MIT | https://github.com/pydantic/pydantic-core |
| typing-extensions | bundled with Pydantic | PSF-2.0 | https://github.com/python/typing_extensions |
| google-auth / google-api-core / googleapis-common-protos / proto-plus | bundled with Google libraries | Apache-2.0 / BSD-3-Clause | https://github.com/googleapis |
| oauthlib | bundled with Google/Requests OAuth | BSD-3-Clause | https://github.com/oauthlib/oauthlib |
| requests-oauthlib | bundled with Google OAuth | ISC | https://github.com/requests/requests-oauthlib |
| aiohttp / aiohappyeyeballs / aiosignal / attrs / frozenlist / multidict / propcache / yarl | bundled with edge-tts | Apache-2.0 / MIT / BSD | https://github.com/aio-libs/aiohttp |
| tabulate | bundled with edge-tts | MIT | https://github.com/astanin/python-tabulate |
| soupsieve / beautifulsoup4 | runtime dependencies when installed | MIT | https://www.crummy.com/software/BeautifulSoup/ |
| pycparser / cffi / cryptography | dependencies of optional Google/Edge auth stacks when bundled | BSD-3-Clause / MIT / Apache-2.0 or BSD-3-Clause | https://github.com/pyca/cryptography |
| tzdata / python-dateutil | bundled dependencies | Apache-2.0 / BSD-3-Clause | https://github.com/python/dateutil |
| colorama | bundled on Windows | BSD-3-Clause | https://github.com/tartley/colorama |
| rich / markdown-it-py / pygments / mdurl | optional/transitive dependencies if bundled | MIT / BSD-2-Clause | https://github.com/Textualize/rich |

## Test and build-time tools (not required at runtime)

| Component | Version | License | Project |
|---|---|---|---|
| pytest | 9.2.0 | MIT | https://docs.pytest.org/ |
| pyflakes | 4.1.0 | MIT | https://github.com/PyCQA/pyflakes |
| setuptools | build backend | MIT | https://github.com/pypa/setuptools |

## FFmpeg (external, not bundled)

FFmpeg and ffprobe are **not included** in the CN2YT release archive. CN2YT detects them on `PATH`, next to `CN2YT.exe`, or in a `bin\` folder and provides installation instructions when they are missing. Users install FFmpeg separately and are responsible for complying with the license of the FFmpeg build they choose (for example LGPL or GPL builds from the FFmpeg project or third-party distributors such as Gyan.dev).

## Standard license texts and notices

- **MIT License**: Permission is hereby granted, free of charge, to any person obtaining a copy of this software and associated documentation files, to deal in the Software without restriction, including without limitation the rights to use, copy, modify, merge, publish, distribute, sublicense, and/or sell copies, subject to inclusion of this copyright and permission notice. THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND.
- **BSD 3-Clause / 2-Clause**: Redistribution and use in source and binary forms, with or without modification, are permitted provided that copyright notices and this list of conditions are retained; neither the name of the copyright holder nor contributors may be used to endorse derived products without permission. THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND.
- **Apache License 2.0**: Licensed under the Apache License, Version 2.0; you may obtain a copy at https://www.apache.org/licenses/LICENSE-2.0. Unless required by applicable law or agreed to in writing, software distributed under the License is distributed on an "AS IS" BASIS, WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND.
- **LGPL-3.0 (edge-tts)**: edge-tts is licensed under the GNU Lesser General Public License v3.0; source and license information are available at https://github.com/rany2/edge-tts. The LGPL permits use in a larger work subject to its relinking/notice requirements.
- **Unlicense (yt-dlp)**: yt-dlp is released into the public domain under the Unlicense; see https://github.com/yt-dlp/yt-dlp/blob/master/LICENSE.
- **PSF License (Python)**: Python is distributed under the Python Software Foundation License; see https://docs.python.org/3/license.html.
- **PyInstaller**: PyInstaller's bootloader is GPL-2.0-or-later with an exception allowing bundled applications to be distributed under other licenses; see https://pyinstaller.org/en/stable/license.html.

For full authoritative license texts of dependencies, refer to each package's distribution metadata and upstream repository linked above. If a transitive package was not bundled in a particular build, its notice is informational only.
