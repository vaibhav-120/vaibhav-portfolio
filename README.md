# Vaibhav Shrivastava · Portfolio

Portfolio built with [Astro](https://astro.build) 5, plus a FastAPI voice agent that answers questions about my work. The site ships almost no JavaScript, works in light and dark mode, and the whole project deploys free on Vercel.

## Run it locally

Requires Node.js 18.20+ (20 or 22 recommended).

```bash
npm install
npm run dev        # site only, http://localhost:4321
npm run build      # production build into dist/
```

### Run the voice agent locally

One-time setup:

```bash
python -m venv .venv
source .venv/bin/activate        # Windows: .venv\Scripts\activate
pip install -r requirements.txt python-dotenv
cp .env.example .env             # then add one or more comma-separated Groq keys
sh scripts/download-voice.sh     # Piper voice, ~60 MB (Windows: run in Git Bash)
```

Then, in two terminals:

```bash
uvicorn index:app --app-dir api --env-file .env --port 8000 --reload   # agent backend
npm run dev                                                           # site, http://localhost:4321
```

`npm run dev` forwards `/api` to the backend (see `astro.config.mjs`). The agent panel always shows during local development so you can test it. Backend errors, such as a bad key or a retired model name, are printed in the uvicorn terminal as `[agent] ...` lines.

Alternatively, `vercel dev` runs both together at http://localhost:3000, after a one-time `vercel login`.

## Deploy on Vercel (free)

1. Push this folder to a new GitHub repository.
2. Go to [vercel.com/new](https://vercel.com/new) and import the repository. Vercel detects Astro automatically; keep the default settings.
3. Before deploying, open **Environment Variables** and add `GROQ_API_KEY` (and `BLOCKED_TERMS`, see below). Speech to text needs no key. The full list is in `.env.example`.
4. Click **Deploy**. Every push to `main` redeploys.
4. To use a custom domain, add it under **Project → Settings → Domains**, then set `site` in `astro.config.mjs` to that domain.

## Where to edit things

| What | File |
| --- | --- |
| Name, headline, intro, links, résumé, GitHub | `src/data/profile.ts` |
| Experience, education, skills | `src/data/profile.ts` |
| Case study text and metrics | `src/content/work/*.md` |
| Architecture diagrams | `src/data/diagrams.ts` |
| Latency chart on the home page | `src/components/LatencyCard.astro` |
| Notes / blog posts | `src/content/notes/*.md` |
| What the voice agent knows | `api/_data/knowledge.md` |
| Voice agent rules and models | `api/_lib/agent.py` |
| Speech-to-text provider | `api/_lib/stt_lib.py` |
| Voice agent widget | `src/components/AskAgent.astro` |
| Colors and type | `src/styles/global.css` (tokens at the top) |

Empty values hide their UI. For example, the résumé button appears only once `links.resume` has a URL, and the Notes link appears only once a note has `draft: false`.

To hide a case study until it's cleared, add `draft: true` to its front matter.

### Adding a case study

Create `src/content/work/my-project.md`:

```md
---
title: My project
summary: One sentence on what it is.
order: 6
featured: false
stack: [LangGraph, RAG]
---

## The problem
...
```

Then optionally add a diagram under the same key (`'my-project'`) in `src/data/diagrams.ts`.

## Before you publish

From the open items in the brief:

- [ ] **AI wallet layer** (`ai-wallet-layer.md`): confirm whether "LXX DAO" can be named. It's currently described by approach only.
- [ ] **Agentic RAG platform**: if any part can be open-sourced, add `repo: https://github.com/...` to its front matter to show a code link.
- [ ] **AI-powered LMS**: confirm there's no client name that needs to stay private.
- [ ] **Résumé**: add the public PDF link to `links.resume` in `src/data/profile.ts`.
- [ ] **GitHub**: add your profile URL to `links.github` if you want it shown.
- [ ] **Accuracy pass**: read every case study once. The copy sticks to the brief, but a few lines are written as framing. Change anything that isn't exactly right.
- [ ] **Groq key**: add `GROQ_API_KEY` in Vercel, and list client names in `BLOCKED_TERMS`.
- [ ] **Voice agent**: test locally with `vercel dev`, run the evals, then set `askAgentEnabled: true`.

Worth adding when you have time, because these are the strongest parts of each case study:

- [ ] **Healthcare AI Platform**: what in the architecture and code changed to cut time to first token, what it cost, and what you'd do differently. The draft note `src/content/notes/healthcare-agent-latency.md` already has this outline.
- [ ] **Emnaar**: how the pipeline reaches ~800 ms, and how you handled code-switched Hindi and English.
- [ ] **Old site**: once this is live, take down or redirect the Streamlit app so recruiters don't find the retired projects.

## The voice agent

```
Browser mic ─ silence detected ─→ 16 kHz WAV ─→ /api/stt (FastAPI + Moonshine, its own function) ─ text ─┐
                                                                                                         ↓
                              /api/ask (FastAPI, text only) → Groq: qwen/qwen3.8-27b, falls back to gpt-oss-20b
                                                   │ streams the answer a sentence at a time
Browser ←── audio, played in order ── /api/tts (FastAPI + Piper, its own function) ←── each sentence, requested as soon as it arrives
```

- **No browser speech API:** the browser only captures microphone audio (Web Audio) and plays sound. Speech recognition happens on the server, so the same code runs in desktop and mobile Chrome, Safari, Edge, and Firefox. The browser's own `SpeechRecognition` is not used: it's missing or unreliable on iPhone Chrome and Android Chrome.
- **Ending a turn:** the widget watches the mic level. Once the visitor has been quiet for about 0.5 seconds, it sends what they said as one short WAV clip to `/api/stt`, then asks the agent with the transcript. Sounds with under 0.35 seconds of speech (a cough, a tap) are never sent. Tuning while testing: `?silence=900` (how long a pause ends the question), `?gate=0.12` (the mic level that counts as speech; raise it in a noisy room), `?voice=browser`. The browser console logs a latency breakdown for each answer, including `stt`.
- **How a conversation works:** the visitor presses Start conversation once. The agent answers each question until they press Stop. It listens only between answers: while it is thinking or speaking, the mic is ignored, so it can't be interrupted.
- **Echo handling:** with speakers, the mic can hear the agent's own voice. A transcript that mostly repeats what the agent just said, within about 2.5 seconds of it finishing, is ignored. Headphones avoid the problem entirely, which the widget suggests.
- **Browser support:** any browser with microphone access and Web Audio, over HTTPS. Capture uses an AudioWorklet, with a ScriptProcessor fallback for older browsers. Otherwise the panel explains what's missing instead of starting.
- **Speech to text (free, English only):** `api/_lib/stt_lib.py` runs **Moonshine tiny**, a small English speech model, on the server's CPU with `onnxruntime` (already installed for Piper). A question takes about 0.1 s, against 1.5 s or more for a hosted Whisper, and there is no account, key, or quota. The int8 model (~28 MB, `api/_data/stt/`) ships inside the function, so nothing is downloaded at runtime. It lives in its own function, `api/stt.py`, like the voice, so loading it never slows answers; the widget warms it with `GET /api/stt` when the visitor presses Start. Moonshine is by Useful Sensors, and the English models are MIT-licensed; check the model page before redistributing.
  - **Names:** a small model can mishear unusual names ("Emnaar" as "an hour"). Two things handle it: a short list of fixes in `_FIXES` in `stt_lib.py` (add to it when you hear a mistake), and a line in the agent's prompt telling the language model that names may be misheard.
  - **Optional fallback:** if the local model can't load, and `CF_ACCOUNT_ID` and `CF_API_TOKEN` are set, the clip goes to Cloudflare Workers AI (Whisper) instead. It is slower, but it has a free daily allowance (10,000 Neurons, roughly 200 minutes). Set `STT_LOCAL=0` to use only Cloudflare. Without the keys there is no fallback.
  - **Limits:** each visitor is limited to `STT_RATE_LIMIT_MAX` clips (default 40) per `RATE_LIMIT_WINDOW`.

- **Turning it on for the live site:** set `askAgentEnabled: true` in `src/data/profile.ts` once you're happy with it locally.
- **Keys and secrets:** `GROQ_API_KEY` accepts comma-separated keys; alternatively set `GROQ_API_KEYS`. Keys rotate round-robin per running function instance. Keep them only in local `.env` or Vercel environment variables; they never reach the browser. Groq may still apply shared organization-level rate limits across keys.
- **Client names:** put every name the agent must never say in `BLOCKED_TERMS`, comma-separated. Any sentence containing one is replaced before it leaves the server. This is a backstop: the real protection is that `knowledge.md` contains no client names.
- **Knowledge:** `api/_data/knowledge.md` is the agent's entire world. Edit it when your site changes, and keep it short, since every question sends the whole file to Groq.
- **Free-tier limits:** Groq's limits are the hard ceiling. When they're hit, the agent falls back to the next model, then replies with a "try again or message me on LinkedIn" line. There's no card on the account, so there's no bill. Each visitor is also limited to 20 questions per 10 minutes (`RATE_LIMIT_MAX`, `RATE_LIMIT_WINDOW`).
- **Model order:** Qwen 3.8 27B is tried first, with GPT OSS 20B as fallback. If `GROQ_MODELS` is set in Vercel, update it to `qwen/qwen3.8-27b,openai/gpt-oss-20b` or remove it to use the code default.
- **Three functions:** `api/index.py` handles the conversation and never loads the voice, so it starts fast. `api/tts.py` turns each sentence into audio. `api/stt.py` does the same for speech recognition. Keeping them apart matters: when the voice loaded inside the conversation function, it stalled answers by up to 10 seconds.
- **Voice:** the Piper voice (~60 MB) is too big to ship inside a Vercel function (Hobby functions are capped at about 225 MB), so the speech function downloads it to `/tmp` the first time a new instance is used. The widget triggers that when the visitor presses Start, and uses the browser's voice for any answer that starts before the voice is ready. `PIPER_DISABLED=1` switches Piper off entirely. Locally it's read from `api/_data/diagrams/`. The files are git-ignored. Until the voice is ready, or if it can't be loaded, the browser's built-in voice is used instead. `vercel.json` also leaves out site files and unused parts of `piper-tts` and `onnxruntime` to keep the function small. To try another voice, pass its name to `scripts/download-voice.sh` and set `PIPER_VOICE` and `PIPER_VOICE_BASE_URL` (the voice’s folder on Hugging Face).
- **Licence note:** the `piper-tts` package is GPL-3.0. Running it on your server is fine; keep that in mind if you ever distribute this code as a product.

### Evals

`evals/promptfooconfig.yaml` checks the agent's facts and guardrails: correct latency numbers, no client names, no invented metrics, salary questions sent to LinkedIn, and resistance to prompt injection.

```bash
# with the backend running (uvicorn on port 8000)
BLOCKED_TERMS="name one,name two" npx promptfoo@latest eval -c evals/promptfooconfig.yaml
```

Run it after every change to `knowledge.md` or the agent's prompt.

### After the first deploy

In the Vercel dashboard, open **Deployments → your deployment → Functions** and check that `api/index.py` is listed. Then visit `/api/health`. The first visit starts downloading the Piper voice in the background (`"voice_status": "loading"`); a few seconds later it should show `"voice": true`. Until then, answers use the browser's voice.