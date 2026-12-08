# STI War Room

## Demo

[![STI War Room walkthrough (sped-up preview)](docs/demo-preview.gif)](https://talyanai.github.io/media/warroom-demo.mp4)

[Watch the full video](https://talyanai.github.io/media/warroom-demo.mp4) (79 seconds, no sound. Scripted demo responses, not live model output.) The file is also in [`docs/demo.mp4`](docs/demo.mp4). The preview above is sped up.

One shared chat room for **you** and four specialist agents:

| Agent | Role | Knowledge |
|---|---|---|
| **Dana (דנה)** | HR / organizational-behavior consultant | Your OB course summary |
| **Alon (אלון)** | Senior project & product management mentor | RAG over your Udemy course transcripts |
| **Noa (נועה)** | Brand & marketing strategist | Branding guides in `knowledge\Branding\` + `brand.md` |
| **Lior (ליאור)** | Visual & brand designer (critical and caring) | `brand.md` + generated `knowledge\design-web.md` |

All agents read every message in the room, inspect uploaded documents and images, and answer in the same thread. Then each agent may add **one** short reaction to **one** teammate's answer: agree, challenge, or add a point. There is one reaction round, then they stop.

- Hebrew RTL interface. Agents answer in Hebrew, or in English if you write in English.
- Dana's knowledge comes from your Organizational Behavior course summary (loaded into her system prompt).
- Alon uses real RAG over your Udemy course transcripts (local Chroma vector store), and lists the source files/lectures his answer drew from.
- Noa and Lior work from your brand book `brand.md`. Lior also uses `design-web.md`, a researched design reference that the app generates itself (see section 4).
- Upload multiple files per message (documents, spreadsheets, presentations, and images) via the paperclip button, drag-and-drop, or `Ctrl+V` paste.
- History and uploaded files are saved locally (`data\chat.db` + `uploads\`), so you can close the app and pick up the conversation later.
- Runs entirely on your PC. Files and messages are sent only to the Gemini / Claude APIs configured in `.env`.

---

## About this project

A multi-agent assistant I designed and built with Claude Code. Four specialist agents (HR, project management, brand strategy, visual design) share one conversation with the user, see each other's answers, and react to one another. The interface is a meeting room: a table with the user at the head, the agents around it, and files dropped onto the table.

![STI War Room: a meeting-room interface with four agents around a table](docs/war-room.png)

What it shows:
- **Several agents in one thread**, each with its own persona, model setting and knowledge. After the answers, each agent adds at most one short reaction addressed to one teammate, and the round ends.
- **Scoped knowledge:** RAG over course transcripts in a local Chroma store, a read-only brand book, and a design reference the app generates with Claude web search. URLs the model did not actually retrieve are removed in code.
- **Scoped file access:** an `@mention` limits an uploaded file to one agent. Images, and the first pages of PDFs and PPTX decks, are rendered so the design agent can review how they look.
- **Operating it:** an API cost meter (tokens, searches, estimated dollars), a free local refresh separate from the paid research update, and a meeting summary with decisions and an owner per task, exportable to Word.

**What is verified, and what is not**
- I checked it end to end by hand against the live APIs: all four agents answer, reactions go to the right teammate, a file sent to one agent is invisible to the others, `brand.md` is never modified, and the cost meter matches the token counts.
- There is no automated test suite and no CI.
- Single user, local only (it binds to 127.0.0.1), no login. The interface and the agent prompts are in Hebrew. `start.bat` is for Windows, and the PPTX preview needs PowerPoint or LibreOffice installed.
- Each answer costs API credit; the meter shows an estimate, not your bill.

**Not included in this repository:** my course summaries, transcripts, branding guides and brand book. Put your own in `knowledge/` (see the templates there). Without them, the agents say so and answer from general knowledge, marked as such.

---

## 1. Setup (one time)

1. **Install Python 3.10+** from https://www.python.org/downloads/ and tick **"Add python.exe to PATH"** during install.
2. **Get an API key**
   - Gemini: https://aistudio.google.com/apikey
   - Claude: https://console.anthropic.com/
3. **Double-click `start.bat`.** On the first run it:
   - creates a virtual environment in `.venv\` and installs the dependencies,
   - creates `.env` from `.env.example` and opens it in Notepad so you can paste `GEMINI_API_KEY` and/or `ANTHROPIC_API_KEY`,
   - launches the server and opens your browser.

## 2. Run

```bat
start.bat
```

The browser opens at **http://127.0.0.1:8765** (or double-click the **STI War Room** shortcut on your Desktop). Keep the console window open while you use the app; close it (or press `Ctrl+C`) to stop.

Manual alternative (PowerShell):

```powershell
.\.venv\Scripts\python.exe run.py
```

## 3. Uploading Files into the Room

You can attach **multiple files per message** using the paperclip button (**צירוף קבצים**), dragging and dropping files onto the chat area, or pasting images (`Ctrl+V`).

### Supported file types & how they are processed

| Category | Formats | Local Processing |
|---|---|---|
| **Documents** | `.pdf`, `.docx`, `.txt`, `.md` | Text (and tables/headings) extracted locally on upload. Scanned PDFs automatically run a local Windows OCR fallback (plus visual page snapshots when needed). |
| **Presentations** | `.pptx` | Slide titles, body text, tables, and speaker notes extracted per slide. |
| **Spreadsheets & Data** | `.xlsx`, `.csv` | Worksheets and CSV rows (UTF-8, UTF-16, Windows-1255 Hebrew) extracted as structured tables. |
| **Images (Vision)** | `.png`, `.jpg` / `.jpeg`, `.webp` | Passed directly to the model (Claude / Gemini) as native multimodal vision input. |

### Limits, Long-File Chunking & Visibility

- **Size limit:** **25 MB per file** (`uploads.max_mb` in `config.yaml`). Oversized or unsupported files immediately show a friendly Hebrew error message.
- **Long files (automatic RAG chunking):** Documents longer than `24,000` characters (`uploads.direct_chars` in `config.yaml`) are automatically chunked and indexed into the local Chroma vector store (`data\chroma\`). The app notifies you both on upload and in the chat thread when this happens, retrieving the most relevant sections per question.
- **Visibility & `@mentions`:**
  - Files attached to a normal message are visible to **all agents** in the room.
  - Files attached to a message starting with `@דנה` / `@Dana`, `@אלון` / `@Alon`, `@נועה` / `@Noa` or `@ליאור` / `@Lior` (or using the **אל:** selector) are scoped **only to that agent**.
  - **Design review:** Lior reviews uploaded images (PNG/JPG/WEBP) visually. For PDF and PPTX files she also gets the first 3 pages/slides rendered as images. A PPTX is converted to a PDF preview **locally** right after upload (via PowerPoint if installed, otherwise LibreOffice), and the preview is saved next to the file in `uploads\`. If neither is installed, Lior sees only the deck's text and says so.
  - Each attached file appears as a chip under your message; click `✕` on the chip to remove it from that message.
- **Source attribution & honesty:** Each agent names the uploaded files it drew from (shown as chips beneath its reply) and states clearly if a file or part of it could not be read — never inventing content.
- **Storage & "קבצים בחדר" panel:**
  - Uploaded files are stored locally on disk under **`uploads\`** (alongside `data\chat.db` which stores their metadata and extracted text), persisting across restarts.
  - The **קבצים בחדר** (Files in this room) panel in the sidebar (or **קבצים** button on mobile) lists every uploaded file with options to **צרף להודעה** (re-attach to a new message) or **מחיקה** (delete permanently from disk and vector store).

## 4. Agent Knowledge Bases

### Dana – HR summary file

Put your structured Organizational Behavior course summary at:

```
knowledge\hr-summary.md
```

If missing or empty, Dana says so **once** in the chat and answers from general OB knowledge, clearly marked "ידע כללי".

### Alon – Udemy course materials (RAG)

Drop your transcripts / notes (`.txt`, `.md`, `.vtt`, `.srt`) into:

```
knowledge\pm-udemy\
```

On startup (or when clicking **רענון ידע**), the app incrementally chunks and embeds them into `data\chroma\`. If the folder is empty, Alon says so **once** and answers from general PM knowledge, clearly marked.

### Brand book – `brand.md` (yours, read-only)

`brand.md` holds the brand colors (HEX), fonts, logo rules and tone of voice. **It is your file**: the app only reads it and never generates, edits or overwrites it. The app looks for it in this order and uses the most recently modified copy:

```
knowledge\brand.md
knowledge\Branding\brand.md
knowledge\Design\brand.md   (or knowledge\Desgin\brand.md)
```

### Noa – branding & marketing guides

Every `.md` / `.txt` file in `knowledge\Branding\` (other than `brand.md`) goes into Noa's system prompt together with `brand.md`. Noa grounds positioning, messaging and tone in these files and marks anything else as "ידע כללי".

### Lior – design agent and `design-web.md` (generated)

Lior works strictly by `brand.md`:
- She flags any color or font outside the brand book and proposes the brand-approved replacement.
- She checks contrast against WCAG.
- She treats rules marked **[הצעה]** as recommendations, not obligations.
- If general guidance conflicts with `brand.md`, she follows `brand.md` and flags the conflict.
- For each issue she finds in an uploaded image or slide, she gives **what doesn't work, why, and a concrete fix**.

`knowledge\design-web.md` is **generated, not hand-written**:
- **What it is:** Lior's design reference, in Hebrew, with one section per topic: color, contrast/WCAG, typography, layout & grids, visual hierarchy, spacing, logo usage, slides, and social posts.
- **How it's built:** with Claude's web search tool. It is built automatically only on the first run (in the background, a few minutes). After that, it is rebuilt only when you click **עדכון מחקר עיצוב** under Lior in the team panel (**הצוות**), after a confirmation that it costs API credit. **רענון ידע** in the top bar is free and local: it only re-reads the knowledge files and re-indexes the course transcripts.
- **Sources:**
  - There is a source URL under every section.
  - The app keeps only URLs that actually came back from the web search, and removes any other link.
  - Sections left without a verified source are flagged in the team panel.
- **Safe rebuilds:** a failed rebuild keeps the previous file.
- **Cost:** each build uses API credit (up to 24 web searches, set by `research_max_searches` in `config.yaml`).
- **Don't edit it by hand:** the next research update overwrites it.

When Lior uses `brand.md` or `design-web.md`, she names the section in her answer (for example `brand.md §2 צבעים`).

## 5. Choosing models – `config.yaml`

```yaml
agents:
  dana:
    provider: claude          # gemini | claude
    model: claude-sonnet-5-5
  alon:
    provider: claude
    model: claude-sonnet-5-5
  noa:
    provider: claude
    model: claude-sonnet-5-5
  lior:
    provider: claude
    model: claude-sonnet-5-5
    research_max_searches: 24   # web searches per design-web.md build
```

`design-web.md` is always built with Claude, because it needs the web search tool, so `ANTHROPIC_API_KEY` is required for it.

- You can use Gemini for both, Claude for both, or mix them.
- Restart the app after editing `config.yaml`.

### Cost meter – `pricing`

The **$ היום** button in the top bar shows today's estimated API cost. Click it for a breakdown by last round, since the app started, today, and all time, plus a per-model split.
- Totals are saved in `data\usage.json`.
- The figures are **estimates** computed from the price list below (USD per 1M input/output tokens, plus web searches). Your exact bill is in the Claude Console.
- Update the prices here if they change:

```yaml
pricing:
  models:
    claude-sonnet-5-5: [2.00, 10.00]
    claude-haiku-5-5: [0.10, 0.50]
  web_search_per_1000: 10.00
```

## 6. Meeting tools

- **סיכום ישיבה** (top bar) writes the minutes of the current conversation: topic, decisions, a task table with owner and due date, each advisor's key point, and open questions. It uses only what was said; when no owner or date was stated, it writes "לא נקבע". You can copy the summary or download it as Markdown or Word (`.docx`, RTL). Each summary is one API call.
- **שאל/י את …** appears under every agent message. Under a reaction it also appears for the teammate being answered. It puts `@name` in the message box and addresses the next message to that agent, so you can continue a thread without typing the mention.

## 7. Folder structure

```
sti-war-room/
├─ start.bat                  ← double-click to run
├─ run.py                     ← starts the server and opens the browser
├─ config.yaml                ← models, RAG, upload limits, and server settings
├─ .env.example               ← template for GEMINI_API_KEY / ANTHROPIC_API_KEY
├─ requirements.txt
├─ app/
│  ├─ main.py                 ← FastAPI routes (SPA, /api/chat, /api/files)
│  ├─ agents.py               ← 4 personas, @mention file scoping, replies + 1 reaction round
│  ├─ uploads.py              ← file validation, PDF/OCR/Office/CSV/Vision + Chroma chunking
│  ├─ knowledge.py            ← HR file loader + Udemy course RAG index
│  ├─ design_knowledge.py     ← brand.md (read-only), Noa's guides, design-web.md builder
│  ├─ llm.py                  ← multimodal Gemini / Claude clients with retries
│  ├─ usage.py                ← API cost meter (tokens, web searches, estimated $)
│  ├─ summary.py              ← meeting summary + Word export
│  ├─ db.py                   ← SQLite persistence for messages and uploaded files
│  └─ config.py
├─ static/                    ← Hebrew RTL single-page frontend (index.html, styles.css, app.js)
├─ knowledge/
│  ├─ hr-summary.md           ← OB course summary (for Dana)
│  ├─ pm-udemy/               ← Udemy transcripts (for Alon)
│  ├─ Branding/               ← brand.md (yours) + branding & marketing guides (for Noa)
│  └─ design-web.md           ← GENERATED design reference (for Lior) – rebuilt on "רענון ידע"
├─ uploads/                   ← uploaded room files persisted across restarts
└─ data/
   ├─ chat.db                 ← SQLite chat history + uploaded file metadata
   └─ chroma/                 ← local vector store (course RAG + long uploaded files)
```
