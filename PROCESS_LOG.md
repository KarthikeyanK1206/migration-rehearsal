# Capstone Project — Process Log

### December 5 — Problem Identification and Project Planning

I wanted to address a meaningful software engineering problem rather than build a conventional AI application. I selected database migration safety because schema changes can introduce failures when older application versions continue writing to the database. I narrowed the scope to adding a derived required column, backfilling existing records, and enforcing NOT NULL constraints. I planned a declarative specification to represent migration requirements and writer behaviors. Considering the five-day timeline, I established a focused implementation scope and allocated approximately 25 hours.

### December 6 — Architecture and Implementation

Before implementation, I evaluated the project's technical complexity, feasibility, and alignment with the assignment rubric. I planned to use Codex for implementation and Claude Code for independent verification, separating development from architectural review to reduce reliance on a single AI agent.

### December 7 — Evaluation and Iterative Improvement

I considered successful implementation alone insufficient evidence of engineering quality. I prioritized strengthening the evaluation, comparing results, identifying weaknesses, and addressing potential failure scenarios. My goal was to demonstrate that the system solved a practical engineering problem rather than merely generating migration plans.

### December 10 — User Experience, Validation and Submission

I prioritized usability by simplifying technical terminology and restructuring the interface around the developer's workflow. I divided the redesign into three independent phases with separate sessions, handoff reports, and verification checkpoints.

When concurrent test execution caused interference, I withheld the commit until testing succeeded. During rubric validation, I identified that successful first-attempt executions did not demonstrate the agent's self-correction capability. I therefore planned a new demonstration showing genuine failure detection and correction.

Throughout the project, I focused on maintaining human oversight over architectural decisions, AI-generated implementations, testing, evaluation, and submission quality.
