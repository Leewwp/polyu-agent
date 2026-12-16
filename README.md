<p align="center">
  <img src="./assets/readme/hero.svg" width="100%" alt="polyu-agent — an unofficial campus Q&amp;A assistant for The Hong Kong Polytechnic University: ask a question, get an answer that cites the official pages it came from">
</p>

<p align="center">
  <a href="README.md"><img src="https://img.shields.io/badge/English-2f81f7?style=flat-square" alt="English"></a>
  <a href="README.zh-CN.md"><img src="https://img.shields.io/badge/简体中文-d0d7de?style=flat-square" alt="简体中文"></a>
</p>

<p align="center">
  <a href="https://github.com/Leewwp/polyu-agent/actions/workflows/deploy.yml"><img src="https://github.com/Leewwp/polyu-agent/actions/workflows/deploy.yml/badge.svg" alt="Deploy"></a>
  <a href="https://github.com/Leewwp/polyu-agent/actions/workflows/backend.yml"><img src="https://github.com/Leewwp/polyu-agent/actions/workflows/backend.yml/badge.svg" alt="CI Backend"></a>
  <a href="https://github.com/Leewwp/polyu-agent/actions/workflows/frontend.yml"><img src="https://github.com/Leewwp/polyu-agent/actions/workflows/frontend.yml/badge.svg" alt="CI Frontend"></a>
  <a href="./LICENSE"><img src="https://img.shields.io/badge/license-Apache--2.0-blue.svg" alt="License: Apache-2.0"></a>
</p>

![PolyUGuide chat page, Chinese UI: the question "图书馆的开放时间是怎样的？" answered with library and study-centre opening hours and a public-holiday timetable](docs/screenshots/chat-answer-zh.png)

**Try it live:** [polyuguide.com](https://polyuguide.com) — no registration needed, with a daily guest quota. Click the "N sources" badge in an answer to expand document names, excerpts and links to the original official pages.

> [!IMPORTANT]
> **Unofficial.** This is a personal project with no affiliation with The Hong Kong Polytechnic University. Answers come from public official pages, are for reference only, and the university's official publications always prevail.

## What it is

PolyU information is scattered across dozens of department sites — Academic Registry, Student Affairs Office, Pao Yue-kong Library, ITS. Working out how to book the swimming pool, how the library printer works or how Add/Drop works means digging through several documents, or asking seniors on Xiaohongshu.

polyu-agent gathers those public pages into one Q&A assistant that shows where each answer came from. It is the code behind [polyuguide.com](https://polyuguide.com), and a second-stage development on [nageoffer/ragent](https://github.com/nageoffer/ragent) (Apache-2.0, baseline pinned to tag 1.1.0): the base supplies the retrieval engine, ingestion pipeline, model routing and admin console; the work here is the campus content, the localized retrieval pipeline and the bilingual interface.

## Why it is different

- **Only public official pages can become answers.** Sources are limited to polyu.edu.hk and department sites that pass per-host admission rules (robots.txt, access attributes, terms). Content behind NetID/SSO or an authenticated session, personalized information, or anything marked internal, confidential or staff-only never enters the knowledge base; public body text on portal domains is judged page by page.
- **Every answer shows its sources.** Inline citation markers, a sources panel with the document name, an excerpt and a link to the original page; the agentic tool block carries a collapsible "N sources" badge. With no evidence it refuses to answer, and stale citations are controlled.
- **News is a source, not evidence.** Media and government feeds (SCMP Education, HKSAR GIA, …) are marked non-official and never enter the Q&A knowledge base. Cards always link to the original publisher, and summaries are AI-generated from the feed title and description — never claimed to be based on the full paywalled article.
- **Real questions drive the evaluation set.** Social-platform questions are used only as de-identified demand signals and colloquial query forms; community answers are never ground truth and posts are never copied. Failed online questions keep only a de-identified scenario and diagnostics, and feed knowledge-gap reports.

## How it works

![How an answer is produced: public official pages pass admission rules into a domain-partitioned knowledge base, while NetID/SSO and internal content are rejected; a question is routed by the intent tree, retrieved through pgvector and Elasticsearch, and answered with citations — or refused when there is no evidence](assets/readme/how-it-works.svg)

The agentic chain can also call in-repo MCP tools through the intent-tree gate: library past-paper search (deep links by course code — the papers themselves stay behind the PolyU NetID wall), campus news search (keyword × topic × time window) and academic-calendar key-dates queries. Skill manuals are loaded progressively with `load_skill`.

## Interface

The news feed pairs bilingual AI summary cards with category filters, a trending board and key dates; the whole UI switches between Chinese and English in one click.

| Chinese | English |
| :--- | :--- |
| ![News feed in Chinese: trending board, key dates, category filters and an AI summary card](docs/screenshots/news-feed-zh.png) | ![The same news feed after switching to English](docs/screenshots/news-feed-en.png) |

The about page carries the project statement, the unofficial disclaimer and the feedback channel:

![About page: project statement, unofficial disclaimer, tip jar and feedback link](docs/screenshots/about-zh.png)

## Running it yourself

- **Locally:** environment and startup follow the upstream documentation and defaults ([nageoffer/ragent](https://github.com/nageoffer/ragent) README, `bootstrap/src/main/resources/application.yaml`). Runtime file storage reuses a self-hosted S3-compatible store (MinIO) on the same host. Retrieval fuses pgvector semantic search with Elasticsearch keyword search (ES 9.4.2 + IK, enabled after lexical retrieval passed measured acceptance, with an overall rollback switch kept); Milvus and LightRAG stay off by default.
- **In production:** container images, single-host orchestration and the deploy pipeline are documented in [deploy/README.md](./deploy/README.md).

## Repository layout

- `bootstrap/` — Spring Boot startup module (main configuration, production profile, application assembly)
- `framework/` / `infra-ai/` — base framework layer and AI infrastructure (model routing, middleware adapters, shared plumbing)
- `rag/` — retrieval domain (knowledge bases and ingestion, intent tree, query rewriting, evaluation, news fetching and heat ranking)
- `agent/` — agentic Q&A chain (ReAct, confirmation cards, tracing)
- `mcp-server/` — MCP tool service (past-paper search, news search, key-dates query), mounted into the agent through the intent-tree MCP gate
- `system/` — users, auth, audit, data retention and other system concerns
- `frontend/` — React frontend (Vite + zustand + Tailwind)
- `resources/` — schema SQL and incremental upgrades, knowledge corpus, demo initializers, local middleware compose
- `deploy/` — production deployment (images, compose orchestration, gateway config, deployment guide)
- `evaluation/` — rerunnable RAGAS-based retrieval evaluation harness
- `docs/` — base documentation (architecture diagrams, release notes, samples)
- `assets/readme/` — visuals used by this README

## Status

The site is live. What is running today:

- **Knowledge base** — 280+ official sources in the library (including multilingual versions), crawled, parsed and ingested, with storage/retrieval consistency reconciliation; URL-sourced documents refresh incrementally on cron, and chunk sizing is frozen by evaluation.
- **Retrieval** — fused pgvector + Elasticsearch (IK) dual channel with the rollback switch retained; a human-reviewed core evaluation set is maintained continuously, and a rerunnable RAGAS-based harness is published under `evaluation/`.
- **Q&A** — multi-model chat routing (primary + failover + circuit-breaker self-healing), scenario-based bilingual prompts, intent-tree routing, no-answer refusal and stale-citation control.
- **News, digest and dates** — multi-type fetchers (sitemap / RSS / JSON API / HTML list) with a heat model, topic clustering and global search (sort direction, category scope); a fixed-window daily digest (previous 08:00 → today 08:00 HKT) stored as independent snapshots and served on `/daily` with two RSS feeds; academic-calendar key dates through a public API and a subscribable iCalendar feed.
- **Accounts** — email registration with a required unique username, login by username or email, self-service account centre, account deletion (recoverable during the 30-day cooling-off period; the final hard delete also removes the account's share snapshots, so existing share links stop working), anonymous-trial quota, and public sharing as immutable snapshots in two granularities (answer shares for a single Q&A turn; conversation shares with a full-conversation / select-turns scope).
- **Platform** — simplified Chinese and English officially supported (traditional Chinese is compatibility-smoke-tested only); a unified mobile layout at ≤860px; anonymous feedback with back-office management and an editable about page; news RSS, sitemap.xml, llms.txt / robots.txt and IndexNow pings.
- **Site copy** — the privacy notice, terms of service and unofficial disclaimer are permanent in the footer; the privacy notice discloses third-party model transmission and data-retention periods.
- **Security** — bcrypt password hashing with transparent upgrade of legacy entries, server-side role checks with write-action audit logs, login rate limiting and lockout, automated data-retention cleanup, single-domain CORS allowlist, SSRF guards on uploaded document sources, gateway-layer response-header hardening.
- **Engineering** — CI gates (backend quality gate, frontend lint + test + build, dependency patrol, gitleaks full-history secret scanning, CodeQL, image vulnerability scanning, dependency audit) and the production deploy pipeline.

The daily digest, key dates, answer sharing (on by default) and the about-page tip jar are feature-flag gated per deployment.

## Roadmap

- **Near term**: launch load test; enable anonymous trial and open registration (feature flags)
- **Corpus expansion**: from launch high-value sources toward full-site mechanisms

  | Dimension | Launch target |
  | --- | --- |
  | Knowledge corpus | 100–300 high-value official sources (high-frequency question domains first); full-site expansion is a later mechanism |
  | Intent tree | from 3 domains / 10–15 intents at the evaluation baseline toward 15–25 intents |
  | Evaluation set | 30–60 human-reviewed core questions (expanding to 80–100); ~20 lexical-retrieval challenge questions planned |

- **News feed GA**: scheduled discovery → automatic classification → feed display
- **i18n**: official traditional-Chinese support
- **Stretch**: a LightRAG graph channel and — subject to compliance and feedback — evaluating contact with the university

## Lineage and license

This project is a second-stage development on an open-source base, not built from scratch. Base capabilities — hybrid retrieval engine, ingestion pipeline, model routing and fault tolerance, admin console — come from [nageoffer/ragent](https://github.com/nageoffer/ragent). The upstream `main` branch is evolving toward 2.0; this project does not follow it wholesale, and upstream fixes are cherry-picked on demand (see the cherry-pick footnotes in the commit history). The lineage stays pinned to the 1.1.0 baseline (commit `f64de341`) and keeps its Apache-2.0 license: [LICENSE](./LICENSE).
