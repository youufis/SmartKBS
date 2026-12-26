# SmartKBS — AI-Powered Smart Teaching Platform

> **🌐 [中文](README.md) | [English](README.en.md)**
>
> **An AI-powered smart teaching platform for primary, junior secondary and senior secondary schools** — subjects, grades and classes are all configuration-driven, **with no subject hard-coded anywhere**.
>
> It covers the five tracks **teach · learn · practise · assess · manage**, with one chapter per track across the 56 feature areas and 100+ feature entries (including second-level tabs — the same inventory as the in-app guide catalog):
>
> - 🏠 **Entry · Home and To-Dos** — dual-layout role-aware dashboard (auto-rotation / manual pin), student task list (multi-facet filters · views · focus mode), always-visible lesson checklist, global platform guide (Kai · colloquial search · permission notes · review, ladder and Class Live guides · one-click jump)
> - 🧑‍🏫 **Teach · Teaching and Resources** — course syllabus (five-level tree · three view modes · role-aware knowledge-point resources), AI lesson cast, AI podcast, AI interactive classroom (OpenMAIC cloud engine · multi-agent lessons · lesson materials · cloud import), AI teaching assistant (teaching snapshot), smart question bank (generate / multi-image extract (batch · concurrent · grouped by source image) / manual entry / id link · reference links · cross-subject formula and chemical-equation rendering · unified long-stem and option layout · list thumbnails · adaptive previews · filter / hand-picked Word export), deterministic figure rendering (function graphs / charts / geometry · paste or drag to upload · manual rotation) with tag maintenance, online exams (AI exam creation · pre-publish checklist · zero-attempt unpublish · draft-only question management · per-student question & option shuffling · newest-first list with new-item pinning and drag ordering · result roster filters · paper review), paper composing with Word export (native formulas, no dropped questions, large papers do not stall the site), AI resource recommendations, AI-generated HTML resources (2D canvas / 3D interactive scenes), web resources / web management / files (three tabs · upload straight from the header · 30-day recycle bin · newest first), local library (standalone knowledge base · AI summary & tags)
> - 🎓 **Learn · Learning and Practice** — AI knowledge Q&A (prompt-based auto web search · attachment append · auto image orientation & compression), AI learning companion (profile · memory · care · attachment append), explore canvas (AI-powered infinite canvas), course exercises, targeted practice (question mix · bank picking · AI-graded subjective answers · result roster filters · roster reminders · newest-first list with new-item pinning and drag ordering), wrong-answer review, daily picks and trending news, code practice (submission roster filters)
> - 🎪 **Practise · Classroom Activities** — class quiz (AI-graded subjective answers · manual re-grading · pick from question bank · result roster filters · newest-first list with new-item pinning and drag ordering), classroom voting, question management, class drill (presentation view · Class Live), class ladder (activity records · board & per-level review · clear interrupted runs · delete / bulk delete · Class Live), Class Live (drill / ladder / smart roll call / paper review · student read-only), buzzer rounds, group discussions, collaborative whiteboard, smart roll call and attendance (voice announcement · polyphone correction), knowledge quests, assignments (chat / files · auto image orientation & compression · auto-grade on submission · top-up / forced regrade · expected roster & reminders), lesson checklist (four states · modal editor · evidence-based completion · AI checkpoints · scores · progress matrix)
> - 📊 **Assess · Analytics and Motivation** — paper review (three entry points · pick & order · staged big screen / presenter view · My reviews: paging, filters, dual view, bulk delete), AI learning analytics, AI class summary (all activities), AI class reports (participation / supervision / resources), teaching briefing, progress and activity monitoring, data export, growth portfolio and the AI portrait, hall of glory (AI citations), plus 12-level titles, achievement badges and the automatic points engine
> - ⚙️ **Manage · System Management** — users and permissions (CSV import in seconds · grade promotion & graduation archive by class of), announcements, notification centre (AI summary), AI skill management, system configuration (cloud/local dual engine + briefing policy + log rotation + chat attachment limit), online incremental upgrade, multi-theme appearance
>
> SSE streaming and WebSocket channels carry classroom concurrency. AI runs on Alibaba Cloud DashScope (Qwen / Wanxiang), DeepSeek or a local Ollama engine, switchable across cloud / hybrid / local tiers; every byte of data stays in local SQLite files and local directories, so the platform can run fully offline.
>

**Version 9.5.0** ｜ **Backend FastAPI** ｜ **Frontend React 19 + TypeScript** ｜ **License AGPL-3.0**

---

<a id="toc"></a>

## Table of Contents

- 📋 [Project Introduction](#intro) · 💡 [Core Design Philosophy](#philosophy) · 🎮 [Demo Environment](#demo) · ✨ [Feature Overview](#overview)
- 📦 [Changelog](#changelog) · 🚢 [Deployment Guide](#deployment) · 🚀 [Quick Start](#quickstart) · 📁 [Project Structure](#structure)
- 💾 [Data Storage](#storage) · 👥 [Permissions Overview](#permissions) · 🔧 [Tech Stack](#tech-stack) · 📄 [License](#license) · ❓ [FAQ](#faq) · 📬 [About](#about)

**Chapters:** [Home and To-Dos](#ch-home) · [Teaching and Resources](#ch-teach) · [Learning and Practice](#ch-learn) · [Classroom Activities](#ch-practice) · [Analytics and Motivation](#ch-assess) · [System Management](#ch-manage)

---

> 📌 **Highlights of V9.5.0** (outline · grouped by feature)
>
> - 📊 **Result rosters**: grade / class filters across exam, practice, quiz and code-practice results · absent lists and status counts follow the scope
> - 🔒 **Paper lock**: exam questions are editable only in draft · published and ended papers are locked
> - ↕️ **List ordering**: newest first by default · new items pinned to top · manual drag order takes priority · unified quiz drag interaction
> - 🎪 **Class ladder**: activity records · History modal · board and per-level review · clear interrupted runs · delete / bulk delete · jump from the pick ledger
> - 🧑‍🏫 **Paper review**: one-click start from exam / practice / quiz results · auto selection · pick & order and must-teach · staged big screen · presenter view · AI review cards and Word export
> - 🗂 **My reviews**: all review records in one place · filters / search / sorting · card / list views · single and bulk delete · five review settings
> - 🎥 **Class Live**: class drill / class ladder / smart roll call / paper review sync to a read-only student view · same-class scope · on by default with remembered choice · automatic offline
> - 🧭 **Kai guide**: catalog, guides, synonyms and regression cases for paper review, class ladder and Class Live
> - 🧮 **Stats and refresh**: unified multiple-choice / true-false handling · unanswered counts toward review value · refresh after grading with new-question prompts
> - 🗣 **Roll-call speech**: more polyphonic surnames and name readings
> - 💻 **Desktop and export**: bundled Python runtime for code practice · Word export renders SVG in-house and restores native equations
> - 📚 **Scope and docs**: 56 feature areas · 100+ feature entries (same inventory as the Kai catalog)
>
> 🔄 **Upgrade notes**: Class Live adds read-only student viewing for drill / ladder / smart roll call / paper review, alongside class ladder records, result roster filters, draft-only exam locking and list ordering; no breaking changes; desktop upgrades in place with data preserved; old data and review records are kept.

---

<a id="intro"></a>

## Project Introduction

**SmartKBS** is an AI-powered teaching platform for primary, junior secondary and senior secondary schools. Deploy it once and lesson preparation, classroom teaching, practice, exams, analytics and motivation all run on one data pipeline — no stitching five or six tools together, and no separate account for every role.

**One account, one pipeline.** Teachers build a course in the syllabus, bind lesson casts, practice, exams, polls, code practice and files to knowledge points, then use the lesson checklist to orchestrate resources and activities into every stage of a lesson; in class, roll-call, cold-call, quiz and whiteboard data land in the database in real time; after class, assignments are graded automatically on submission, practice and exam results flow back, and learning analytics and student profiles update with them; by the next round of preparation, the system already knows which concept this class has not fully grasped; questions in the bank can also be exported to Word by filter or hand-picked selection, in paper, teacher and list layouts. Teaching, learning, practice, assessment and administration are not five modules bolted together — they are five segments of the same pipeline. Exam, targeted practice and class quiz results now open a paper-review lesson in one click: recommend and hand-tune the question set, generate per-question review cards, reveal them step by step on the big screen, and keep answers, explanations and teacher notes on the presenter screen; grading updates refresh the review automatically. Review records gather in My Reviews: paging, filters, search, a card / list dual view, single and bulk delete, with teacher and creation time on each card. Class ladder now keeps activity records too: the History button on its top bar lists every past session with the board and a per-level review, and lets teachers clear interrupted runs, delete a session or bulk delete. The global "Kai" guide (floating button / Ctrl+K / avatar menu) finds features in colloquial language, explains permissions by role, troubleshoots common issues and jumps straight there — new features such as paper review, class ladder records and Class Live are covered too — so a new teacher does not need the manual first. Class drill, class ladder, smart roll call and paper review now also feed the student Class Live page: students in the same class can watch a read-only mirror, answers and explanations follow the teacher's reveal state, and the channel goes offline when the teacher leaves or disconnects.

Questions, options and formulas share the same layout rules: long stems read consistently across quick quiz, quest, wrong-answer review, question bank and exam results, without page-specific clipping or blank space; question-manager previews fill the available width, with wide formulas and code scrolling inside the preview. The question bank follows the same rule: paged loading, server-side thumbnails and reference links, so it stays fast as the bank grows. Question import covers Word and PDF — equations become LaTeX, figures attach to their questions, and imported stems follow the same rendering rules; the bank exports to Word by filter or hand-picked selection, with three layouts for printing, teacher use and archive; exported Word files embed SVG figures as images, with Chinese labels and gradients rendered correctly. Images can also come in as a batch: pick several screenshots, let the backend recognise them concurrently and review the questions grouped by source image, so one blurry page no longer sinks the rest; figures need no saving first — Ctrl+V or a right-click pastes them straight in.

Targeted practice follows the same controllable pipeline: AI can generate with a 3:1 single-choice / true-false preset or a free mix, with per-type bank recall and AI fill; teachers can also search the bank by subject / knowledge point, expand a question to see options, formulas and figures, keep answers hidden by default, and use bank IDs as question numbers. Result rosters can also be scoped by grade and class: exam, practice, quiz and code-practice result pages filter by scope, with absent lists, status counts and grading tags following the selection while overview totals stay whole-activity. Published and ended exams lock their paper questions; only drafts remain editable, and an accidental publish with zero attempts must be unpublished first.

Lists default to newest first, with manual order winning: exam, practice and class-quiz lists sort by creation time descending and pin newly created items to the top; cards remain draggable, manual order takes priority after a drag and survives refreshes or other devices; clear search / filters before dragging so you reorder the full list.

The dashboard is now organised as an entry layer: students get Today Focus / Learning Cockpit, teachers get Inbox First / Teaching Cockpit; students rotate weekly by default, teachers stay fixed but can opt in, and either can choose manually. Learning data moves up, duplicate metrics are removed, announcements are fixed to the latest three, and wide-screen/mobile layouts are tuned separately.

Class drill now handles projection properly: the question card can be enlarged to fill the screen, with the stem, options and explanation scaled up, adjustable font size and an optional browser fullscreen; picking, selecting, submitting, skipping and keyboard shortcuts all keep working in the enlarged view, so students at the back can read along.

Uploads are handled the same way everywhere: knowledge Q&A, homework submission, question extraction and question-bank figures share one orientation and compression pass, phone photos are straightened automatically, oversized images are compressed to the target limit, and any missed image can be rotated manually in the preview or figure manager; chat attachments mix images and documents, append on re-upload, and respect a configurable per-message limit; figures can also be pasted directly (Ctrl+V / right-click) or uploaded in batches, with batch size and max edge driven by system settings.

Files keep the same boundary: executable documents such as HTML and SVG are download-only and never rendered in-page, and their links carry no session token.

**Subject-agnostic by configuration, stages built in.** Subject lists, grades, classes, question types, titles, AI models and prompt templates all come from configuration; switching the course system means changing configuration, not code. Subject display order can also be dragged directly in the Curriculum sidebar (admins only, applies school-wide). The platform itself started from a single "Artificial Intelligence" course and was later generalised into a multi-subject layout — "zero subject hard-coding" is a delivered fact, not a slogan. Three stages are preset — primary, junior secondary and senior secondary — with 12 grades from Grade 1 to Senior 3. A teacher can hold a multi-grade teaching scope such as `高一|高二` (Senior 1 | Senior 2), and all reads and writes are confined to that scope; courses, exercise submission and resource sharing open on the grade intersection.

**Three-tier retrieval, dual engines.** AI goes through a single invocation service: it first queries the cloud Bailian knowledge base, falls back to the local library on a miss, and only then calls the model directly — three tiers, degrading step by step, with citations attached to answers. Generation can run on the cloud (DashScope / DeepSeek) or on local Ollama, switchable across cloud / hybrid / local tiers; whether web search runs is decided from the prompt (the master switch can disable it), while retrieval and generation remain independent. Every teacher-facing AI page shows the current model, whether it is cloud or local, and why it degraded — who is answering and whether sources were consulted is visible at a glance; students do not see it.

| Operating combination | Generation | Retrieval | Typical scenario |
| --- | --- | --- | --- |
| Cloud + cloud (default) | DashScope / DeepSeek | Bailian knowledge base, local library as backup | Stable network; best answer quality and authoritative citations |
| Local + cloud (hybrid) | Local Ollama | Bailian knowledge base | Sensitive student data, but authoritative sources still needed |
| Local + local (fully offline) | Local Ollama | Local library (local embeddings) | Intranet or air-gapped environment; data never leaves the school |

| Dimension | Fact |
| --- | --- |
| Feature scale | 56 feature areas across six chapters under five main lines (including the entry aggregation layer); 100+ feature entries (including second-level tabs) |
| Stages and grades | Primary / junior secondary / senior secondary; 12 preset grades (Grade 1 to Senior 3) |
| Subject constraint | Zero subject hard-coding: subjects, question types, titles and prompts are all configuration |
| AI capability | 3-tier retrieval fallback; cloud / hybrid / local engine tiers; prompt-based auto web search |
| Motivation | 12-level titles + achievement badges + automatic points engine |
| Data storage | 3 SQLite databases + local directories; fully offline capable |
| Roles | Student / teacher / admin, each with its own AI |
| Deployment | Desktop one-click installer / source package / Git clone (online incremental upgrade) |

| ✅ Directly applicable | ⚠️ Needs extension |
| --- | --- |
| Whole-school private deployment for primary and secondary schools, fully offline | Preschool and higher education: no built-in stage rules; extend the grade master data |
| One teaching group sharing a question bank, progress and analytics | Public-cloud multi-tenant SaaS: this release is designed for single-school private deployment |
| A single teacher's lightweight use, one-click desktop install | Non-standard school systems: grades and classes must be reconfigured to school practice |

> 📦 **Three ways to deploy**: one-click Windows desktop installer (no environment, no Python / Node.js) · source package · Git clone (with online incremental upgrades). See the [Deployment Guide](#deployment).

<a id="philosophy"></a>

## Core Design Philosophy

- **🧠 AI native, but bank first** — AI is not a bolted-on chat box; it sits inside authoring, grading, Q&A, analysis and the whiteboard. And one hard rule holds: generation and composing check the question bank first, hand only the gap to AI, and store every AI-generated question for reuse. Each question costs compute once; every later reuse is pure gain.
- **🎯 Teach according to aptitude** — The student-side companion adapts its wording and recommendations to the persona the student chose (encouraging / rigorous / humorous) and to the knowledge points they keep missing and their learning profile; the teacher-side assistant scopes its help to that teacher's classes and subject. One system, a different voice for every learner.
- **🔄 A closed loop, driven by a data flywheel** — Exams, practice, conversations, roll call and class drills all feed the student profile, and the profile in turn drives the next round of AI decisions and resource recommendations. The longer it runs, the better it knows the class — data is not a by-product of reports; it is the input to the next lesson.
- **⚡ On-demand calls, zero idle spend** — Every AI call is triggered by actual use: the daily pick pool refills only when exhausted, news summaries load lazily, summaries are not generated unless opened, and speech synthesis bills nothing while switched off. Schools do not pay for idle compute; the bill follows real usage.
- **🔍 Traceable and transparent, with clear boundaries** — Every AI answer cites its sources, and teachers can see which model answered and why it degraded; students see only the learning content. Capability boundaries are documented too — 12 grades ship built in, while preschool and higher education need their own extensions.

### Product strengths

Eight strengths, each answering a concrete problem.

| Strength | Problem it solves | How it is delivered |
| --- | --- | --- |
| 🧩 One integrated loop | Tool sprawl, fragmented data, an account per tool | Five main lines share one account and pipeline; 56 areas in six chapters |
| 🌐 Configuration-driven, subject-agnostic | Changing subject means changing code | Subjects / grades / question types / titles / prompts are all configuration |
| 🔍 Trustworthy, controllable AI | No idea where an answer came from or which model ran | 3-tier retrieval fallback + citations + live chain visibility |
| 🔒 Local-first | Student data leaves the school; nothing works offline | Three SQLite databases + local directories, fully offline; models and dependencies reachable from China |
| 📌 Lesson checklist loop | "When is a lesson actually done?" has no answer | Four-state lifecycle, evidence-based completion, drill-down by student and item |
| 🏆 Gamified motivation | Motivation rests on external pressure alone | 12-level titles + achievement badges + automatic points engine |
| 📱 Zero-install, multi-device | Installing apps and runtime environments | Works in a phone browser; the desktop build bundles frontend and backend, so no Python / Node.js is needed |
| ⬆️ One-click delivery and upgrade | Deployment is hard; upgrades are feared | In-place Git upgrade: fetch, migrate, install dependencies, restart, with automatic rollback on failure |

<a id="demo"></a>

## Demo Environment

| Purpose | URL |
| --- | --- |
| Development | [http://youufis.oicp.net:8086](http://youufis.oicp.net:8086)  |
| Backup | [http://183.239.51.37:8085](http://183.239.51.37:8085) |

**Test accounts**

| Role | Username | Password |
| --- | --- | --- |
| Teacher | `youufis` | `ultraultra` |
| Student | `s11001` ~ `s11009` | `123456` |
| Student | `s18001` ~ `s19009` | `123456` |

> ⚠️ **Shared demo environment** — every visitor works on the same database of test data, and your actions are visible to others. Do not enter real student names, real grades or any confidential school material.

<a id="overview"></a>

## Feature Overview

The six chapters map one-to-one onto the tracks listed in the preface (🏠 Entry is the layer that aggregates them all):

| Track | Chapter | Covers | Areas |
| --- | --- | --- | :---: |
| 🏠 Entry | [Home and To-Dos](#ch-home) | Dual-layout role-aware dashboard (auto-rotation / manual pin), aggregated student to-dos | 2 |
| 🧑‍🏫 Teach | [Teaching and Resources](#ch-teach) | Course syllabus (drag-to-order subjects and courses · role-aware knowledge-point resources), AI lesson cast, AI interactive classroom (OpenMAIC cloud engine · materials · cloud import · archive export), AI podcast, AI teaching assistant (teaching snapshot · structured output), question bank management (generate / image extraction (batch · concurrent · grouped by source image) / Word·PDF import / manual entry / id link · reference links · cross-subject formulas · unified long-stem and option layout · list thumbnails · figure management (paste / drag upload) · manual rotation) and tag maintenance (with recycle bin), exam publishing (AI exam creation · per-student shuffling · pre-publish checklist · draft-only management · newest-first and drag ordering · result roster filters), smart paper generation and Word export (with figures · large papers do not stall the site · built-in figure renderer), AI teaching resource recommendations, AI-generated HTML resources (2D / 3D scenes), web resources (browse · groups · sharing), web management (upload · AI generation · organize · recycle bin), files (upload · sorting · in-app preview · executable documents download-only), local library (AI summary & tags) | 14 |
| 🎓 Learn | [Learning and Practice](#ch-learn) | AI chat (prompt-based auto web search · attachment append · auto image orientation & compression), AI companion (profile · long-term memory · care · attachment append), explore canvas, course exercises, targeted practice (question mix / bank picking / result roster filters / newest-first and drag ordering), wrong-answer review, daily picks and news, code practice (submission roster filters) | 8 |
| 🎪 Practise | [Classroom Activities](#ch-practice) | Class quiz (roster filters · newest-first and drag ordering), voting, questions, class drill (presentation view), class ladder (activity records · board & per-level review · clear interrupted runs · delete / bulk delete), Class Live (drill / ladder / smart roll call / review · student read-only), buzzer rounds, discussions, whiteboard, attendance and roll call, assignments (chat / files · auto image orientation & compression · auto-grade on submission · top-up / forced regrade), knowledge quests, lesson checklist (four states · modal editor · evidence-based completion · AI checkpoints · scores · progress) | 10 |
| 📊 Assess | [Analytics and Motivation](#ch-assess) | Paper review (exam / practice / quiz results · pick & order · staged big screen / presenter view · Class Live · My reviews: paging, filters, dual view, bulk delete), learning analytics, class summary (all activities), AI class reports (participation / supervision / resources), teaching briefing, progress, activity monitoring, view tracking, exports, points, classroom points, hall of glory (AI citations), growth portfolio, My portrait | 14 |
| ⚙️ Manage | [System Management](#ch-manage) | Users (incl. grade promotion & graduation archive by class of), announcements, configuration (cloud/local dual engine · external engine plugins · chat attachment limit · extraction and figure upload), skills, notifications (AI summary), upgrade, about, other services | 8 |

> The global guide (Kai) works across chapters: colloquial entry finding, role-aware permission notes, troubleshooting, page actions and one-click jumps; paper review, My Reviews, class ladder and Class Live are covered.
>
> The **permission note** at the end of each section states which roles can reach that feature; the full matrix is in the [Permissions Overview](#permissions).

### Mobile access

The platform runs directly in a phone browser - **no app to install**. On a phone the focus is "students practise and check, teachers review and approve"; heavy management pages stay desktop-only.

#### Pages open on mobile

| Role | Count | Pages |
| --- | --- | --- |
| Student | 29 | dashboard, AI companion, wrong questions, daily picks, hot news, notifications, announcements, classroom questions, quick quiz, to-dos, homework, points and titles, exams and results, weekly AI profile, companion settings, knowledge quests, synced practice, classroom interaction, Class Live, classroom polls, group discussions and rooms, files, growth portfolio, showcase, my pages, web resources, explore canvas, about |
| Teacher / admin | 24 | dashboard, teaching briefing (read-only), AI assistant, notifications, announcements, question management, AI class summary, learning analytics, assignment grading confirmation, classroom points, weekly AI profile, group discussions and monitor, quest records, summary export, files, growth portfolio, showcase, my pages, web resources, web management, explore canvas, about |

#### How it behaves on a phone

- A fixed five-slot bottom bar: home / companion (assistant for teachers) / wrong questions (questions for teachers) / notifications / **menu**, which lists everything available for the current role
- Features that are not adapted hide their entry; opening one by URL shows a "use the desktop app" notice with a one-tap way back
- Exam taking, quiz answering and quest battles are standalone full-screen pages with enlarged touch targets and a persistent countdown and progress bar
- Lists (notifications, announcements, exams, quiz records, homework, resources) switch to cards or scroll sideways on narrow screens, so titles never collapse into one character per line

#### Desktop only

Question bank management and paper composing, question maintenance, user management, system configuration, roll call, class drill, class ladder, AI podcast and lesson cast generation, activity monitor, summary export, curriculum maintenance, group discussions, quest administration, code practice, collaborative whiteboard, admin console

<a id="ch-home"></a>

## Home and To-Dos

What you see first after login — the role-aware dashboard and the student to-do list, the entry layer for all five tracks.

### Dashboard (System Home)

After login, the smart dashboard is displayed by default, aggregating key data by role; manual refresh with updated-at, auto revalidation on return to foreground, skeleton first load:

- 🧭 Dual layouts: Today Focus / Learning Cockpit for students, Inbox First / Teaching Cockpit for teachers; students rotate weekly by default, teachers stay fixed, both can switch manually or resume auto
- 📊 First-screen order: action / to-dos → key numbers → learning data → feeds; learning data no longer sinks to the bottom

**Student Side:**

- 📋 Pending exams count, completed exams count
- 🏆 Cumulative classroom points and class ranking
- ✅ Active tasks count and weekly conversation count
- 📝 Pending class quizzes, participated votes
- 📅 Upcoming exam list (one-click start)
- 📈 Recent exam results (score/pass status)
- 📢 Latest three announcements, fixed one-line rows
- 📌 Lesson checklist always visible: live checklists on top, last lesson shown when idle
- 🧘 One-line focus summary with sorting hint, same height as the lesson checklist
- ⏱️ Recent activity timeline
- 🚀 Quick access (Q&A/Exam Center/Points/Interaction)

**Teacher/Admin Side:**

- 📊 Exam overview (total/draft/published/ended)
- 📋 Total task submissions and active tasks
- 👥 Total students, total teachers, teaching subjects
- 🎯 Weekly roll call count
- 📝 Total class quizzes and in-progress count
- 📊 Active votes and respondent count
- 💬 Today's conversation count
- 🚀 Quick access (AI Chat/Exam Publishing/Roll Call/User Management/Interaction)

> **Available to all logged-in users**

---

### To-Do Items (Student Task Aggregation)

Student-specific task aggregation board:

- 🎒 Multi-facet filters: status chips / category / type / teacher / subject-course (2-level) / due window / resource kind / keyword — AND across facets, click to apply
- 🗂 Multi-view: grouped list (status / type / teacher / course axis) + deadline timeline + compact density; inline filter panel, collapse state & checks all remembered
- 🧘 Focus mode (on by default): only overdue + due-in-3-days + live items, long tail collapsed to one line; home shows the same "N to do today"
- 🔗 Links can carry filters and views, taking priority over personal preferences without writing them back; filtered-empty vs truly-empty separated
- ⚡ Persistent today-focus bar; live pulse badge; retryable failures; auto re-check on foreground; done review (30 days, semantic score colors)

> **Available to students**

---

<a id="ch-teach"></a>

## Teaching and Resources

The teacher's full path from preparation to shared resources: syllabus, AI lesson cast, authoring, composing, exams, AI-generated and shared content.

### Course Syllabus (Course Guide)

Subject → Course → Chapter → Section → Knowledge Point five-level tree structure:

> Terminology: **subject** = the `SUBJECTS` list in System Configuration (it owns the question bank and course resources); **course** = one entry in the `courses` table (a textbook volume or a school-designed course, e.g. *Data and Computation*). The two are parent and child and are never interchangeable.

- **🤖 AI Smart Generation**: Paste text or upload files (txt/md/pdf/docx), AI automatically extracts course structure
- **✏️ Manual Management**: Add, edit, delete courses/chapters/knowledge points
- **🔀 Drag-and-Drop Sorting**: Sort within and across levels for flexible organization
- **🧭 Subject order**: subject groups in the sidebar can be drag-ordered (admins only, students see the same order); course order is open to teachers within their teaching scope
- **🔗 Resource Binding**: Bind 7 types of resources to knowledge points (HTML courseware, downloadable files, questions, exams, discussions, class quizzes, tasks)
- **✅ Learning Progress Tracking**: Students learn knowledge points one by one, mark completion status, real-time progress bar
- **📊 Course Progress Overview (Teacher)**: Knowledge point completion progress matrix for all students in a class, filterable by grade/class
- **🏋️ Course Exercises**: Teachers generate 10 multiple-choice questions per knowledge point with one click; students answer online
- **🖥 Three view modes**: Focus (hides the top bar and navigation) / split / non-modal overlay, switched by the measured width of the content area; step through knowledge points with Previous / Next
- **🎯 Multi-grade courses**: one course can target several grades at once, and the grade separator is parsed the same way everywhere
- **🚪 Disabled means withdrawn**: disabling a course closes every student-facing entry point, while teachers and admins can still open it to restore or delete it

> **Admin/Teacher can manage; Student can view and mark progress**

---

### Teaching Assistant (Teacher/Admin Exclusive)

AI-powered teaching tool assistant for teachers and administrators:

- **📝 Smart Lesson Planning**: Automatically generates complete lesson plans based on topics (teaching objectives, teaching process, classroom activities, homework design)
- **📄 Auto Exam Generation**: Generates exam papers and class quizzes by knowledge point/question type/difficulty
- **📊 Learning Analytics**: Analyzes class or individual student performance data, identifies weak points and areas for improvement
- **🎯 Activity Planning**: Designs classroom interaction plans (group discussions, quick-answer, class quizzes, etc.)
- **🧠 Teaching Snapshot**: automatically carries teaching scope, recent exams, pending grading and class weak points
- **📥 Structured Question Output**: appends a question block that can be imported into the bank in one click
- **📋 Teaching Data Sidebar**: Real-time display of student count, exam statistics, task submissions, classroom interactions, and other teaching overviews (automatically referenced by the assistant)
- **🎨 Visual Differentiation**: Teal-green assistant-style chat bubbles and avatar

> **Available to Teacher/Admin (switch at the top of the Smart Answer page)**

---

### Question Bank Management (Smart Question Bank)

AI-powered smart question management system supporting manual entry, AI generation and smart extraction across question types and multimedia:

- **🤖 One-Click AI Generation**: Automatically generate questions by subject, type, knowledge point, difficulty, and quantity
- **📤 Smart Extraction**: Supports pasting text or uploading Word / PDF / JSON; Word parses MathType equations to LaTeX and attaches figures per question, including tables, options and text boxes; PDFs are read page by page with formulas and layout preserved and in-page figures mapped to questions; long files run as background tasks
- **📄 Question bank export**: export the current filter or a hand-picked selection (across pages) to Word; paper / teacher / question-list layouts keep formulas, figures, answers and explanations as chosen
- **✍️ Manual Entry**: shares one form with editing — click the circle / checkbox to set the answer, option letters are generated automatically, true/false uses a switch, and "Save & Continue" supports batch entry
- **🎯 Direct question link**: from wrong-answer review, practice detail or class drill, click the question id to jump back to it; your own questions open editable, others open read-only, recycled ones switch to the recycle view
- **🧱 One door into the bank**: AI generation, smart extraction and every practice / quiz backfill share the same entry point — validate, dedup, one transaction, link knowledge points after commit; ungradeable questions are turned away at the door with a reason. One write path per question, so grading, duplicate checks and question selection agree from the source onward, and a future gate only has to be added in one place
- **📋 Supported Types**: built-in types (single choice, multiple choice, true/false, short answer, fill-in-the-blank, essay, subjective) cannot be edited or removed; custom types follow the enabled list and are protected while active questions exist
- **📐 Formula Support**: cross-subject rendering — maths and advanced maths, physics, and chemistry (chemical equations and reversible-reaction arrows included); AI-authored formulas are corrected before saving, bare symbols pick up their delimiters automatically, and standalone formulas in explanations render as blocks instead of monospace code
- **🖼️ Image System**:
  - Parameterisable figures (function graphs / charts / geometry) are rendered deterministically by the backend
  - Circuits, flowcharts and apparatus are drawn by AI and screened by the same gate
  - Formulas inside figures are typeset (sub/superscripts, fractions), matched in paper and practice exports
  - Off-canvas, degenerate, answer-leaking or raw-LaTeX figures are blocked before saving
  - Tongyi Wanxiang for realistic images, placeholder management and concurrent generation
  - Manual upload is the single entry (click / drag); legacy inline images are visible and deletable, and deleting one removes its text references
  - Uploaded images are straightened from EXIF and compressed; the figure manager supports manual rotation and refreshes the cache
- **📂 Question Bank Management**: filtering, search, edit, delete; sort by ID / difficulty / created; the list shows **subject** and **reference count** (how many exams or practices use it, visible before deleting; click the count to expand and jump to them); filters are written to the URL so refresh and sharing keep them; quality items in analytics (no explanation / no media / pending media) drill straight into the matching list; **multi-select bulk deletion** with the same rules as single delete (others' questions and ones in use are skipped with per-row reasons, 500 per call)
- **🏷️ Tag maintenance**: filter by tag status to see only untagged questions (one definition across list, analytics and the header badge); dedupe and AI tagging live in the **Maintenance** menu
- **🧹 Duplicate cleanup**: preview before executing; each group keeps the **most complete** copy (media / explanation / knowledge points first) and lists which IDs are kept or removed
- **🗑 Recycle bin**: soft-deleted questions can be **restored** to the bank from the recycle-bin view (media folders and knowledge-point links come back with them), or **deleted permanently** (a preview lists what will be removed together and what cannot be removed) — the backlog count on the view switch updates immediately after deletion
- **📐 Compact list & opening speed**: fixed table layout with a sticky header and measured column widths — the stem column takes the remaining space, server-side media thumbnails keep rows light, rows lose about 30% height; 20 rows per page by default (remembered), so the first screen and page changes stay light; expanded previews fill the available width
- **🔄 AI Image Generation**: Automatically generates images for subjective question SVG/image placeholders

> **Available to Admin and Teacher**

---

### Exam Publishing (Online Exam System)

Complete online exam management system:

- **🤖 AI Exam Creation**: build an editable exam template from subject + knowledge points, preview and tune it, then create and compose in one go; requirements can be AI-generated and missing questions can be AI-filled
- **⚙️ Create Configuration**: Title, subject, duration, total score, passing score, shuffle questions/options, attempt count, time range
- **📋 Paper Composition Methods**:
  - **Smart Selection**: Filter by question type/difficulty/knowledge point, AI-assisted
  - **Manual Selection**: Pick questions one by one from the question bank
- **📝 Question management**: add/remove/order/re-score only in draft; published and ended papers are locked; expanding a row previews the stem, options, answer and explanation in an adaptive dialog
- **📋 Exam Flow**: Publish → Students answer online (real-time countdown) → Auto-grading of objective questions → View results
- **🧲 List ordering**: newest first by default with new exams pinned to top; manual drag order takes priority; disabled while filters are active
- **📊 Score Statistics**: score / total / percentage / pass-fail / ranking; result roster supports grade / class filters with linked absent-list and status counts
- **📤 Data Export**: Export scores to Excel
- **🧑‍🏫 Paper review**: one-click start from the results page; auto selection + pick & order; per-question data / answer / explanation / teaching steps / variants; staged big screen + presenter view; class-scoped overview with AI overall analysis and Word export
- **🛡️ Classroom Guard**: optional question copy protection and personal answer-page watermark (off by default, two independent switches in System Configuration)
- **🔔 Notifications**: Auto-notify on publish/cancel/modify/early termination

> **Admin/Teacher can create and manage; Student can take published exams**

---

### Smart Paper Generation & Word Export

Step-by-step guided paper generation wizard supporting smart selection and professional document export:

- **📋 Configuration Wizard**: Question type and quantity configuration, difficulty distribution, knowledge point range filtering
- **🧾 Template carry-in**: templates generated by AI exam creation load directly into the wizard, with type quotas, difficulty and knowledge points still editable
- **📊 Bank relevance**: the preview shows how many questions match the knowledge points directly and how many are same-subject fallbacks
- **🤖 AI Smart Selection**: Intelligent matching by knowledge point
- **🔌 Gap filling**: off by default so a shortfall is only reported; tick it and AI generates and stores exactly the missing questions
- **📊 Rule-Based Selection**: Random extraction by difficulty proportion
- **📊 Paper Composition Statistics Panel**: Real-time question type/difficulty distribution, total score, supports manual question removal
- **📄 Word Export** (three documents; body/heading fonts follow System Configuration):
  - **Exam Paper**: For students, with answer lines
  - **Answer Key**: Red-annotated answers + blue explanations
  - **Answer Sheet**: Standard answer sheet format
- **🧷 Export without stalling the site**: oversized or deeply nested formula stems are cleaned in linear time and all three documents render off the main thread, so other users keep working during a batch export
- **📐 LaTeX Formula Rendering**: Embedded as native Word formulas (OMML), editable in place; Chinese, equation systems and piecewise functions supported; degrades to matplotlib images / Unicode text when optional deps are missing
- **🛡️ Export resilience**: missing optional dependencies degrade instead of blocking; failures return readable messages
- **🖼️ Built-in SVG figure renderer (resvg)**: figures are rasterised to PNG for Word with faithful Chinese labels and gradients; installed with the pip dependencies, no system graphics library required
- **📦 Question Type Ordering**: Multiple-choice → Multi-select → True/False → Fill-in-the-blank → Short answer → Essay → Subjective

> **Available to Admin and Teacher**

---

### AI Teaching Resource Recommendations

Intelligently recommends teaching resources based on knowledge point content:

- **🔍 Smart Analysis**: AI analyzes knowledge point content and automatically recommends related resources
- **📋 Recommendation Types**: HTML courseware, exam papers, classroom discussions, class quizzes, tasks
- **🔗 One-Click Binding**: Recommended resources can be directly bound to knowledge points
- **📄 AI-Generated Courseware**: AI can automatically generate complete HTML courseware based on knowledge points

> **Available to Admin and Teacher**

---

### AI Podcast (Two-Host Dialogue)

One click turns a knowledge point into an HTML podcast page you can actually listen to:

- **🎧 Two-host dialogue**: a host (male voice by default) and a guest (female voice by default); both voices are configurable in System Settings, and when left empty the backend picks one male and one female voice for the current speech model
- **🎚 Pick a duration**: 3 / 4 / 5 minutes, 3 by default; the script length is budgeted per tier (about 250 characters per minute for dialogue)
- **🧠 Two ways to pick a topic**: let AI suggest a batch of topics for the knowledge point (rerollable), or type your own
- **📄 The model writes the script, the backend renders the page**: speech is synthesised per segment, played in order, the transcript highlights the current line, and clicking a line jumps there
- **⏱ Duration is computed, not guessed**: seconds come from the audio byte size, anything past the limit is truncated and labelled on the page
- **🎨 Four themes**: Midnight / Light / Sepia / Ocean — choose one when generating, and readers can switch on the page (top-right)
- **♻️ Saves compute**: identical lines are reused across podcasts (content-addressed cache), and a knowledge point someone else already generated is reused read-only
- **📎 Born as a resource**: the generated page lands in "My Resources"; bind it to a knowledge point and students can open and listen (phone browsers work too)
- **🔒 Shares the master switch with roll-call voice**: turning speech synthesis off in System Settings disables AI Podcast as well (zero billing)

> **Available to Admin and Teacher (the admin must enable speech synthesis first)**

---

### AI Lesson Cast (Paginated Slides + Per-Sentence Voice)

Turns one knowledge point into a micro-lesson you can **watch and hear**: slides advance page by page, the voice plays sentence by sentence, the subtitle follows. **No video file is produced**, so fixing one line re-records only that line.

- 🎬 **The page turns when the sentence ends**: one sentence is one audio clip, and the page waits for it to finish — no cutting a sentence in half; the current subtitle highlights, the previous one fades
- 🎙️ **Two narration styles**: two-host dialogue for self-study (question and answer keep the pace), single narrator for classroom projection (does not talk over the teacher); both versions can coexist for the same topic and are picked by context
- 📐 **Formulas and diagrams on demand**: a main formula, a sequence of steps, a numeric comparison or a classification gets a formula page or a flow / bar / tree diagram; narrative pages stay clean, at most two diagrams per cast
- 🖥️ **Classroom presentation**: full-screen mode with space to pause, arrow keys to turn pages and digit keys to jump; the **presenter view** puts the next slide, the script and the clock on the teacher's own screen
- 🎨 **Four slide themes**: clean white / warm sand / ink / pale green — Ink is for dim classrooms; a theme only affects the slide, never the rest of the app
- ⏱ **Three durations**: 3 / 4 / 5 minutes (same as the podcast), 5 by default; over-length is trimmed by whole pages, never mid-page
- ✏️ **Editable outline, single-page re-record**: rewrite lines, switch speaker, reorder or delete pages; changing one page re-synthesises only that page
- 💾 **Resume where you left off**: reopen and continue from the exact page and sentence; finishing 80% of the pages marks the topic as studied
- 🔒 **Shares the TTS master switch with the podcast**: generation stops when the switch is off, but **already generated casts keep playing**, so students are not cut off mid-course

> **Admins and teachers can generate; students can watch (requires the TTS master switch to be on)**

---

### AI-Generated HTML Resources

Generate web-based teaching resources with AI right inside Web Management:

- **📄 5 Resource Types**:
  - 🎬 **Animation Explanation**: 3D parallax, particle animations, etc. to vividly explain knowledge
  - ✍️ **Interactive Quiz**: card-based answering with instant feedback; picking calls the roll-call API, so it shares the weights and shows up in Pick records; grades, classes and students load live for the signed-in account, with sample classes only as an offline fallback
  - 📝 **Chapter Exercise**: Structured exercises with question number navigation and submit button
  - 🧪 **Lab Interaction**: algorithm visualisation, math/physics/chemistry experiments, AI interactive simulation; the render mode can be a 2D canvas or a **3D interactive scene**
  - 🧊 **3D interactive scenes**: 15 scene archetypes grouped by subject family (numbers & shapes / matter & life / Earth & space / information & computing / engineering & making / humanities & space / general); drag to rotate, wheel to zoom, live parameter sliders, teaching steps that move the camera; the renderer is bundled and works offline, and machines without 3D support fall back to a readable view
  - 🎨 **Custom HTML**: Freely input topics, generate any HTML as needed
- **🎭 Theme Selection**: Multiple preset themes for each type
  - Animation 17, Quiz 20, Exercise 10, Lab 12, 3D scene 4 (bright by default, so it stays legible on projectors)
- **📚 Question Bank + AI Mixed Questioning**: Automatically matches questions from the question bank, AI supplements; the number of questions can be set before generating shortfalls
- **💾 AI New Questions Auto-Added**: AI-generated questions are automatically saved to the question bank
- **🔗 Subject/Grade Smart Association**: Fetches corresponding question bank based on subject and grade

#### Lab Interaction Resource Details

Covers **9 Subject Categories**:

- 🔬 **Algorithms & Programming**: Sorting/search visualization, data structures, compiler principles
- 📐 **Mathematics**: Function curve parameter tuning, geometric proofs, probability & statistics, calculus
- ⚡ **Physics**: Mechanics simulation, circuit simulation, optical experiments, thermodynamics cycles
- 🧪 **Chemistry**: Molecular structures, chemical reactions, periodic table, titration experiments
- 🧬 **Biology**: Cell structure, DNA replication, ecosystems, genetic hybridization
- 🌍 **Geography & Astronomy**: Map projections, climate simulation, solar system model, plate tectonics
- 🏛️ **Humanities & Society**: Historical timelines, economic models, grammar analysis, color matching experiments
- 🤖 **Artificial Intelligence**: CNN visualization, image classification, Transformer attention mechanism
- 🎯 **General Interaction**: Drag-and-drop clicks, chart linking, custom simulation

**Multi-file subdirectory structure** (for complex resources)

**Image Enhancement**: AI automatically plans and generates SVG educational diagrams + Tongyi Wanxiang realistic images

> **Available to Admin and Teacher**

---

### Web Resources (Browse and Share)

Pages (HTML) that open, run and share inside the platform — the same files as Web Management, seen from the usage side.

- **👁️ Card browsing**: thumbnail + name, grouped, with an "All pages" default
- **🔍 Search and filter**: by name; the content-type dropdown and group counts follow one rule
- **🔗 Sharing**:
  - **Admin sharing**: "Everyone", "Specific Teacher", "Specific Grade/Class"
  - **Teacher sharing**: "Admin and Teachers" + "Own Classes"
- **🗂️ Unified browser**: students' Shared Pages, teachers' Shared With Me and students' Shared Files share one browsing UI (unseen / time / type / course / sharer / audience facets + grid & list views + remembered preferences)
- **🔗 Direct positioning**: opening a task-list or share notification lands straight on the right tab
- **👁️ View tracking**: automatically records student viewing behavior
- **🖥️ Preview window**: edge-to-edge / drag / resize / fullscreen with remembered size & position; content-origin isolation, offline instant load; PDFs read in-app, images / audio / video / text render natively

> **Available to all logged-in users; students can only view shared pages**

---

### Web Management (Upload and Organize)

The maintenance side of the same pages: upload, AI generation, organizing and cleanup.

- 🤖 **AI page generation**: animation, interactive quiz, chapter practice, lab interaction, custom page (2D / 3D)
- 📤 **Upload**: straight from the header — web files, web folders, new folder, or into a chosen directory, with progress and per-file limit hints
- 🗂 **Directory tree**: newest first with folders at the end; content-type marks, bulk delete, in-app preview
- 🗑 **Delete and restore**: deletions go to the shared recycle bin first, recoverable for 30 days; permanent delete happens in the bin
- 📁 Each teacher has an independent directory; documents, videos, audio and images belong in Files

> **Available to Admin and Teacher**

---

### Files

Upload, download and share documents, videos, audio and images (web pages live under Web Management):

- 📤 Upload (from the header, target subdirectory, per-file progress) / 📥 Download / 🗑️ Delete (goes to the recycle bin, recoverable within 30 days)
- 🔃 List sorted by modified time, newest first
- 📊 Storage quota (per-user cap, admins unlimited; adjust it in System Configuration → File center storage)
- 📁 Subdirectory support
- 🔗 Directory sharing (the whole directory inherits permissions; recipients see it as a folder entry showing how many files it holds and its total size)
- 🗂️ Unified resource browser: shares the category sidebar / stats strip / grid & list views / search, sort, pagination and remembered preferences with Shared Resources
- 👁️ Students can view shared files, with unseen/seen state and view counts tracked (first view awards 1 point)

- 👁️ In-app preview: open PDFs, images, audio, video and text in place; Office and archives prompt to download
- 🛡️ Executable documents (HTML / SVG / XML): download-only, never rendered in-page; links carry no session token

> **Available to Admin and Teacher; Students can view shared files**

---

<a id="ch-learn"></a>

### Local Library (Standalone Knowledge Base)

A knowledge-base module fully independent from Files / Web Management, used by AI retrieval and citations.

- Upload and organise: md / txt / docx / pdf; one-level folders (Exams / Textbooks / Lesson plans…); batch move / re-index / remove; 30-day trash
- Retrieval: SQLite FTS keywords + Chroma vectors (cloud or local models) with source citations; search test with adjustable recall and click-through to the source document
- Audit: per-document action records (upload / move / re-index / replace…) with the operator
- Position in the chain: cloud Bailian KB → local library → direct LLM
- Backup: originals and index are part of full backups; vectors can be rebuilt from the originals
- Visible state: the shared status chips show which chain and model are active
- **🤖 AI summary & tags**: generate a 150–250 character summary and 3–6 tags from document chunks; teachers review and save; originals and retrieval index are untouched

## Learning and Practice

The student side: watching AI lesson casts, knowledge Q&A, the AI companion, syllabus and targeted practice, wrong-answer review, wider reading and hands-on coding.

### AI Chat (Knowledge Q&A)

Core intelligent Q&A interface based on SSE streaming, providing a smooth AI conversation experience:

- **⚡ Streaming Dialogue**: AI outputs responses word by word in real time for instant feedback
- **📎 Attachments**: images and documents (PDF/Word/Excel/PPT/TXT/MD, etc.) can be mixed; re-selecting appends, same names replace, and the per-message limit is configurable; images are straightened from EXIF and compressed on upload, oversized uploads fail with a clear message, and the preview supports manual rotation; after sending they are archived with the conversation, so history still shows the original image and keeps the file downloadable
- **👁️ Image Understanding**: The chat model reads images first (faster and cheaper); solving-type content (question text / formulas / handwriting) switches to the vision model automatically
- **🖼️ Multimodal Dialogue**: The chat model must accept image input, so images and text can be sent together without a summary pass first
- **📄 File Summary Enhancement**: Automatically summarizes uploaded documents to enhance AI dialogue context
- **🔍 RAG Knowledge Enhancement**: Retrieves relevant knowledge from question bank and course syllabus to improve answer accuracy
- **🧭 Visible Wiring**: The page header shows the active model and knowledge-base path (teachers / admins only; hidden from students)
- **📜 Chat History**: A docked sidebar on desktop (pushes content aside); new chats show up right after saving, today / yesterday expand by default and years are separated; a single click only previews, never replaces the running chat; title and full-text search, rename and download included; previews render tables and formulas like the answer body
- **👁️ HTML Preview**: One-click preview of HTML code blocks in conversations
- **📋 Example Prompts**: Built-in multiple teaching scenario examples, one-click fill
- **🎭 Three Modes**: Smart Answer Mode / Companion Mode (Student) / Assistant Mode (Teacher/Admin)
- **🎤 Voice Input**: Supports microphone voice-to-text input
- **📷 Photo Upload**: Supports camera photo capture and direct upload

> **Available to all logged-in users**

---

### AI Companion (Student Exclusive)

An intelligent upgrade of AI dialogue, providing personalized learning companionship for students:

- **👤 Dedicated Learning Partner**: The AI companion knows the student's name, grade, learning progress, and weak knowledge points
- **🔄 Three Personality Modes**:
  - 🌟 **Encouraging**: Warm and enthusiastic, full of positive energy, uses encouraging language
  - 📐 **Rigorous**: Precise and detailed, focuses on analyzing "why it's wrong" and "how to fix it", draws inferences
  - 😄 **Humorous**: Witty and fun, appropriately uses memes and banter to make learning enjoyable
- **🧠 Long-Term Memory**: preferences / goals / difficulties settle across conversations and are remembered later
- **🛡 Safety Care**: sensitive signals get immediate comfort plus real help channels
- **📊 Learning Profile Sidebar**: Real-time display of title, points, weak knowledge points, exam trends, consecutive learning days
- **🔔 Proactive Push**: Morning greetings, exam result analysis, title upgrade congratulations, learning reminders
- **💾 Unified Chat History Management**: Shares the same chat history system as Smart Answer mode
- **⚙️ Custom Settings**: Customizable companion name, personality, toggle companion on/off, daily wake-up time
- **🎨 Visual Differentiation**: Purple companion-style chat bubbles and avatar

> **Available to students (switch at the top of the Smart Answer page)**

---

### Explore Canvas (AI-Powered Infinite Canvas)

A personal infinite canvas shared by teachers and students: ask, learn, explore and doodle freely. One brand with role-based presets — students open "My Question Pile / Doodle Desk / Exploration Notes", teachers open "Lesson Ideas / Asset Workshop / Self-Training".

- **🧭 Canvas wall, multi-page boards**: autosave, contiguous page numbers, page trash (30-day restore), one-click clear (archived first), tidy layout, search that jumps to the matching page
- **🖼️ Timeline and portfolio**: an automatic snapshot every 30 minutes with a wireframe thumbnail and one-click rewind; archived work shows up under "My portfolio" on the wall (view / download / jump back), and same-day repeats merge into one entry
- **💬 Floating AI companion**: chat with textbook citations, image generation (SVG-first), read-aloud, voice input, camera capture; sidebar / draggable pop-out / mobile drawer, with the toolbar stepping aside when popped out
- **🖍️ Circle-to-ask**: draw a pen circle around anything and its text fills the input; only the circled area is sent as context — no retyping
- **🃏 Ask-cards**: answers settle onto the canvas with follow-up / read-aloud / copy / locate, and exports keep every word
- **🌌 Structured layout**: mind maps and star maps spread out straight onto the canvas; circle any part to keep asking
- **🤝 Student-granted shares**: one click creates a read-only snapshot for the student's own teachers; teachers preview thumbnails, hover for a larger view, search and page through; shares auto-expire and students can revoke them anytime
- **📐 Template library**: 3 built-in starter pages (question wall / inquiry notes / lesson board) work out of the box; teachers can also publish their own so anyone copies one into a new canvas with a single click
- **🎖️ Soft points + strong honors**: first question, deep-dive chains and archiving earn explore points, plus 5 badges; never graded, never ranked, badges stay on the student's own profile, and the hall of glory follows its existing rule (automatic cards once the points threshold is met, no review)
- **🔒 Safety rails**: daily chat / image / read-aloud quotas are configurable and admins are unlimited but still metered. Expressions of self-harm, suicide, harm to others or deep despair — in the question, the circled material or the last few turns — switch to a fixed care script with the 12355 hotline and raise a zero-raw-text alert to administrators (student identity and counts only); risks the model infers from tone are flagged too. The ledger stores only a hash of the question, never the text, and teaching questions such as "suicide rates" are not blocked.
- **🗂️ Asset ledger**: uploads, generated images and recordings are all registered; references renew lifetime, orphans move to the trash automatically (daily job, no manual trigger) and can be restored; admins see capacity, trash and daily manifests under System Configuration → Explore Canvas → Asset storage
- **📊 Usage stats**: folded into Activity Monitor with grade → class filters; behavior counts only, never question or canvas content

> **All users** (canvases are private by default; sharing requires the student's explicit grant)

---

### Course Exercises (Knowledge Point Practice)

AI-powered practice system based on course syllabus knowledge points:

- **🤖 AI Auto-Generated Questions**: Teachers generate 10 multiple-choice questions per knowledge point with one click
  - AI intelligently searches and merges matching questions from the question bank
  - Gaps are filled by AI-generated new questions
  - New questions are automatically added to the question bank
- **✍️ Student Online Answers**: Click on knowledge points in the course learning page to practice directly
- **🏆 Auto Points Reward**:
  - Participation base: 2 points
  - Excellent (≥90%): +15 points
  - Good (≥75%): +10 points
  - Pass (≥60%): +5 points
- **📊 Data Display**: Dashboard shows completion count and average accuracy rate
- **📋 Growth Portfolio Integration**: Personal portfolio page integrates practice details

> **Admin/Teacher can create questions; Student can participate in exercises**

---

### Targeted Practice (AI-Directed Questioning)

Teachers generate targeted practice questions from wrong answer books or knowledge points and push them to classes or specific students:

- **🤖 AI question generation · question mix**: generate from wrong-answer books or knowledge points; choose the 3:1 single-choice / true-false preset or a free mix, with per-type bank recall / AI fill
- **🧩 Bank picking**: search by subject / knowledge point, nothing loaded by default; select across pages, expand to see all options, formulas and figures, with answers/explanations hidden by default; question numbers match bank IDs
- **📤 Targeted Push**: Push to class or specific students
- **🧲 List ordering**: newest first by default with new practice pinned to top; manual drag order takes priority; disabled while filters are active
- **✍️ Student Answering**: Online answering, supports multiple-choice and short-answer questions
- **🤖 AI Auto-Grading**: Short-answer questions are automatically graded
- **⚡ Async Question Generation**: Non-blocking, supports background generation
- **📊 Practice Records**: history and performance statistics; result roster supports grade / class filters
- **📄 AI Analysis Export**: save the analysis as Word with a completion overview and per-question accuracy
- **🧑‍🏫 Paper review**: one-click start from practice details; pick & order, staged big screen and presenter view, Word export
- **🛡️ Classroom Guard**: question copy protection and personal watermark on answer pages (configurable, off by default)

> **Admin/Teacher can create questions; Student can participate**

---

### Wrong Answer Review

Automatically collects student wrong answers for AI-assisted review:

- **📋 Wrong Answer Collection**: Grouped by exam for display
- **✅ Mark as Mastered**: Each wrong question can be marked mastered (and undone), with To review / Mastered / All filtering actually in sync
- **📐 Multimedia Display**: Supports LaTeX formulas and image display
- **🤖 AI Review Plan**: One-click generation of personalized review reports (wrong answer analysis, knowledge point review suggestions, targeted practice questions)
- **👁️ Three-Level Linked Viewing (Teacher)**: Filter by grade → class → student
- **📊 Wrong Answer Statistics**: Wrong answer count and accuracy rate by subject

> **Student views their own; Teacher/Admin can view all students in a class**

---

### Daily Picks & Trending News

Dual knowledge expansion modules, allowing students to easily broaden their horizons beyond regular study:

- **📖 Daily Picks**: AI fun knowledge card pool; each person randomly draws 6 cards,
  7-day deduplication window, favorites, batch refresh that keeps the old cards on screen, read markers and a shareable poster. Smart knowledge pool replenishes on demand,
  no consumption when unused, browsing earns points and badges.
- **📰 Trending News**: RSS aggregation of mainstream news feeds (Chinanews, IT Home, etc.),
  AI on-demand summaries + subject association, supports the daily briefing (now for students too), a favorites tab, search, unread-only filtering and paginated browsing.
  2h cache lazy loading, 72h rolling cleanup, zero fetching when no one is accessing. The source list is WYSIWYG in System Configuration with one-click auto-discovery: failing feeds are circuit-broken and skipped, a total main outage falls back to the standby pool, and a full outage auto-probes candidates to keep publishing; dependable reserves are promoted to main automatically and demoted after 24h of failure. Every such event notifies administrators.

> **Available to all users**

---

### Programming Practice (Code Exercises)

Online programming practice and auto-grading system:

- **Teacher Side**:
  - Create programming problems (problem description, test cases, sample code)
  - AI code review
  - View submission statistics, student code and a grade / class-filtered submission roster
- **Student Side**:
  - Online coding (syntax highlighting, supports Python)
  - Run and debug (custom input)
  - Submit for grading
- **🤖 Auto-Grading Engine**:
  - AST static analysis + sandbox execution
  - Per-test case output comparison
  - Supports Python
  - Timeout control (10 seconds)
- **🔒 Security Sandbox**:
  - Dangerous module blacklist
  - Dangerous function interception
  - Temporary directory isolation

> 🔎 **Desktop edition note**: the desktop build bundles an isolated Python 3.11 runtime (standard library only, shipped with the installer), so Run and Submit for grading work out of the box; JavaScript needs Node.js on the host (both work in a source deployment).

> **Available to all logged-in users**

---

<a id="ch-practice"></a>

## Classroom Activities

The real-time tools that run a single 40-minute lesson: quizzes, polls, questions, drills, buzzer rounds, discussions, the whiteboard, roll call, quests and the assignment centre.

### Classroom Interaction Tools

#### Class Quiz

Classroom instant quiz system:

- ✏️ Visual editor creation (multiple-choice/multi-select/true-false)
- 🤖 One-click AI generation (specify topic/question type/quantity): the bank comes first, AI only fills the shortfall and those questions are saved back for reuse
- 📊 Auto-grading and result statistics; result roster supports grade / class filters
- 🧲 List ordering: newest first by default with new quizzes pinned to top; manual drag order takes priority; unified drag interaction
- 📐 Supports LaTeX formulas and images
- 📤 Data export (grades CSV)
- 📄 AI answer analysis exports to Word with per-question accuracy and wrong-option distribution
- 🧑‍🏫 Paper review: one-click start from the results page; pick & order, per-question cards, staged big screen + presenter view
- 🛡️ Classroom guard: question copy protection and personal watermark (configurable, off by default)

#### Classroom Voting

Classroom instant voting system:

- 📋 Single/multiple choice modes
- 🤖 AI auto-generates voting topics
- 📊 Real-time bar chart statistics
- 👥 Real-time participant count display

#### Question Management

Integrated student Q&A and teacher approval management:

- 🙋 **Student Questions**: Students initiate questions (supports anonymous)
- 🤖 **AI-Assisted Answering**: AI automatically generates suggested answers, teachers can modify before publishing
- 👨‍🏫 **Teacher Answering**: Teachers answer directly or approve student-provided answers
- ✅ **Approval Mechanism**: Teachers can mark student answers as "approved" or "not approved"
- 🔒 **Permission Control**: Only visible to students and teachers in the same class

> **Students can ask questions; Teachers can manage answers and approvals**

---

### Quick-Answer Competition

Real-time multiplayer online quick-answer competition system:

- **Teacher Side**:
  - Create competition rooms (set time limit, question count, subject)
  - Question sources: the bank comes first, AI generates the shortfall and stores it; built-in questions are a last resort when AI cannot deliver, and never repeat
  - Control the flow: reveal hold (0–15s) or fully teacher-paced, lock answers and reveal early, next question on demand
  - Live roster of who answered this round, add bank questions mid-session, minimum-players check
  - View real-time leaderboard
- **Student Side**:
  - Enter 6-digit room code to join
  - Timed answering on a server-side clock; late answers are rejected
  - Best streak tracked and shown
  - Real-time ranking
- **Scoring Rules**:
  - Speed scoring: starts at 100 and decays linearly with time spent (floor 10); tiered scoring optional
  - Wrong answers deduct (the total never goes negative); best streak shown
  - Reveal hold 0–15s; 0 = teacher-paced
- 📊 **Activity Review**: Leaderboard, per-question accuracy statistics

> **Admin/Teacher can create and manage; Students can participate**

---

### Group Discussion (AI Tutor)

AI tutor-assisted classroom group discussion system:

- **Create Discussion**:
  - Group modes: No grouping (free discussion area) / Auto-group / Random group
  - AI tutor roles: Observer / Guide / Active Participant / Debate Judge / **Composite Role (Smart Switching)**
  - AI intelligently generates discussion plans (supports Markdown format titles and descriptions)
- **Participate in Discussion**:
  - Students enter discussion room for real-time chat, can expand to view discussion topic descriptions
  - AI tutor automatically participates according to role
  - Real-time message push (WebSocket)
- **Discussion Management**:
  - 👁️ **Monitoring Panel**: Teachers view all group dynamics in real time
  - 🛡️ **Content Moderation**: Automatically detects inappropriate speech, deducts points for violations
  - ⏹️ **End Discussion**: AI automatically generates structured summary report
  - 📄 **Word Export**: AI summary can be exported as Word document
- 📊 **Summary Report**: Key viewpoints, AI evaluation, group scores

> **Admin/Teacher can create and manage; Students can participate in class discussions**

---

### Collaborative Whiteboard (AI Whiteboard Assistant)

Real-time collaborative whiteboard system based on TLDraw, with built-in AI whiteboard assistant sidebar:

> 🔑 **Licensing**: the tldraw engine needs a licence key, entered by the local admin under System settings → Credentials → Whiteboard licence key (installers ship none, and **leaving it empty is fine**). Empty keeps the board working and shows the tldraw badge; a valid key is verified for real and clears that badge, intranet HTTP included. **The watermark and licence enforcement must never be hidden** — that is a tldraw licence requirement.

- **Two Teaching Modes**:
  - 📺 **Presentation Mode**: Teacher displays, students view only
  - 🤝 **Interactive Mode**: Teacher authorizes students to operate
  - (Self-study mode is retired; use the Explore Canvas for personal work)
- **🔗 Room System**: Teacher creates rooms (supports class/course/temporary types), students enter 6-digit room code to join
- **👥 Real-Time Member Management**: Online member list showing currently online students
- **🎨 Whiteboard Tools**: Pen, shapes (rectangle/ellipse/diamond/arrow), text, sticky notes, images, laser pointer
- **📄 Multi-Page Support**: Supports multiple pages with thumbnail navigation
- **🤖 AI Whiteboard Assistant** (Teacher Exclusive):
  - 💬 **Streaming Dialogue**: AI combines whiteboard current content for contextual Q&A, supports vision-enhanced understanding
  - 🖼️ **Generate Diagrams**: Automatically generates teaching diagrams based on descriptions (SVG preferred)
  - 📝 **One-Click Boarding**: Automatically generates structured board content based on knowledge points
  - ✨ **Beautify Layout**: Rearranges messy whiteboard content into clear and beautiful board writing
  - 🏷️ **Smart Annotation**: Automatically analyzes selected content and provides annotation suggestions
  - 🌳 **Mind Map**: Automatically generates structured mind maps based on board content
  - 🌐 **Bilingual**: One-click conversion of board content to Chinese-English bilingual version
  - 💡 **Teaching Suggestions**: Recommends next teaching steps based on current whiteboard content
  - ❓ **Class Quiz Questions**: Automatically generates classroom practice questions based on board content
  - 🔍 **Solve Problems**: Identifies and analyzes problems from images on the whiteboard
  - 👁️ **Vision Understanding**: Switches to vision mode to understand whiteboard image content via multimodal model
  - 📄 **Export Summary**: AI generates structured classroom summary and exports as Word document

> **Admin/Teacher can create and manage; Students can participate**

---

### Attendance & Roll Call Management

Integrated smart roll call + attendance statistics management:

- **🎲 Weighted Random Roll Call**: dynamic weights, decay on pick, new round after 60% coverage — kept **per class, keyed by student ID**, shared with questioning, ladder and AI quiz pages
- **🧾 Pick records**: one cross-activity timeline with activity/class filters, per-activity stats, most-picked, Excel export and "new round"
- **🗣 Voice announcement**: the picked student's name is spoken aloud (polyphonic surnames and common name polyphones auto-corrected), enabled by the admin in System Settings
- **✅ Roll Call Records**: Mark correct/incorrect, view history and statistics
- **📊 Roll Call Statistics**: Per-person statistics on times called and accuracy rate
- **📝 Attendance Records**: Automatically records each login time, IP, browser information
- **📅 History Tracking**: Complete login history records
- **👁️ Permission Control**: Teachers view only their own class, Admin can view all
- **🤖 AI participation report**: summarise platform logins, pick records and roll-call results for a class and time window; regenerate and export to Word
- **🎥 Class Live**: roll-call picks and results can sync to the student read-only view

> **Available to Admin and Teacher**
>
> ℹ️ The report measures platform login/participation, not classroom attendance; it always says "not logged in / logged in less", never "absent".

---

### Class Ladder (Big Screen)

A **single-player ladder** for the projector — one session can run all lesson long:

- **🎯 15-level ladder**: level 1 worth 10 up to level 15 worth 50 (415 total), accumulating; levels 5 and 10 are safe levels (a wrong answer keeps what you have earned)
- **🎲 Questions**: a subject alone is enough (the knowledge point is optional or can be typed); the bank comes first with per-level difficulty, AI fills the gap and stores new questions
- **👤 Fair picking**: shares roll call's class weights; every pick lands in Pick records, with voice announcement
- **💡 Three lifelines** (one use each per run, discounts stack): 50:50 (×0.85), phone a friend (×0.70), ask the audience (×0.70)
- **🧮 Server-side judging**: the answer is never sent to the client; the student taps an option and the server judges and reveals it
- **🏆 Automatic rewards**: the run settles straight into classroom points (levels cleared) and leaves a record on the student's timeline
- **📊 Session board and settle screen**: a wrong answer or timeout triggers a full-screen result with the explanation; the board refreshes live and the next student starts a new run
- **🎨 7 big-screen skins**: defaults to the light "Cloud" theme; Sunrise / Mint (light) and Star / Cyber / Academy / Classic (dark) are also available
- **🔊 One sound switch**: covers both big-screen effects and the name announcement
- **⌨️ Keyboard friendly**: `Space` draw, `1-4` pick, `Enter` submit, `0` abandon (confirmed), `N` next level (manual mode)
- **🔄 Refresh-safe**: reopening the page resumes the session and the in-flight run with server-side timing; the timer pauses while lifeline votes are entered; safe-level fallback, per-session lifelines, per-level review and an end-of-session report
- **🖥 Built for the projector**: students never use their own devices
- **🗂 Activity records**: the History button on the top bar opens a modal listing every past session (filter / sort / paginate / enlarge) with the board and a per-level review; clear interrupted runs, delete a session or tick several for bulk delete (records only — awarded points stay); `Run #N` in the pick ledger jumps straight to that run
- **🎥 Class Live**: when enabled, students in the same class can watch the current level, question, timer and result read-only

> **Teachers and admins (limited to their own classes); points are awarded by levels cleared**

---

### Class Live (Student Read-Only)

A read-only live page for students — no answering and no teacher controls:

- **🎥 Activities**: class drill, class ladder, smart roll call, paper review (exam / practice / quiz)
- **🔄 Live mirror**: current question / options / media, student picks, judging, roll call and review reveal state
- **🔐 Read-only boundary**: same-class only; answers, explanations, data and variants stay hidden until the teacher reveals them; blank screen hides the question
- **⚙️ Teacher switch**: on by default with remembered choice · preview student view · goes offline on leave or disconnect
- **📱 Every screen**: watch directly on a student phone or tablet

> **Students: same-class read-only; teachers / admins: enable live sync and preview**

---

### Class Drill

A big-screen "draw a question → pick a student → answer" loop for warm-ups and in-class questioning, repeatable as long as you like:

- **🎲 Two ways to get questions**: pick a course knowledge point (searchable dropdown) or type one, then draw from the question bank; limited to single-choice and true/false
- **🤖 AI generation behind a switch**: when on, the bank still comes first and AI only fills the gap — **those questions are stored**, so next lesson the same knowledge point hits the bank directly; the admin can turn this feature's AI off in System Settings (zero AI cost while off)
- **👤 Fair picking**: shares the class weights of roll call and questioning, with voice announcement; "ask a helper" picks are logged too
- **✍️ Tap to answer**: the student taps an option; on submit the server judges it and reveals the answer and explanation
- **🏆 Instant scoring**: correct +5, wrong +2, skipped 0 — points go to the existing classroom points and show up in points management
- **♻️ Loop as long as you like**: picking a new student clears the previous choice and the revealed answer, so one lesson can keep going
- **⌨️ Keyboard friendly**: `Space` pick, `1-4` choose, `Enter` submit, `0` skip, `N` next
- **🖥 Built for the projector**: students never use their own devices; phones show a "use the desktop app" notice
- **🔎 Presentation view**: enlarge the question card to fill the screen with larger stem, options and explanation; adjust font size, switch to browser fullscreen, and keep every control and shortcut working
- **🎥 Class Live**: when enabled, students in the same class can watch the current question and pick/judge flow read-only

> **Teachers and admins (teachers limited to their own classes)**

---

### Lesson Checklist

Every lesson gets one checklist published by the teacher, so students no longer have to hunt for resources.

- **Stage-based organization**: add, rename and reorder intro / teach / practice / interact / discuss / summary / homework stages; authoring runs in a centered, responsive three-column modal; items can reference courseware, files, homework, practice, exams, discussions, lesson casts, quizzes, polls and whiteboards, or carry notes and external links
- **Four states**: draft (unpublished) → prepared (published, not started, invisible to students) → teaching → ended (ending archives automatically; students keep a 30-day make-up window)
- **Reopen**: keep last time's completion records and carry on, or choose "start fresh (reset)" to clear completion records, learning evidence and points before teaching; reset requires an explicit confirmation
- **Completion rules**: HTML / files are judged by active time, reading depth and media progress; notes need 15 seconds of dwell; external links and downloads need 15 seconds after opening; AI lecture / podcast keep the listen-through rule
- **AI checkpoints**: after reading, generate checkpoints; one-question flow with formulas and images; rated 待巩固 / 良好 / 优秀. Submit counts as complete by default; strict pass mode is optional
- **Authoring & audit**: multi-select items, batch move / require / delete, cross-stage drag; drag-order checklist cards; create / edit / publish / start actions are logged and viewable
- **AI assist & health check**: generate a flow (merge / replace, undoable), requirements, notes and intros; unmatched items become "resources to pick" and can be swapped inline; the pre-publish check blocks severe issues; resource availability is pre-checked before publish / start
- **Progress & rewards**: full-roster matrix, item completion rate calculated on the filtered students, filter by unfinished item, per-student evidence drawer, reminders and CSV export; classroom points when a checklist is fully completed
- **Reset & governance**: "Reset data" lives in the card's "⋯" menu and follows the same rules as other activities — clears progress / ticks / points while keeping structure and checkpoints; shows only "Finish and close" when there is nothing to reset
- **Student experience**: overview bar with completion, remaining items, estimated minutes and Continue; completion standard shown up front; collapsible stages (completed collapsed by default); sticky overview and two-line items on mobile
- **Student-view preview**: switch to the student view while authoring; read-only and it never reads any student data
- **Just-in-time prep**: knowledge-point tools generate AI courseware / practice into the current stage; recommendations reuse existing resources first to avoid duplicate generation

### Assignments (Chat / Files)

One entry, two submission types: **chat transcript** (work it out with the AI, hand in the conversation) and **files**
(Word / PDF / spreadsheets / slides / images). Deadlines, late handling, full score and grading policy now apply to
**both types**, and AI grading always runs as a background job.

- **Teacher side**:
  - Create: pick the submission type; set the deadline (tonight / tomorrow / this Sunday / next week presets), full score, attempt limit, late policy and grading policy; file assignments also set allowed types, file count/size and scoring dimensions
  - Auto grading: submissions enter a background queue, scores are visible when done, teacher-edited grades are skipped; large classes are batched with per-student fallback, and the queue recovers after restarts
  - Manual entries: "Grade pending" only covers ungraded / resubmitted work; "Force regrade" under ⋯ is for rubric or model changes; the grading console still supports per-student regrade
  - Grading basis: AI splits the requirements into 3-5 checkpoints, finds evidence per checkpoint and aligns dimension scores with the total; chat homework is graded in one call, file homework reads images with a vision model first then grades the whole class from one package - both with live progress and a failure list
  - Detail dialog: student rows collapsed by default, status tabs, pagination; score distribution scaled to this assignment's full score; grade -> class two-level filter
  - List: merged creator / scope, single-line dates, reset under ⋯, short requirement tooltip with ↗ to open the full text
  - Expected roster: computed from the activity scope, so students who have not submitted still appear; one-click reminders can be narrowed to a grade or a class
  - Review: edit scores and comments in place (the original AI score is kept); "Notify grades" sends the push and awards the grade bonus - safe to click again without double-awarding
  - Tools: similarity overview, re-extract, download all originals, export grade sheet, duplicate assignment, allow one more attempt
- **Student side**:
  - To-dos and the list show the deadline, attempts left (including extra ones granted by the teacher) and late tags
  - Chat homework: submit the current conversation in one click; file homework: drag and drop or use the camera - whether late submissions are accepted is set by the teacher
  - **Scores are visible as soon as grading finishes**: total, dimension scores, checkpoint results, comments and next steps; originals can be downloaded
  - Submission history is listed per batch, with the version currently in effect marked
- **📖 How to use**: step-by-step guidance for students and teachers next to the title　**🧮 Math rendering**: formulas in requirements and transcripts display correctly

> **Available to all users, differentiated by role**

### Knowledge Challenge

AI instant-question knowledge challenge:

- **🎯 Challenge Rules**: Three lives — timed answering (30s per question by default, server-side clock); a wrong or timed-out answer costs one life, losing all ends the run, answering every question wins it (15 by default; time limit / count / lives configurable). Explanations are only released after answering, a refresh can resume the run, and the run can be quit explicitly at any time
- **🤖 AI Questioning**: AI instantly generates encyclopedia questions (supports question bank mode)
- **💡 Three Power-Ups** (one use per game):
  - 🎯 **Remove One**: Eliminates one wrong option
  - 📞 **Call for Help**: AI gives a hint
  - 👥 **Crowd Wisdom**: AI simulates voting results
- **📊 Scoring Rules**: Tiered scoring (Q1: 10 pts → Q15: 50 pts), power-ups reduce score
- **🗂 Wrong-Answer Book**: missed questions are kept inside the quest domain (separate from the course wrong-book), paged review, auto-removed when answered right later
- **🏆 Achievement Badges**: Novice / Challenge Rookie / Challenge Adept / Challenge Master / Challenge Legend / Undefeated / 10-Streak (counter only grows on full completion)
- **📊 Teacher Management**: View student challenge records, manage challenge question bank, AI batch question generation
- **📋 Challenge History**: Statistics on total attempts, max correct count, total score

> **Students can participate; Teacher/Admin can manage question bank and view records**

---

<a id="ch-assess"></a>

## Analytics and Motivation

Behaviour becomes a learner profile, the profile feeds teaching, and points, titles and honours keep the loop positive.

### Paper Review (incl. My Reviews)

After an exam or practice, the review lesson joins the same data pipeline:

- **🚪 Three entry points**: one-click "Start review" on exam results, targeted-practice details and quiz results; gated by graded answers — no review until the class has graded papers, and a small sample (fewer than 5 graded, or under 20% of expected) is flagged as reference only; wrong-answer practice is excluded
- **🧭 Class and mode**: pick a class within your teaching scope (defaults to your own class or the paper's class); Quick review (3 questions by default · about 5 minutes) / Full review (8 questions by default · 20–40 minutes); an existing review can be resumed without overwriting taught marks, notes or scripts
- **🎯 Auto pick + pick & order**: questions are picked automatically by mistake value with a per-knowledge-point cap; add questions manually, move them up or down, star as "must teach", or restore the recommended set (scripts, AI suggestions and taught marks are kept); after grading, refresh stats and get prompted to add newly wrong questions
- **🖥 Staged big screen**: question stage plus side panel; data / answer / explanation / variant revealed step by step, variant answers revealed separately; font scaling, dark projector theme, full screen and blank screen; mark each question as taught and finish with a session overview (average score rate, pass rate, participants / graded, weak points, total time)
- **📺 Presenter view (second screen)**: a separate teacher-only window with answers, explanations and teacher notes, where scripts can be edited; shows an overlay and locks controls when the main screen disconnects; editing on the main screen warns that students can see it
- **🧾 AI review cards & export**: AI tips generated and cached from error causes (cause / teaching steps / follow-up / board notes); per-class AI overall analysis merged into the overview; teacher-version review script exported to Word (per-question data, answers, explanations, AI tips)
- **🗂 My Reviews**: one place for all review records — paging, filters (status / subject / grade / class / teacher / time window), search and sorting, card and list views; continue or enter a review; delete single or bulk (creator or admin only, irreversible)
- **🔧 Settings** (System configuration → Global · AI capability · AI output & parsing · class error-cause review): review master switch (hides entries and rejects creation when off), quick count, full count, per-knowledge-point cap, max questions for one AI review-card run
- **🎥 Class Live**: the review stage can sync to the student read-only view; answers, explanations, data and variants follow the teacher's reveal state

> **Available to teachers and admins**: teachers can only start reviews on activities they created, admins are unrestricted; only the creator or an admin can delete a review

---

### AI-Powered Learning Analytics

Utilizes AI for in-depth analysis of teaching data:

- **📊 Class Learning Report**:
  - Overall evaluation
  - Learning highlights
  - Weak area analysis
  - Teaching improvement suggestions
  - Supports Word export
- **📋 Exam Analysis Report**:
  - Score distribution statistics
  - Per-question accuracy analysis
  - Class comparison
  - Teaching improvement suggestions
- **📤 Data Export**: Supports Word export

> **Available to Teacher and Admin**

---

### Teaching Briefing

Summarises teaching data by week / month / year into a nine-section briefing with conclusions:

- **Nine sections**: overview, teaching activity, learning outcomes, participation, assignments, praise, student growth, weak areas, next steps; plus an attention-required student card (high / watch)
- **Metric rules**: minimum sample sizes, knowledge-point attribution, null vs zero kept distinct; charts and Word export share one source; the school-year basis (academic vs calendar) is global
- **Composition**: rule-based fallback; AI only writes narrative, checked against a number whitelist and skipped when AI is unavailable
- **Praise & growth**: 14 student + 8 class praise titles from a registry; platform titles/badges surface under student growth
- **Automation**: off by default (manual only); admins switch weekly/month/yearly generation on globally in System Settings → Teaching Briefing; checks every 30 minutes create only missing cycles, with optional in-app notice
- **Filtering**: admins can scope a briefing to one teacher, with grades/classes/subjects narrowed accordingly; paged, deletable history with viewing indicator and refresh
- **Delivery**: mobile is read-only — filters, card-style browsing and copy-to-share; generation stays on desktop

> **Available to Teacher and Admin**

---

### AI Classroom Summary

AI comprehensively analyzes classroom interaction data:

- **🤖 Smart Analysis**: AI analyzes class quizzes, votes, questions, and other interaction data
- **📋 Summary Report**: Overall situation, participation analysis, knowledge point mastery, teaching suggestions
- **📄 Word Export**: Supports Word document export
- **📊 Class Filtering**: Filter analysis scope by grade/class

> **Available to Teacher and Admin**

---

### Progress Details

Comprehensive analysis of course progress and learning progress:

- **📖 Course Progress**: View chapter/knowledge point completion status of all students by course, expand for details
- **📊 Learning Progress**: View comprehensive student statistics by class (course progress/completion rate/accuracy rate/consecutive learning days), supports filtering individual students
- **🔍 Permission Control**: Teachers see only their own classes, Admin sees all

> **Available to Teacher and Admin**

---

### Activity Monitoring (Teaching Supervision)

Teachers view completion status of various teaching activities:

- **📋 Activity Types**: Exams, smart practice, quick-answer competitions, tasks, class quizzes, code exercises, group discussions, votes, course exercises
- **👥 Completion Status**: Completed / Not completed student lists
- **📊 Score Overview**: Brief scores and statistics
- **🔍 Multi-Dimensional Filtering**: Filter by activity name, grade, class
- **📥 Data Export**
- **🤖 AI supervision brief**: summarise completion rates, risk activities and students with concentrated missing work for the current filter; regenerate and export to Word

> **Available to Teacher and Admin**

#### Activity Data Reset (clear participation, keep content)

All nine activity types (Exam, Smart Practice, Quick Quiz, Online Task, Class Quiz, Code Practice, Group Discussion, Quick Poll, Course Exercise) provide a "Reset" action:

- **🧹 What is cleared**: data produced by student participation (answers, submissions, votes, messages, group rosters and reports, AI grading results, resource views and learning progress) plus derived data (point ledger rows, activity notifications, wrong-question entries)
- **📦 What is kept**: the activity content itself — questions and options, paper structure and marks, code statements and test cases, discussion settings, room codes, task IDs. Deleted participation records cannot be recovered
- **🔎 Preview before delete**: a dry-run preview lists every data item and its row count; toggling an option recalculates immediately, so the numbers shown are exactly what will be deleted (same rules as execution)
- **🔁 Status rollback**: optionally return the activity to a re-joinable state (e.g. Exam Ended → Published, Quick Quiz Playing → Waiting) without touching content
- **⌨️ Second confirmation**: the activity name must be typed; the phrase is validated on the server, so calling the API directly cannot bypass it
- **📩 Student notice**: an acknowledgement can be pushed to affected students and is rendered in the reader's UI language (no leftover Chinese in English mode)
- **🧮 Points**: after revoking the activity's ledger rows, affected students' totals are recomputed immediately using the same rules as the daily reconciliation (no title upgrades)
- **🛡️ Permissions**: administrators can reset everything (resetting another user's activity is flagged as an override in the audit log); teachers may only reset activities they created — for course exercises this requires being both the resource owner and a teacher of that grade; students see no entry point and every endpoint rejects them
- **📝 Audit trail**: every reset writes a full audit record (operator and role, activity id/type/title, options, deleted rows per table, points revoked, students affected, students notified, timestamp)

> Every activity type shares the same reset flow (pick scope → preview → confirm → audit trail); new activity types get it for free.

---

### Resource View Tracking

Tracks student viewing of HTML and download resources:

- **📊 Statistics Overview**: Active student count, total views, viewed resource count
- **📋 Resource Details**: View count and viewing time per resource
- **👤 Student Details**: Resource viewing details per student
- **📚 Knowledge Point Binding**: View resource access by course knowledge point
- **🏆 Points Reward**: First viewing of shared resources automatically rewards 1 point
- **🤖 AI usage diagnosis**: generate a resource usage report for the selected period and course/knowledge point, listing cold resources, low-reach resources, stale resources and knowledge-point gaps; regenerate and export to Word

> **Available to Teacher and Admin**

---

### Data Export

Supports exporting various data to Excel/CSV:

- 📊 Exam score export
- 📊 Cross-activity score summary: filter scores and completion by grade/class/student/activity type/date, export multi-sheet Excel or CSV
- 📊 Roll call record export
- 📊 Classroom interaction data export
- 📊 Activity monitoring data export
- 📊 Resource view tracking export

> **Available to Teacher and Admin**

---

### Points Reward System (Auto Reward Engine)

The student "Point rules" dialog and the teacher "Points management" banner are rendered from the same table below,
delivered live by the backend and tunable in System settings — pages and rules can never drift apart.

- **Two kinds of points**: participation (awarded for taking part, regardless of correctness)
  + grade bonus (only activities with a standard answer)
- **Grade bonus scales with an activity weight**: "score rate" always means earned / full marks; for class ladder it is the ladder score rate, since that mode ends on the first wrong answer and earned-over-attempted would be ~1 by construction. Base tiers use the exam scale —
  Excellent +15 / Good +10 / Pass +5 (score rate ≥90% / ≥75% / ≥60%, one payout per tier per activity)

| Activity | Participation | Grade bonus (E / G / P) | Daily quota |
| --- | :---: | :---: | :---: |
| Exam | 3 | 15 / 10 / 5 | academic pool 80 |
| Class quiz | 2 | 9 / 6 / 3 | academic pool 80 |
| Synced / course practice | 2 | 9 / 6 / 3 | academic pool 80 |
| Task (incl. file submissions) | 3 | 9 / 6 / 3 | academic pool 80 |
| Code practice | 2 | 9 / 6 / 3 | academic pool 80 |
| Knowledge challenge | 1 | 6 / 4 / 2 (max 3 scoring runs/day) | dedicated quest pool 20 |
| Roll call | 1 | correct answer adds Good +4 | class pool 40 |
| In-class pick | 1 | correct answer adds Good +4 | class pool 40 |
| Class ladder | 2 | 6 / 4 / 2 (by **ladder score rate** = earned / 415) | class pool 40 |
| Classroom Q&A (approved answers add a quality bonus) | 2 | 6 / 4 / 2 | class pool 40 |
| Group discussion (joining + each message) | 2 | 6 / 4 / 2 | 10/day, inside class pool |
| Quick vote · Learning progress · Daily login | 2 / 2 / 1 | — | class pool 40 |
| Mistake fix | 1 | — | 5/day |
| Quick-answer competition | 2 | rank bonus: 1st +6 / 2nd +5 / 3rd +4 / 4th-5th +3 / 6th+ correct +1 | 3 scored rounds/day |
| AI chat (incl. companion) | 2 | — | 10/day |
| Explore canvas (first ask +1 · follow-up chain +2 · archive +3) | 1 | — | 8/day cap inside the fun pool |
| Resource / Daily picks / News browsing | 1 | — | 5 / 5 / 3 per day |

- **Three daily quota pools**: academic 80 / class participation 40 / light activities 30
  (all tunable in System settings, 0 = unlimited). Farming buzzers or chat can only fill
  its own pool and no longer swallows the grade bonus earned from a real exam
- **Deductions vs. spending are separate ledgers**: moderation failures are logged as "penalty",
  exchanging points (e.g. an extra AI portrait) as "spend"; the ledger colour-codes
  negatives, so "I spent points" no longer reads as "I was punished"
- **Teacher recognition channel**: teachers grant an Excellent / Good / Pass bonus
  for one specific question, discussion message or answer
- **🏅 12-level titles**: Novice → Foundation Apprentice → Diligent Newcomer → Knowledge Hunter
  → Problem-Solving Pro → Logic Rising Star → Academic Pioneer → Class Scholar
  → Innovation Leader → Omnipotent Prodigy → Legendary Master → Supreme Sage
  (thresholds 0 / 10 / 30 / 60 / 110 / 170 / 240 / 330 / 450 / 600 / 780 / 1000, calibrated to one active term)
- **📚 Subject titles**: level comes from questions answered per subject, then capped by accuracy
  (<60% tops out at "Apprentice", 60–75% at "Proficient"), levels only go up, stats refresh nightly
- **🎖️ Achievement badges**: including All-Rounder (8 different activity types), Punctual (3 exams
  submitted before the deadline), Monthly Persistence (20 study days in a month), the
  challenge / reading series, and five Explore Canvas badges (curiosity, question streak,
  star-map explorer, collector, doodle master) — locked badges show how much is still missing
- **⭐ Weekly stars**: students see their **own class** board with a denominator
  (rank N of M); grade-wide and school-wide boards stay on the teacher side
- **🏫 Class ranking**: total points (the teacher-side "combined score" also includes manual
  classroom marks — the two are deliberately different metrics)

> **Available to admins/teachers; students can view** rules, daily quotas, ledger, titles, subject titles and badges.

---

### Classroom Points (Class Management)

Classroom points incentive system:

- ⭐ Each teacher independently manages points
- 📊 Points leaderboard (ranking within class)
- 👥 Student management (add/deduct points)
- 💾 Data persisted to database
- 📤 Supports import/export

> **Admin/Teacher available; Student can view**

---

### Hall of Glory (Student Honor Showcase Wall)

Integrated student achievement display page, bringing together points, titles, badges, and other honors on one wall:

- **🎴 Card Display**: One honor card per student, showing title banner, points star rating, badge wall, subject titles
- **🎨 10 Gradient Theme Skins**: Golden Glory, Deep Sea Exploration, Forest Story, Cherry Blossoms, Aurora Dreamscape, Sunset Afterglow, Starry Voyage, Jade Porcelain Elegance, Flaming Fighting Spirit, Minimalist White
- **🔄 Theme Adaptation**: 12-level titles automatically map to themes, supports manual switching (🎨 palette button)
- **❤️ Like Interaction**: Card likes + particle animation effects, view count statistics
- **🔍 Multi-Dimensional Filtering**: Search by grade/class/name, supports multi-dimension sorting (points/title level/likes/views)
- **👨‍🏫 Teacher Management**: Permission control by teaching grade/class, supports batch generate/refresh/delete
- **🔄 Auto Sync**: Each generation automatically pulls latest points, title, and badge data
- **🤖 AI citation**: teachers can generate a citation for one card, review/edit and save it; shown on the card and detail view

> **All users can view; Teacher/Admin can manage**

---

### Student Growth Portfolio

Full-dimension learning data aggregation profile:

- **📋 Comprehensive Summary**: AI-generated personalized learning evaluation
- **📊 Five-Dimension Statistics**: Exams, points, roll call, tasks, conversations
- **📈 Score Trend Chart**: Score change trend across exams
- **🏆 Points Trend Chart**: Points accumulation curve
- **⏱️ Growth Timeline**: All learning activities displayed chronologically
- **📄 Word Learning Report Export**
- **👁️ Permission Control**: Students view themselves; Teacher/Admin can view any student
- **📊 Course Exercise Integration**: Exercise statistics and details

> **Available to all logged-in users**

---

### My Portrait

A personalised illustration (AI portrait) drawn with Tongyi Wanxiang from the learning data of the current period:

- **🤖 AI Image Generation**: Generates exclusive portraits based on user platform data (points, title, learning/teaching data)
- **🎭 15 Creative Styles**:
  🔮 Magic Academy | 💻 Cyber Scholar | 🖌️ Chinese Ink | 🚀 Space Explorer | 💥 Action Comics
  🧚 Fairy Tale Elf | ⚙️ Steampunk | 🎮 Pixel World | 🎭 Dunhuang Flying Apsaras | 🌌 Aurora Dreamscape
  🦸 Superhero | ⚔️ Temple Knight | 🦋 Cyber Elf | 🐚 Ocean Explorer | ⏳ Time Traveler
- **📝 Creative Messages**: Large model automatically generates stylized messages based on user data (martial arts, interstellar, classical, etc.)
- **👤 Role-Aware**: Automatically adjusts portrait identity and message tone based on Student/Teacher/Admin
- **🗓️ Configurable period**: one portrait per week by default, switchable to monthly in system configuration; the period decides both the free allowance and which slice of data the portrait is built from (this week / this month), so the name matches the content
- **📊 Data attribution**: identity comes from lifetime data (title, total points, streak) while performance comes from **this period** (points earned, activities, exams, new wrong answers, chats, resource views) — lifetime numbers are never described as "this week"
- **🖼️ Personal Gallery**: Historical portraits displayed chronologically, tagged with the period they cover
- **🌐 Sharing Gallery**:
  - School-wide gallery / Class gallery / Popular recommendations
  - Like interaction
  - Three privacy scopes: Public / Class-visible / Private
- **🔒 Image compliance**: stylised illustrations only — the image prompt carries no real name or gender and never aims at a photorealistic face (K12 context)
- **⏰ Generation Limit**: one free portrait per period, then points as configured; teachers/admins are free but capped per period
- **🩺 Generation health**: admins see the last 7 days' success rate, average duration and common failures; a failed image can be retried without spending allowance or points

> **Available to all logged-in users**

---

<a id="ch-manage"></a>

## System Management

Accounts, configuration, AI skills, notifications, upgrades and operations.

### User Management

Complete account management system:

- **📝 Register Users**: Supports three roles: Admin, Teacher, Student
- **✏️ Update Information**: Modify username, class, grade, name, gender, role, teaching subjects
- **🔑 Change Password**: All users can change their own password; Admin can reset others' passwords
- **🗑️ Delete Users**: Single or batch delete
- **📤 CSV Import**: Batch import users — thousands of rows in seconds; errors grouped by cause, chunked commits keep partial imports
- **🔍 Filter & Search**: Filter by role/grade/class, search by username/name
- **🏫 Teacher Assignment**: Set teacher's teaching grades, classes, and subjects
- **🧩 Class Management**: review per-class student counts, teacher assignments and cohort labels, clean up empty shell classes (Admin only)
- **📊 Batch Grade Promotion/Demotion**: moves class pairs together — scores, roll call, picking and teacher assignments; one run = one school-year step, missing classes created automatically; every run is logged and can be rolled back in one click (Admin only)
- **🎓 Graduation Archive by Class-of**: graduating students are archived automatically (login blocked, data kept), stamped with their class-of year, and can be filtered, exported or restored per cohort
- **🔒 Security Settings**: Security questions (forgot password self-service recovery)
- **🔐 Single Sign-On**: Token version control, remote login kickout

> **Admin and Teacher available; Student can only change password**

---

### System Announcements

Publish and manage system announcements:

- **📝 Publish Announcement**: Title, content, priority (Normal/Important/Emergency)
- **📌 Pin Function**: Pin important announcements to top
- **👥 Visibility Scope**: Limited by role (Student/Teacher/Admin), grade, class
- **📋 Announcement List**: Paginated display, sorted by priority
- **✏️ Edit/Delete**: Manage published announcements

> **All users can view; Admin and Teacher can publish**

---

### System Configuration

Centralized management of all system configuration parameters:

- **🏷️ Brand Info**: Platform version name, organization name
- **🔑 API Keys**: DashScope API Key (the input is marked `new-password`, so browsers and password managers no longer overwrite it with a saved login)
- **🧰 Save-time checks**: every field is validated before submitting; a missing required value is named and scrolled into view instead of the save silently doing nothing; when the page is newer than the backend (service not restarted after an upgrade) those fields are no longer reported as malformed — the page says the backend returned no value for them and how to fix it
- **🤖 Model Configuration**: API key, API address, default chat model, long-text model, vision model, multimodal switch (all chosen from dropdowns)
- **🖥️ AI Engines**: cloud / hybrid / local tiers (Ollama), live model list with auto-probe on entry, capability matrix notes
- **📊 Teaching Briefing**: weekly/month/yearly auto-generation (all off by default), in-app notice, school-year basis — a single global policy, no longer set per teacher
- **💬 AI Chat Settings**: Chat permission roles, daily request quota (switch plus limit), per-message attachment limit
- **⚙️ System Limits**: File size limit, token validity, online timeout, IP protection and login gates
- **🗂 Logs & Archives**: rotation mode (size / daily / daily + size fuse), archive retention days and count — takes effect on save
- **🛡️ Classroom Guard**: question copy protection and answer-page watermark (off by default; only the question block is affected)
- **🧪 AI Output & Parsing**: strict parsing, image extraction token budget, class error review question cap and accuracy threshold; the section is now split into six collapsible groups that start closed and show their current values in the header
- **💰 AI Output Budget**: output length limits consolidated in one place — a global ceiling plus a fallback for calls that set none; authoring scales with the question count (doubled when figures are included) and lesson plans, courseware, resource pages, grading, podcasts, casts, briefings and the companion are each configurable, taking effect on the next run
- **🔊 Speech Synthesis**: master switch, synthesis model (two generations), voice (grouped per model, follows the model switch), speech rate, volume, synthesis self-test; duration options plus length and page caps for both AI podcast and AI lesson cast live here too
- **📚 Subjects & Question Types**: the subject list and the question-type list; display order is dragged in the Curriculum centre, and removal is protected by references
- **🔔 Notifications**: Enabled notification types
- **📁 File Type Whitelist**: Image/document extensions
- **🎨 Image Generation**: toggle, model (dropdown, endpoint dispatched automatically), size (defaults to auto, options follow the model), per-question auto-image cap, image self-test
- **⚡ Knowledge Challenge**: Question mode (question bank/AI), seconds per question, questions per run, lives per run
- **📄 Document export fonts**: Chinese body/heading fonts for Word/Excel (Latin fonts auto-paired; CSV carries no font info; applies on re-export)

> **Admin only**

---

### Skill Management

Modular AI Skill Document System — each skill is defined via YAML + Markdown, automatically injected into AI calls by scene:

- **🧩 16 Pre-installed Skills**: 8 core + 8 domain-specific (historical skills without call sites are archived under `skills_archive/` and never loaded)
- **🎯 Scene Mapping Matrix**: tick which skills each scene injects; unwired scenes appear as regular rows with an inline reason (e.g. Learning Analytics: structure already carried by prompt templates)
- **⚡ Three-Stage Quality Enhancement**: Deep Analysis → Structured Output → Self-Review; structured-output pipelines (question authoring / grading) never receive skill injection
- **📋 Visual Management**: search, filter by type, pagination, toggle all on/off, usage stats (counted per actual injection)
- **🔍 Detail & Injection Preview**: view raw skill documents and the exact prompt segment each scene will inject (same source as the live pipeline)
- **🛡️ Safe Degradation**: skills silently skip on error, zero impact on existing features

> **Admin only**

---

### Notification Center

Real-time message notification system:

- 🔔 Top bar bell displays unread notification count in real time
- 📋 Notification list (All/Unread filter)
- ✅ Mark as read / Mark all as read
- 🗑️ Delete notifications
- 🔄 Auto-triggered scenarios:
  - Exam published/changed/ended
  - Resource sharing
  - Version update notifications
  - Submission grading completed
- ⚙️ Notification types can be enabled/disabled in System Configuration
- **🤖 AI summary**: summarise the last 7/30 days into "today / worth knowing / ignorable"; read-only and does not change read state

> **Available to all logged-in users**

---

### Online Upgrade System (Version Management)

Git-based online incremental upgrade system:

- **🔍 Check for updates**: compares against the latest GitHub version automatically
- **📥 Incremental upgrade**: runs git fetch → git reset → database migration → pip install → restart
- **📊 Progress visualization**: live progress bar and log output
- **⏪ One-click rollback**: rolls back automatically on failure, manual rollback also available
- **📋 Upgrade history**: every upgrade recorded (time, version, changed files)
- **🔧 Environment diagnostics**: checks Git installation, .git directory, remote config and network connectivity
- **🤖 Background auto-check**: polls every 6 hours and notifies admins of new versions
- **🔒 File lock**: prevents concurrent upgrades across IIS workers

> **Admin only**

---

### About System

| Feature | Description |
| --- | --- |
| ❓ **About** | Opens the documentation |

---

### Other System Services

| Feature | Description |
| --- | --- |
| 🔑 **Change password** | Every user can change their own password |
| 🔐 **Forgot password** | Self-service recovery through security questions |
| 🗑️ **Temp file cleanup** | Temporary uploads older than 24 hours are removed automatically |
| 🎨 **Multiple themes** | Top-bar switcher: Classic Blue / Forest Green / Sunset Orange / Starry Night / Lavender; the choice is stored locally and also available on the login page |

---

## Changelog

Current version **9.5.0**. Merged into an outline by feature; per-commit detail lives in git history. Everything up to v9.4.0 is merged into one section below.

### v9.5.0

- 📊 **Result rosters**: grade / class filters across exam, practice, quiz and code-practice results · absent lists and status counts follow the scope
- 🔒 **Paper lock**: exam questions are editable only in draft · published and ended papers are locked
- ↕️ **List ordering**: newest first by default · new items pinned to top · manual drag order takes priority · unified quiz drag interaction
- 🎪 **Class ladder**: activity records · History modal · board and per-level review · clear interrupted runs · delete / bulk delete · jump from the pick ledger
- 🧑‍🏫 **Paper review**: one-click start from exam / practice / quiz results · auto selection · pick & order and must-teach · staged big screen · presenter view · AI review cards and Word export
- 🗂 **My reviews**: all review records in one place · filters / search / sorting · card / list views · single and bulk delete · five review settings
- 🎥 **Class Live**: class drill / class ladder / smart roll call / paper review sync to a read-only student view · same-class scope · on by default with remembered choice · automatic offline
- 🧭 **Kai guide**: catalog, guides, synonyms and regression cases for paper review, class ladder and Class Live
- 🧮 **Stats and refresh**: unified multiple-choice / true-false handling · unanswered counts toward review value · refresh after grading with new-question prompts
- 🗣 **Roll-call speech**: more polyphonic surnames and name readings
- 💻 **Desktop and export**: bundled Python runtime for code practice · Word export renders SVG in-house and restores native equations
- 📚 **Scope and docs**: 56 feature areas · 100+ feature entries (same inventory as the Kai catalog)

### v7.x-v9.4.0

> Merged updates from v7.x through v9.4.0 (grouped by feature).

- 🧱 **Platform foundation**: multi-stage / multi-subject configuration, roles and teaching scopes, three deployment modes, incremental upgrades, grade promotion and graduation archive
- 🏠 **Home and to-dos**: dual-layout dashboard, student to-dos, Kai global guide
- 📁 **Resources and files**: three-tab resource management, recycle bin, file centre, in-app preview, figure paste / rotate / compress
- 🧾 **Question bank / exams / assignments**: generation / extraction / import / entry, smart paper composition, online exams, assignment auto-grading
- 🎓 **Learning and practice**: AI chat / companion, course and targeted practice, wrong-answer review, code practice, daily picks and news
- 🎪 **Classroom activities**: lesson checklist, quiz / voting / questions, drill presentation, quests, discussions, whiteboard, roll call
- 📊 **Analytics and motivation**: learning analytics, class summary, teaching briefing, activity monitoring, growth portfolio, points / titles / badges
- 🖥 **AI and engines**: lesson cast, podcast, HTML / 2D / 3D resources, TTS / ASR / image generation, knowledge retrieval, cloud / hybrid / local tiers
- 🛡 **Security and engineering**: authenticated downloads, session expiry, dependency upgrades, Word export hardening, hot-path indexes and test-suite cleanup

<a id="deployment"></a>

## Deployment Guide

### Method 1: One-Click Install · SmartKBS Desktop (no environment needed)

Don't want to install Python or Node.js? Use the desktop installer — double-click and go.

1. Download the latest installer: [SmartKBS latest release](https://github.com/youufis/SmartKBS/releases/latest) (redirects to the newest release)
   (file name looks like `SmartKBS-Setup-<version>.exe`, ~180 MB, **Windows x64 only**)
2. Run it: wizard (Simplified Chinese), pick your install folder, desktop and Start Menu shortcuts are created for you
3. Launch SmartKBS: the built-in backend starts on its own and the app window opens once the default port `8086` is ready (if it is taken, set the `SMARTKB_PORT` environment variable to another port — see the Port row below)
4. Local access at `http://127.0.0.1:8086`; students on the same LAN use `http://LAN-IP-of-this-machine:8086` (e.g. `http://192.168.1.100:8086`)
   (click "Allow access" on the first Windows Firewall prompt, or other devices can't reach it)
5. Sign in: a fresh install creates one administrator automatically — username `root`, password `root`

> 🔑 **Change that password right after the first sign-in** (System Management → Users & Permissions) and set a security question. `root / root` is a public default; leaving it in place is effectively no protection. Then create teacher and student accounts and fill in subjects and grades in System Configuration.


| Item | Notes |
| --- | --- |
| Runtime dependencies | None — no Python / Node.js needed (Electron shell + PyInstaller backend + Vite frontend) |
| Data location | `%APPDATA%\smartkbs-desktop\` (both databases, `system_config.json`, `root/`, `stu/`, `question_media/`, `LogFiles/`) — **survives uninstall and reinstall** |
| Upgrading | Use 「System Config → Version Management → Check Update」; when a newer build is found, install the new package over the old one (data is kept). The Git-style online incremental upgrade does not apply to the desktop edition. |
| Port | Defaults to `8086`. To use another port, set the `SMARTKB_PORT` environment variable and restart the desktop app (the source-deployed web backend reads the same variable). If the web edition already runs on this machine under IIS on the same port, stop it or pick a different one, or the desktop app won't start |
| Platforms | Only a Windows x64 installer is published today; macOS / Linux packaging is configured but not released |

### Method 2: Download Source Package (requires Python)

1. Download the latest source code ZIP from GitHub: [youufis/SmartKBS](https://github.com/youufis/SmartKBS)
2. Extract to server directory (e.g., `D:\SmartKBS`)
3. Install Python dependencies:

   ```bash
   pip install -r requirements.txt
   ```

4. Start the service:

   ```bash
   python backend/main.py
   ```

5. **Upgrading**: after signing in, open System Configuration → Version Management and click "Check for updates". When a new version appears, download the source ZIP and replace the folder as above (database, config and uploads stay in place). With Git installed, "convert to Git deployment and upgrade" turns the folder into a Git deployment so later upgrades are one click.

### Method 3: Git Clone Deployment (Recommended, Supports Online Upgrade)

```bash
git clone https://github.com/youufis/SmartKBS.git
cd SmartKBS
pip install -r requirements.txt
python backend/main.py
```

### Online Upgrade System (all three deployments)

| Deployment | How to upgrade |
| --- | --- |
| Desktop edition | In-app "Check for updates" → download the new installer and install it over the old one (data lives in `%APPDATA%\smartkbs-desktop` and is preserved); take a full-site backup under Backups first if you like |
| Source package | In-app "Check for updates" → download the new ZIP and replace the folder (database, config and uploads stay in place); with Git installed you can "convert to Git deployment" and get in-app incremental upgrades afterwards |
| Git clone | In-app "Check for updates" + "Incremental upgrade" run the whole pipeline: fetch → reset → database migration → pip incremental install → restart, rolling back automatically on failure |

The fully automated pipeline below applies to **Git clone deployments only**:

1. Sign in as admin → System Configuration → **Version Management**
2. Click "Check for updates" — the system compares against the latest GitHub version
3. Click "Incremental upgrade", which runs:

   ```text
   git fetch (pull only the diff) → git reset (sync files)
   → database migration → pip incremental install → restart
   ```

4. Failures roll back automatically, with live progress

> **💡** On the first "Incremental upgrade" the system runs `git init` + `git remote add` for you, so no manual setup is needed.

---

### PIP China Mirror Acceleration

```bash
pip install -r requirements.txt -i https://mirrors.aliyun.com/pypi/simple/
```

---

<a id="quickstart"></a>

## Quick Start

**Requirements**

- Python **3.11+** (3.11.9 is what development and packaging were tested on)
- Node.js only if you want to develop the frontend; the desktop edition bundles everything

### Step 1: start the backend

```bash
# Option 1: run directly
python backend/main.py

# Option 2: dev mode with auto-restart on backend changes (recommended)
python backend/dev_server.py

# Or plain Uvicorn (on Windows the background threads can stall --reload at "Reloading…")
python -m uvicorn backend.main:app --host 0.0.0.0 --port 8086 --reload --timeout-graceful-shutdown 3
```

The backend listens on `http://localhost:8086` by default (override with the `SMARTKB_PORT` environment variable or the `--port` flag; `python backend/main.py` reads the former) and serves the prebuilt frontend in `frontend/dist`, so no extra setup is needed.

### Step 2: start the frontend dev server (only when developing the frontend)

```bash
cd frontend
npm install
npm run dev
```

The dev server runs on `http://localhost:5173` and proxies API calls to the backend.

### Step 3: sign in as the default administrator

| Username | Password |
| --- | --- |
| `root` | `root` |

> 🔑 Change this password and set security questions immediately — never leave the default credentials in a real deployment.

### Step 4: configure the AI service

Open System Configuration and enter your DashScope API Key (plus the optional knowledge base and DeepSeek keys). The page lists candidate models and ships with connectivity self-tests, so you know right away whether a setting works.

With no AI service configured, the core flows — question bank, exams, roll call, resources, points — still work; AI entry points simply explain what is missing.

---

<a id="structure"></a>

## Project Structure

**Shipped with the source (tracked in the repository)**

```text
SmartKBS/
├── backend/                      # FastAPI backend
│   ├── main.py                   # entry: routers, static hosting
│   ├── config.py                 # global configuration constants
│   ├── database.py               # business DB smartkb.db + grade/class master data
│   ├── question_db.py            # question bank DB questions.db
│   ├── local_kb.py               # local library (SQLite FTS5 + vector search)
│   ├── auth.py                   # JWT · bcrypt · token-version SSO
│   ├── middleware.py             # auth middleware and role correction
│   ├── permission_service.py     # unified grade/class permissions
│   ├── rag.py                    # retrieval over question bank and syllabus
│   ├── bailian_kb.py             # Bailian knowledge-base search
│   ├── ai_budget.py              # one table for every AI output budget (max_tokens)
│   ├── ai_task_manager.py        # asynchronous AI jobs
│   ├── question_fill.py          # filling policy (bank first, AI fills the gap)
│   ├── question_select.py        # selection engine
│   ├── paper_compose.py          # paper composing and score balancing
│   ├── paper_generator.py        # Word paper generation (python-docx)
│   ├── reward_engine.py          # points reward engine
│   ├── title_system.py           # 12-level titles + achievement badges
│   ├── companion_*.py            # AI companion: memory / settings / proactive push
│   ├── code_grader.py            # automatic code grading
│   ├── code_runner.py            # sandboxed code execution
│   ├── whiteboard_ws.py          # whiteboard WebSocket manager
│   ├── ws_manager.py             # discussion WebSocket manager
│   ├── tts_service.py            # speech synthesis (roll-call voice)
│   ├── lesson_cast_service.py    # AI lesson cast: paginated script, per-sentence TTS, figures
│   ├── model_catalog.py          # model catalogue and capability limits
│   ├── skill_engine.py           # AI skill injection engine
│   ├── api/                      # 50 modules: business routers + AI invocation and image service
│   │   ├── ai_service.py         # unified AI invocation (three modes)
│   │   ├── image_gen_service.py  # Wanxiang image generation
│   │   └── *_router.py           # exams / bank / interaction / analytics / whiteboard …
│   ├── prompts/                  # prompt templates grouped by scene
│   ├── skills/                   # 16 skills: 8 core + 8 domain (*.skill.md)
│   ├── skills_archive/           # archived skills (no call sites; never loaded or injected, kept as design history)
│   ├── locales/                  # backend messages zh-CN / en
│   └── migrations/               # database migrations
├── frontend/                     # React + Vite + TypeScript frontend
│   ├── src/
│   │   ├── api/                  # API wrappers
│   │   ├── components/           # shared components
│   │   ├── pages/                # pages
│   │   ├── stores/               # Zustand state
│   │   ├── hooks/                # custom hooks
│   │   ├── types/                # type definitions
│   │   ├── i18n.ts               # language switch entry
│   │   └── styles/               # themes
│   └── dist/                     # prebuilt bundle served by the backend
├── requirements.txt              # Python dependencies
├── version.json                  # current version and changelog (read by the online upgrade)
├── LICENSE                       # AGPL-3.0
├── NOTICE.md                     # copyright, dual licensing, trademark
├── LICENSING.md                  # commercial licensing: who needs it, how to apply
├── CONTRIBUTING.md               # contribution guide and inbound licence grant
├── SECURITY.md                   # vulnerability reporting and hardening checklist
├── README.md · README.en.md      # Chinese and English docs
└── .markdownlint.json            # documentation rules
```

**Created at runtime, not shipped** (auto-created on first start; this is also what you back up)

| Directory / file | Contents |
| --- | --- |
| `backend/smartkb.db` | users, points, roll call, tasks, notifications and other business data |
| `backend/questions.db` | question bank and exam data |
| `backend/local_kb.db` | local library documents and FTS5 index |
| `kb_files/`, `kb_vectors/` | local library originals and vector cache |
| `backend/system_config.json` | runtime configuration (subjects, models, API keys) — kept out of the repository because it holds secrets |
| `root/`, `stu/` | admin and per-student data directories (chat history, teaching HTML, portraits) |
| `question_media/` | question figures, one directory per question id |
| `temp_uploads/` | temporary uploads, purged after 24 hours |
| `LogFiles/`, `backend/logs/` | logs |
| `db_backups/`, `.upgrade_backups/` | database backups and upgrade rollback snapshots |

> 🖥️ The desktop edition (Electron + PyInstaller) is a local build and its project folder is not distributed with the source; installers are published through GitHub Releases and keep data in `%APPDATA%\smartkbs-desktop\`.

---

<a id="storage"></a>

## Data Storage

| Data Type | Storage Location |
| --- | --- |
| Core business data (users/points/roll call/tasks/notifications, etc.) | `backend/smartkb.db` (SQLite) |
| Question bank and exam data | `backend/questions.db` (SQLite) |
| Local library documents and index | `backend/local_kb.db` (SQLite FTS5) + `kb_vectors/` |
| Chat history | `<user_dir>/ChatHistory/` organized by date |
| Teaching resources | `<user_dir>/html/` independent per account |
| System configuration | `backend/system_config.json` |
| User API Key | Environment variable `DASHSCOPE_API_KEY` / System Configuration |
| Question images | `question_media/` organized by question ID |
| Temporary upload files | `temp_uploads/` (auto-cleaned after 24 hours) |
| My portraits | `<user_dir>/portraits/` |
| Whiteboard snapshots | Database `whiteboard_pages` table |

---

> 💾 **Backup checklist** — to migrate or restore, keep `backend/smartkb.db`, `backend/questions.db`, `backend/local_kb.db`, `backend/system_config.json` and the `root/`, `stu/`, `question_media/`, `kb_files/`, `kb_vectors/` directories; for the desktop edition, back up the whole `%APPDATA%\smartkbs-desktop\` folder.

---

<a id="permissions"></a>

## Permissions Overview

| Page / Feature | Student | Teacher | Admin |
| --- | :---: | :---: | :---: |
| Dashboard | ✅ | ✅ | ✅ |
| AI Chat (Smart Answer Mode) | ✅ | ✅ | ✅ |
| AI Companion Mode | ✅ | ❌ | ❌ |
| Explore Canvas | ✅ | ✅ | ✅ |
| AI Teaching Assistant Mode | ❌ | ✅ | ✅ |
| Course Syllabus (Learning) | ✅ View/Practice | ✅ Manage | ✅ Manage |
| Course Progress Tracking | ❌ | ✅ Own Class | ✅ All |
| Question Bank Management | ❌ | ✅ | ✅ |
| Exam Center (Taking) | ✅ | ✅ Manage | ✅ Manage |
| Smart Paper Generation & Word Export | ❌ | ✅ | ✅ |
| Targeted Practice | ✅ Participate | ✅ Create | ✅ Create |
| Course Exercises | ✅ Practice | ✅ Create | ✅ Create |
| Daily Picks | ✅ | ✅ | ✅ |
| Trending News | ✅ | ✅ | ✅ |
| Assignments (chat / files) | ✅ Submit | ✅ Manage | ✅ Manage |
| To-Do Items | ✅ | ❌ | ❌ |
| Web Resources (browse & share) | ✅ | ✅ | ✅ |
| Web Management | ❌ | ✅ | ✅ |
| Resource Category Navigation | ✅ | ✅ | ✅ |
| File Center | ✅ Shared Files | ✅ | ✅ |
| Classroom Points | ✅ View | ✅ Own Class | ✅ All |
| Points Reward System | ✅ View | ✅ Own Class | ✅ All |
| Roll Call Management | ❌ | ✅ Own Class | ✅ All |
| Attendance Statistics | ❌ | ✅ Own Class | ✅ All |
| Class Drill | ❌ | ✅ Own Class | ✅ All |
| Class Ladder | ❌ | ✅ Own Class | ✅ All |
| Class Live | ✅ Same-class read-only | ✅ Own activities | ✅ All |
| Class Quiz | ✅ Answer | ✅ Create | ✅ Create |
| Classroom Voting | ✅ Vote | ✅ Create | ✅ Create |
| Question Management | ✅ Ask | ✅ Approve | ✅ Manage |
| Group Discussion | ✅ Participate | ✅ Manage | ✅ Manage |
| Quick-Answer Competition | ✅ Participate | ✅ Manage | ✅ Manage |
| Knowledge Challenge | ✅ Play | ✅ Manage | ✅ Manage |
| Code Practice | ✅ | ✅ | ✅ |
| Wrong Answer Review | ✅ Own | ✅ Whole Class | ✅ Whole Class |
| Learning Analytics | ❌ | ✅ Own Class | ✅ All |
| Paper review (incl. My Reviews) | ❌ | ✅ Activities they created | ✅ All |
| Progress Details | ❌ | ✅ Own Class | ✅ All |
| Growth Portfolio | ✅ Own | ✅ Whole Class | ✅ Whole Class |
| AI Classroom Summary | ❌ | ✅ | ✅ |
| My Portrait | ✅ | ✅ | ✅ |
| Collaborative Whiteboard | ✅ Participate | ✅ Create | ✅ Create |
| Activity Monitoring | ❌ | ✅ | ✅ |
| Activity Data Reset | ❌ | ✅ (own activities only) | ✅ (all activities) |
| Resource View Tracking | ❌ | ✅ | ✅ |
| AI Resource Recommendations | ❌ | ✅ | ✅ |
| AI-Generated HTML Resources | ❌ | ✅ | ✅ |
| AI Podcast (generate) | ❌ | ✅ | ✅ |
| AI Lesson Cast (generate) | ❌ | ✅ | ✅ |
| AI Lesson Cast (watch) | ✅ | ✅ | ✅ |
| Data Export | ❌ | ✅ | ✅ |
| User Management | Change Password Only | ✅ Partial | ✅ Full |
| System Announcements | ✅ View | ✅ Publish | ✅ Publish |
| Notification Center | ✅ | ✅ | ✅ |
| System Configuration | ❌ | ❌ | ✅ |
| Online Upgrade (Version Management) | ❌ | ❌ | ✅ |
| Multi-Theme System | ✅ | ✅ | ✅ |
| About System | ✅ | ✅ | ✅ |

---

<a id="tech-stack"></a>

## Tech Stack

| Layer | Technology |
| --- | --- |
| Backend | Python 3.11+ · FastAPI · Uvicorn |
| Frontend | React 19 · TypeScript · Vite 8 |
| UI library | Ant Design 6 |
| Charts | Recharts |
| Markdown and formulas | react-markdown · KaTeX |
| Code editor | Monaco Editor (code practice) |
| Whiteboard engine | tldraw 5 |
| State and routing | Zustand · React Router 7 |
| Internationalisation | i18next (whole UI switchable zh/en, messages on both sides) |
| Database | Three SQLite files (business + question bank + local library), no external database |
| Auth | JWT (bcrypt + PyJWT), token versioning for single sign-on |
| AI models | Qwen via DashScope · DeepSeek |
| AI invocation modes | cloud KB / local library / direct model, taken over by priority with step-down fallback |
| Image generation | Wanxiang (wanx2.1 / wanx2.2) |
| Speech synthesis | DashScope TTS (roll-call voice, optional) |
| Streaming and realtime | Server-Sent Events (AI streams) · WebSocket (whiteboard / discussions / buzzer) |
| Export | python-docx (Word) · openpyxl (Excel) |
| File preview | pdf.js 5 (PDF rendering) · native image / audio / video / text |
| Formula export | latex2mathml + mathml2omml → native Word OMML; degrades to matplotlib images / Unicode text |
| Code sandbox | AST static analysis + subprocess isolation |
| Desktop edition | Electron + PyInstaller + Vite bundle (Windows x64 installer only) |

---

<a id="license"></a>

## License

This project is released under the **AGPL-3.0**; the full text lives in [LICENSE](LICENSE).
Copyright, dual-licensing and trademark notes live in [NOTICE.md](NOTICE.md);
when a commercial licence is required and how to apply: [LICENSING.md](LICENSING.md); report vulnerabilities per [SECURITY.md](SECURITY.md).
The copyright belongs to **youufis (UNET)**. The real identity behind that handle is not disclosed in this
repository; it is bound by four cross-checks — the handle, the verified account holder at the trusted-timestamp
service, youufis@sina.com and the timestamp certificate serial — recorded in the out-of-repo Copyright Statement.

To deploy commercially **without open-sourcing** your changes (sale, integration or SaaS delivery outside your
own school), obtain a commercial licence from the copyright holder, who is not bound by the AGPL terms and may
grant both open-source and commercial licences.

- ✅ You may use, modify and distribute it freely, including deploying it inside a school;
- ⚠️ If you modify it and **offer it over a network**, you must publish your modified source under the same licence;
- ℹ️ Systems that only talk to SmartKBS through its API and are independent of it are not affected.
- 🔑 Under either licence: for production use the bundled tldraw component requires a License Key obtained **by the deploying party** under its own terms (empty keys work for development/testing, keeping tldraw badge); the OpenMAIC access code is likewise provisioned by the deployer. Full list: [THIRD-PARTY-NOTICES.md](THIRD-PARTY-NOTICES.md).

### Third-party components

| Component | Licence | Notes |
| --- | --- | --- |
| tldraw SDK 5.1.1 (collaborative whiteboard / exploration canvas) | [tldraw licence](https://github.com/tldraw/tldraw/blob/main/LICENSE.md) | **Not open source** — source available, commercially licensed. The licence key is entered by whoever deploys the app under System settings → Credentials (installers ship none, and **empty is fine**: the board works and shows the tldraw badge). The watermark and licence enforcement are kept intact (hiding them with CSS/JS is prohibited by the licence); the verbatim licence ships at `frontend/dist/THIRD-PARTY-NOTICES/tldraw-LICENSE.md`. **This component is not covered by AGPL-3.0 — its own terms prevail.** |
| OpenMAIC (interactive-classroom engine plugin) | [THU-MAIC/OpenMAIC](https://github.com/THU-MAIC/OpenMAIC) (MIT) | **Service integration only**: this repository contains and redistributes no OpenMAIC source or build output. The plugin calls its official cloud endpoint (open.maic.chat) with an access code, is off by default (zero external requests when disabled) and keeps to the upstream daily quota; ownership and use of imported lessons and artefacts follow the upstream terms of service. |

Copyright © 2026 youufis (UNET)

---

<a id="faq"></a>

## FAQ

- **I forgot my password.** If security questions were set, use "Forgot password" on the login page; otherwise ask an administrator to reset it in User Management.
- **The AI chat does not answer.** Confirm the API key is filled in and funded under System Configuration, then run the built-in connectivity self-test — it tells you whether the model or the knowledge base is at fault.
- **Uploads fail.** Documents are capped at 10 MB and images at 5 MB (the image cap is configurable), and the extension plus content whitelist must match.
- **The companion or the assistant will not open.** The companion is student-only, the assistant is teacher/admin-only. A teacher also needs a grade and class scope set in User Management, otherwise the assistant has no teaching range to work with.
- **The exam will not submit.** Check that the current time is inside the exam window and that attempts remain. If a teacher is refused while editing questions, that is the in-flight answer lock protecting students who are still writing.
- **Classroom points did not increase.** Only activity types that support points award them, automatically on completion, and a configurable daily cap applies; teachers and admins are excluded from points and leaderboards. Title upgrades need the corresponding score percentage.
- **I upgraded or edited code but the UI looks unchanged.** Hard-refresh (Ctrl+F5). Changes involving WebSocket, speech synthesis and AI timeout behaviour need a **backend restart**.
- **How do I upgrade?**
  1. Git deployment: as admin open System Configuration → Version Management, then Check for Updates and Incremental upgrade; failures roll back automatically.
  2. Source package: unzip the new release over the old directory, keeping `backend/system_config.json` and the two `.db` files, then restart.
  3. Desktop edition: run the new installer **over** the old one; data in `%APPDATA%\smartkbs-desktop\` is preserved. Do **not** uninstall first on versions ≤9.0.0 — their data still lives in the app folder and would be deleted with it.
- **A fresh machine refuses to start.** Confirm Python is 3.11+, reinstall dependencies with `pip install -r requirements.txt`, and if a module is reported missing check whether it is listed there.

---

<a id="about"></a>

## About

**SmartKBS** — an AI-powered smart teaching platform for primary, junior secondary and senior secondary schools, with subjects, grades and classes driven by configuration.

- 👨‍💻 **Author:** youufis (UNET)
- 📧 **Contact:** [youufis@sina.com](mailto:youufis@sina.com)
- 📄 **License:** [AGPL-3.0](LICENSE)
- 🙏 **Acknowledgements:** [THU-MAIC OpenMAIC](https://github.com/THU-MAIC/OpenMAIC) (Tsinghua University, MIT — the interactive-classroom cloud engine) and [tldraw](https://tldraw.dev) (whiteboard engine, integrated under its own licence)
- 🛡 **Security acknowledgements:** thanks to Siwen Jin, Jiahao Zeng, Yanwei Sun and Zifeng Kang (Beijing University of Posts and Telecommunications, BUPT) for the private report on the Word export complexity issue — see [SECURITY.md](SECURITY.md).

The project is developed and maintained by one person, with its release rhythm shaped by real classroom use — that is where decisions such as "question bank before AI" and "no idle compute" come from. Open an issue or write an email for bugs and feature requests.
