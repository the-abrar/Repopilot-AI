<div align="center">

<!-- Animated Hero Banner -->
<img src="https://capsule-render.vercel.app/api?type=waving&height=240&color=0:F97316,50:FB923C,100:7C2D12&text=RepoPilot%20AI&fontColor=ffffff&fontSize=64&fontAlignY=38&animation=fadeIn&desc=Agentic%20Developer%20Intelligence%20for%20any%20GitHub%20Repository&descSize=18&descAlignY=60" width="100%" alt="RepoPilot AI Banner" />

<!-- Animated Typing Tagline -->
<a href="https://repopilot-ai-36o3.vercel.app">
  <img src="https://readme-typing-svg.demolab.com?font=Fira+Code&weight=600&size=20&duration=3000&pause=1000&color=F97316&center=true&vCenter=true&width=820&lines=Chat+with+any+GitHub+codebase;Verifiable+%5Bfile%3Astart-end%5D+line+citations;Auto-generated+Mermaid+architecture+diagrams;Automated+GitHub+Pull+Request+reviews" alt="Typing SVG" />
</a>

<br />

<!-- Live Demo & Tech Stack Badges -->
[![Live Demo](https://img.shields.io/badge/🚀_Live_Demo-repopilot--ai--36o3.vercel.app-F97316?style=for-the-badge)](https://repopilot-ai-36o3.vercel.app)
[![GitHub Repo](https://img.shields.io/badge/GitHub-Repopilot--AI-181717?style=for-the-badge&logo=github)](https://github.com/jabirabrar004-creator/Repopilot-AI)
[![License: MIT](https://img.shields.io/badge/License-MIT-green?style=for-the-badge)](LICENSE)

![Next.js](https://img.shields.io/badge/Next.js-000000?style=flat-square&logo=nextdotjs&logoColor=white)
![TypeScript](https://img.shields.io/badge/TypeScript-3178C6?style=flat-square&logo=typescript&logoColor=white)
![FastAPI](https://img.shields.io/badge/FastAPI-009688?style=flat-square&logo=fastapi&logoColor=white)
![Python](https://img.shields.io/badge/Python-3776AB?style=flat-square&logo=python&logoColor=white)
![PostgreSQL](https://img.shields.io/badge/PostgreSQL-4169E1?style=flat-square&logo=postgresql&logoColor=white)
![Google Gemini](https://img.shields.io/badge/Google_Gemini-8E75B2?style=flat-square&logo=googlegemini&logoColor=white)
![Tailwind CSS](https://img.shields.io/badge/Tailwind_CSS-06B6D4?style=flat-square&logo=tailwindcss&logoColor=white)

</div>

---

## 📑 Table of Contents

- [✨ Overview](#-overview)
- [🖼️ Product Showcase & Screenshots](#️-product-showcase--screenshots)
- [🚀 Key Capabilities](#-key-capabilities)
- [🏗️ System Architecture](#️-system-architecture)
- [🛠️ Tech Stack](#️-tech-stack)
- [🗺️ Project Roadmap](#️-project-roadmap)
- [💻 Local Setup & Development](#-local-setup--development)
- [⭐ Star History](#-star-history)
- [🤝 Contributing & License](#-contributing--license)

---

## ✨ Overview

**RepoPilot AI** is an agentic developer intelligence platform that ingests any public or private GitHub repository, parses its source code into semantic **AST (Abstract Syntax Tree) symbol chunks**, indexes them into **PostgreSQL + `pgvector`**, and lets engineers interrogate their codebase in real time with **verifiable `[file:start-end]` line citations**, **auto-generated Mermaid architecture diagrams**, and **automated GitHub Pull Request reviews**.

🔗 **Live Application:** [https://repopilot-ai-36o3.vercel.app](https://repopilot-ai-36o3.vercel.app)

---

## 🖼️ Product Showcase & Screenshots

### 🖥️ Spatial Landing Hub & Repository Options
<table>
  <tr>
    <td align="center" width="50%">
      <img src="docs/screenshots/landing-hero.png" alt="Spatial Repository Hub" />
      <br />
      <b>Spatial Repository Hub (visionOS Solar Orange Glass)</b>
    </td>
    <td align="center" width="50%">
      <img src="docs/screenshots/landing-hero2.png" alt="Repository Options & Indexed Codebases" />
      <br />
      <b>Private PAT Support, File Limits & Indexed Repositories</b>
    </td>
  </tr>
</table>

### 💬 Real-Time SSE Streaming Chat, Citations & Architecture Map
<table>
  <tr>
    <td align="center" width="50%">
      <img src="docs/screenshots/workspace-chat.png" alt="Real-Time Streaming RAG Chat" />
      <br />
      <b>Real-Time Token Streaming with Reactive AI Orb</b>
    </td>
    <td align="center" width="50%">
      <img src="docs/screenshots/workspace-chat2.png" alt="Cited Sources & Code Viewer" />
      <br />
      <b>Clickable <code>[file:start-end]</code> Line Citations</b>
    </td>
  </tr>
  <tr>
    <td align="center" width="50%">
      <img src="docs/screenshots/workspace-chat3.png" alt="Syntax Highlighted Source Viewer" />
      <br />
      <b>Split-Screen File Explorer & Highlighted Source Code</b>
    </td>
    <td align="center" width="50%">
      <img src="docs/screenshots/architecture-map.png" alt="Interactive Mermaid Architecture Diagram" />
      <br />
      <b>Auto-Generated Interactive System Architecture Map</b>
    </td>
  </tr>
</table>

### 📱 Multi-Device Responsive Experience (Mobile, Tablet & Desktop)
<table>
  <tr>
    <td align="center" width="25%">
      <img src="docs/screenshots/mobile-responsive.png" alt="Mobile View 1" />
      <br />
      <b>iPhone Mobile View</b>
    </td>
    <td align="center" width="25%">
      <img src="docs/screenshots/mobile-responsive2.png" alt="Mobile View 2" />
      <br />
      <b>Android Pixel View</b>
    </td>
    <td align="center" width="25%">
      <img src="docs/screenshots/mobile-responsive3.png" alt="Tablet & Split View" />
      <br />
      <b>Multi-Viewport Preview</b>
    </td>
    <td align="center" width="25%">
      <img src="docs/screenshots/mobile-responsive4.png" alt="Responsive Grid View" />
      <br />
      <b>Adaptive Glass Cards</b>
    </td>
  </tr>
</table>

---

## 🚀 Key Capabilities

- **🌳 AST-Aware Code Chunking (`Tree-sitter`):** Parses Python, TypeScript, JavaScript, Go, Rust, Java, and more into function/class-level semantic chunks instead of naive line splits.
- **🔎 Hybrid RAG Retrieval (`pgvector` + FTS + RRF):** Combines dense vector cosine similarity (`gemini-embedding-001`) with PostgreSQL Full-Text Search (`tsvector`) via **Reciprocal Rank Fusion (RRF)** and optional FlashRank cross-encoder reranking.
- **⚡ Real-Time SSE Streaming & Grounded Citations:** Streams token-by-token responses over Server-Sent Events with clickable `[file_path:start-end]` pills that jump straight to and highlight the exact source lines.
- **🗺️ Automated Architecture Diagrams:** Analyzes repository import graphs and module structure to generate interactive, zoomable **Mermaid.js** system diagrams.
- **🤖 Automated GitHub PR Reviewer:** Listens to GitHub `pull_request` webhooks (`HMAC-SHA256` verified), retrieves relevant codebase context via RAG, and posts structured bug, security, and performance reviews directly onto the PR.
- **🪟 Apple visionOS Liquid Glass UI:** Built with Next.js, Tailwind CSS, and Framer Motion featuring a looping iridescent liquid-ring backdrop, reactive AI orb avatar (`idle`, `thinking`, `speaking`), and mobile-first floating navigation.

---

## 🏗️ System Architecture

```mermaid
flowchart LR
    GH[GitHub Repo / Webhook] -->|Fetch Tree & Diffs| ING[AST Chunker & Ingestion Pipeline]
    ING -->|Embeddings + tsvector| DB[(PostgreSQL + pgvector)]
    USER[Next.js visionOS UI] -->|POST /api/chat/stream| API[FastAPI Backend]
    API -->|Vector + FTS + RRF| DB
    API -->|Grounded Context| LLM[Gemini / Groq Streaming LLM]
    LLM -->|SSE Tokens + Line Citations| USER
    GH -->|PR Event HMAC-SHA256| PRW[Automated PR Reviewer]
    PRW -->|RAG Context + Review| GH
```

---

## 🛠️ Tech Stack

| Layer | Technologies |
| :--- | :--- |
| **Frontend** | Next.js 14 (App Router), React 18, TypeScript, Tailwind CSS, Framer Motion, Mermaid.js |
| **Backend** | Python 3.12, FastAPI, SQLAlchemy 2.0 (Async), Pydantic v2, `sse-starlette`, `httpx` |
| **AI & Retrieval** | Google Gemini (`gemini-3.5-flash-lite` / `gemini-embedding-001`), Groq (`llama-3.3-70b-versatile`), Tree-sitter AST |
| **Database** | PostgreSQL 16 + `pgvector` (`HNSW` / cosine similarity + GIN full-text search) |
| **Deployment** | Vercel (Frontend & Serverless API), Supabase / Docker Compose |

---

## 🗺️ Project Roadmap

- [x] **Phase 1 — Core Backend & Vector Schema:** FastAPI async architecture, SQLAlchemy 2.0 models, `pgvector` schema, and environment validation.
- [x] **Phase 2 — GitHub Ingestion & AST Chunking:** Recursive GitHub tree fetcher, smart file filtering, and Tree-sitter AST symbol extraction with live SSE progress tracking.
- [x] **Phase 3 — Hybrid RAG & Streaming Chat:** Dense embeddings, PostgreSQL FTS + RRF hybrid search, citation verification, and real-time SSE token streaming.
- [x] **Phase 4 — Architecture Maps & Code Viewer:** Automated Mermaid.js system diagram synthesis and interactive syntax-highlighted source citation viewer.
- [x] **Phase 5 — Automated GitHub PR Reviewer:** `HMAC-SHA256` webhook verification, PR diff analysis, RAG-grounded code review generation, and GitHub comment posting.
- [x] **Phase 6 — visionOS Spatial Liquid Glass UI:** Multi-device responsive Next.js interface with reactive AI orb avatar, solar-orange glass surfaces, and cloud deployment.
- [ ] **Phase 7 — Multi-Repo Cross-Search & GitHub App:** Organization-wide cross-repository querying and one-click GitHub Marketplace App installation.

---

## 💻 Local Setup & Development

### 1. Clone the Repository
```bash
git clone https://github.com/jabirabrar004-creator/Repopilot-AI.git
cd Repopilot-AI
```

### 2. Run the FastAPI Backend
```bash
cd backend
python -m venv .venv
# Windows: .venv\Scripts\Activate.ps1 | macOS/Linux: source .venv/bin/activate
pip install -r requirements.txt
cp .env.example .env
# Add your DATABASE_URL, GEMINI_API_KEY, and GITHUB_TOKEN in backend/.env
uvicorn app.main:app --reload --port 8000
```

### 3. Run the Next.js Frontend
```bash
cd frontend
npm install
cp .env.example .env.local
# Set NEXT_PUBLIC_API_URL=http://localhost:8000
npm run dev
```
Open **[http://localhost:3000](http://localhost:3000)** in your browser.

---

## ⭐ Star History

<div align="center">

<!-- Repo stats card (stars, forks, contributors, radar chart & global rank) -->
<a href="https://www.star-history.com/jabirabrar004-creator/Repopilot-AI">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="https://api.star-history.com/chart?repos=jabirabrar004-creator/Repopilot-AI&style=landscape1&theme=dark" />
    <source media="(prefers-color-scheme: light)" srcset="https://api.star-history.com/chart?repos=jabirabrar004-creator/Repopilot-AI&style=landscape1" />
    <img alt="RepoPilot AI Star History Card" src="https://api.star-history.com/chart?repos=jabirabrar004-creator/Repopilot-AI&style=landscape1" width="100%" />
  </picture>
</a>

<br />

<!-- Global rank badge -->
<a href="https://www.star-history.com/jabirabrar004-creator/Repopilot-AI">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="https://api.star-history.com/badge?repo=jabirabrar004-creator/Repopilot-AI&theme=dark" />
    <source media="(prefers-color-scheme: light)" srcset="https://api.star-history.com/badge?repo=jabirabrar004-creator/Repopilot-AI" />
    <img alt="Star History Rank" src="https://api.star-history.com/badge?repo=jabirabrar004-creator/Repopilot-AI" />
  </picture>
</a>

<br /><br />

<!-- Classic star growth chart -->
<a href="https://www.star-history.com/?repos=jabirabrar004-creator%2FRepopilot-AI&type=date&legend=top-left">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="https://api.star-history.com/chart?repos=jabirabrar004-creator/Repopilot-AI&type=date&theme=dark&legend=top-left" />
    <source media="(prefers-color-scheme: light)" srcset="https://api.star-history.com/chart?repos=jabirabrar004-creator/Repopilot-AI&type=date&legend=top-left" />
    <img alt="Star History Chart" src="https://api.star-history.com/chart?repos=jabirabrar004-creator/Repopilot-AI&type=date&legend=top-left" />
  </picture>
</a>

</div>

---

## 🤝 Contributing & License

Contributions, issues, and feature requests are welcome! Feel free to open an issue or submit a pull request.  
Distributed under the **MIT License**. See [`LICENSE`](LICENSE) for more information.

<div align="center">

⭐ If RepoPilot AI helps you, please give the repo a star!

</div>
