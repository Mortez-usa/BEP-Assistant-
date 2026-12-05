# BEP Assistant

BEP Assistant is an offline Windows app for **BIM Execution Plans**. You add a BEP (PDF, DOCX, TXT, MD, RTF or HTML) and the app does three things:

- **Instantly** (under a second, no AI involved), it lists every rule the BEP sets for project members, split into **Must / Do / Don't**. Each rule is quoted exactly from the document, with its section and page (`§5.1 p.4`), tagged by discipline, searchable, and can be exported as a printable checklist.
- **In the background**, the built-in offline AI fills in the rest of the dashboard: a summary and key facts, the file naming convention broken into its fields, milestones and LOD, deliverables, roles, and software / formats / CDE.
- **On request**, it answers your questions about that file. Answers cite pages (`[p.12]`); clicking a citation shows the source passage. If the document doesn't say something, the AI says so instead of guessing.

You can add many files at once (file picker or drag and drop). Each file's rules appear immediately and the AI analyzes them one after another. Files that can't be read are reported one by one without stopping the others, and adding the same file twice doesn't duplicate it.

Documents, their analysis and each document's chat stay in the app until you remove them (✕ next to the file). To change the name shown at the top of a BEP, click the pen next to it, type the new name, and click the green tick (Enter also saves; Esc or ✕ cancels). Your name replaces the title the AI found. It is used in the exported checklist and kept after restarts. The file name in the list does not change. Everything runs on the PC, and nothing is uploaded.

## Install

Download `BEP-Assistant-Setup-1.1.0.exe` (25 MB) from the [Releases page](https://github.com/Mortez-usa/BEP-Assistant-/releases/latest) and run it. It installs per user and needs no admin rights.

- **First start:** the app downloads its offline AI by itself as soon as it opens (about 22 GB, once, resumable, checked against the official SHA-256). The Must / Do / Don't list works during the download. Progress is shown next to the ⚙ **Settings** button (bottom left), and the details are inside Settings.
- **Company networks:** the download uses the Windows certificate store, so it works behind SSL inspection. It uses the Windows proxy, falls back to Windows' own networking (automatic proxy scripts and proxy sign-in), and tries two mirrors if Hugging Face is blocked.
  - **If everything is blocked:** Settings shows **Download in browser**. When the browser download finishes, the app finds the file in your Downloads folder and sets itself up with no further clicks. It also retries the automatic download every 2 minutes.
- **Upgrading from an earlier version:** install over your current version. The app keeps working with the current offline AI while the improved one downloads in the background (about 22 GB, once). It then switches over by itself, and deletes the old file to free the space. Progress is shown next to ⚙ **Settings**.
- **Theme:** **Settings → Theme** has four colour themes: Crimson, Ocean, Forest and Amethyst. Each follows Windows light or dark mode, and your choice is remembered.
- **Automatic updates:** every 3 days the app checks this repository's Releases page. A newer version downloads quietly in the background and installs by itself when you close the app, with no windows and no questions. The next time you open it, a short message says it was updated; **Settings → App updates** shows what's new and has **Check for updates**. Company networks are handled the same way as the AI download.
- **PCs without internet:** put `Qwen3.6-35B-A3B-UD-Q4_K_M.gguf` next to the setup file before installing. The installer then copies it in, and nothing is downloaded.
- **Requirements:** Windows 10 or 11 64-bit, 32 GB RAM (24 GB minimum) and about 25 GB of free disk space. The included engine needs a CPU with AVX2 (Intel 2013+, AMD 2015+).
- **SmartScreen warning:** the installer is not code-signed, so Windows may show "Windows protected your PC". Click *More info* → *Run anyway*. The app itself runs on the official, signed Python (`python\pythonw.exe`), which avoids the antivirus false positive seen with PyInstaller.

## Why it's fast

- **Rules without AI.** Must / Do / Don't sentences are found with language patterns ("shall not", "must", "is prohibited", "should", "do not"…) in under a second, even for long BEPs.
- **The AI reads only what matters.** Each question and each dashboard card sends the AI only the 4–6 most relevant passages, found with a keyword search (BM25), never the whole document. Answers stay quick even for 100+ page BEPs.
- **Fix button.** If a dashboard card fails or its list is shortened because the AI's answer was too long, **Fix** reruns just that card with more room: Standard 2,048 · Longer 4,096 · Maximum 5,600 tokens, with up to 2× more list items.
- **Schema-constrained AI output.** The dashboard cards use the engine's JSON-schema mode, so results are always well-formed. References the AI invents are removed.
- **Two engine slots.** Chat stays responsive while a document is being analyzed.
- **Analysis is cached.** Reopening the app or a document is instant.
- **Small install.** The runtime is the embeddable Python with all pure-Python libraries in one precompiled zip: 469 files and 68 MB installed. AutoCAD AI was 8,112 files and 263 MB.

## Development

You need Python 3.10+.

```bash
pip install -e ".[dev]"
```

```bash
pytest
```

To run the app in your browser:

```bash
python -m bep_assistant --browser
```

During development, point the app at a llama.cpp server and a model with environment variables:

- `BEP_ASSISTANT_LLAMA_SERVER=/path/to/llama-server`
- `BEP_ASSISTANT_MODEL=/path/to/model.gguf`

or point it at any OpenAI-compatible server with `BEP_ASSISTANT_ENGINE_URL=http://host:port/v1`.

## Building the installer

- **On Windows:** run `packaging\build_windows.ps1`. It downloads the signed Python packages and the official llama.cpp build, with GPU support via Vulkan, then runs the tests and compiles with Inno Setup.
- **The released installer** was built on Linux under Wine, with a CPU-only (AVX2) llama.cpp build.
