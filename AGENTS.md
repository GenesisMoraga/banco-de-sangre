# AGENTS.md

Shared instructions for AI agents implementing or reviewing code in this repository.

## Project

Backend service for a fictional blood bank inventory (challenge "Problema 2 - Banco de sangre"):
register donations, reserve the right red blood cell unit for each request, discard expired units,
raise expiry and low-stock alerts, and list eligible donors to call.

- All data is 100% fictional. Dataset reference date: 2026-12-16 (America/Santiago).
- Source of truth, in priority order: the challenge statement (rules R1-R8, acceptance criteria
  CA1-CA7), the original files in `02_banco_sangre/`, then the decisions documented in README.md.
- Shelf life and compatibility are the challenge's simplified example rules, not clinical norms.
  Never add clinical rules the statement does not define; record ambiguities as explicit,
  documented assumptions.
- `02_banco_sangre/` is read-only: never edit, rename, reformat or regenerate its files.
  Its Spanish field names and values are mapped only in `src/blood_bank/integrations/`.
- Out of scope: user interface, authentication, platelet and plasma compatibility.

## Engineering principles

- KISS, DRY, YAGNI, SOLID, separation of concerns, high cohesion, low coupling.
- Prefer plain functions and explicit, readable code. Add an abstraction, pattern or optimization
  only for a concrete, current need.
- Change only what the task requires: no unrelated refactors, renames or formatting churn.

## Architecture

Layout: all Python code, production and tests, lives under `src/` (a source directory, not a
package): `src/config/` (settings, URLs, WSGI), `src/manage.py` and the app. The repository root
keeps infrastructure, dependencies, tooling, docs, agent instructions and the dataset. Run Django
commands from the root as `python src/manage.py <command>`. Imports are absolute (`blood_bank`,
`config`): never `src.blood_bank`, never `sys.path` changes in code; pytest (`pythonpath`), Ruff
(`src`) and Gunicorn (`--chdir src`) put `src/` on the import path.

Modular Django monolith with a single app, `src/blood_bank/`:
- `domain/`: pure Python business rules (R1-R8). No imports from Django, HTTP or persistence;
  never reads the clock (dates and instants are arguments).
- `services/`: use cases; they own transactions, the inventory lock and orchestration.
- `models.py`: persistence, relations, indexes and database constraints.
- `api/`: thin serializers and views (validation and HTTP mapping only).
- `integrations/`: adapters from the original files to internal types; centralized mappings.
- `management/commands/`: reuse the same services as the API.
- `clock.py`: the only source of current time. No Django admin: no user interface in scope.

Not allowed: business logic in signals, generic repositories, DI containers, additional
architectural frameworks, task queues, database triggers.

Dependencies of the approved stack may be added without further approval: Django, Django REST
Framework, drf-spectacular, psycopg, Gunicorn, WhiteNoise, dj-database-url, pytest, pytest-django,
pytest-timeout and Ruff. Any other direct dependency needs a technical justification and explicit
authorization.

## Code conventions

- English for code, identifiers, comments, docstrings, tests and commit messages. Spanish for
  README.md, architecture/decision documents and OpenAPI descriptions. API error messages are in
  English; error codes (UPPER_SNAKE) are the contract.
- Follow Python and Django conventions. Ruff is the formatter and linter (see `pyproject.toml`).
- Type hints on public functions and on all domain code. Use enums and named constants for rules.
- Comments explain non-obvious decisions only. No redundant comments or dead code.
- Reference rule and criterion ids (e.g. R4, CA2) in test names or docstrings for traceability.

## Business invariants

- One definition each for: compatibility (R3), shelf life (R1), expiry (`today >= expires_on`
  means expired), allocation priority (R4: identical group, then compatible non-O-, then O-;
  earliest expiry first; `unit_id` tiebreak), state transitions (R2), donor eligibility (R8) and
  alert thresholds (R7). Never re-implement them; a SQL filter mirroring a domain rule needs an
  equivalence test.
- Unit status changes only through the central transition service, which writes a
  `BloodUnitEvent` in the same transaction. Terminal states (`transfused`, `discarded`) never change.
- At most one active reservation per unit. `Reservation` is the only source of reservation timing.
- The event log is append-only from the application. Events are ordered by `(occurred_at, id)`
  everywhere: history, latest event, invariant checks and API.
- Idempotency: `request_id` plus a normalized fingerprint of the clinical payload (`requested_at`
  excluded). Same id and payload returns the stored outcome; a different payload is a conflict.
  Retries never create or re-assign reservations. A request's original outcome is immutable.
- An expired unit is never reserved or transfused. Mandatory discards made while evaluating an
  operation persist even when that operation is rejected.
- Outcomes that must keep side effects are returned as results and committed; precondition
  violations raise and roll back; technical errors propagate and roll back everything.
- Reads report the effective state (expiry applied in memory) and never write.

## Concurrency and transactions

- Every inventory write runs inside `inventory_transaction()`: `transaction.atomic()`, then the
  global transactional advisory lock, then the effective instant from the injected clock.
  Write helpers receive that `InventoryTransaction` object.
- Use an `InventoryTransaction` only inside the `with inventory_transaction()` block that created
  it; never store, return or reuse it after the block ends.
- Production code never modifies inventory outside this protocol. Tests may insert fixture rows
  directly only to arrange state.
- Lock order: advisory lock first, rows after. Keep transactions short; no network or file I/O
  inside them.
- PostgreSQL constraints back the invariants. In-memory locks are never a correctness mechanism.
- Lock timeouts map to HTTP 503 `INVENTORY_BUSY`; the request can be retried with the same id.

## Time

- Get the current time only from `blood_bank.clock`. Ruff DTZ flags naive datetimes,
  `datetime.now()` and `date.today()`, but it does not enforce this convention by itself: tests
  and code review must also check it.
- Instants are timezone-aware and stored in UTC; local dates use America/Santiago. The 24-hour
  reservation window is elapsed UTC time; unit expiry uses local dates.
- The timeline is monotonic: the first timestamped write of a transaction fails with
  `CLOCK_REGRESSION` if its instant precedes the latest recorded instant. Transactions that write
  nothing never fail this check.
- Correctness never depends on the periodic maintenance job.

## Testing

- TDD per behavior: RED, GREEN, REFACTOR. Write the test first and confirm it fails for the
  expected reason: a new interface's stub `NotImplementedError`, then assertions on business
  behavior; never import, syntax, fixture, configuration or infrastructure errors.
- Expected values come from the statement, `02_banco_sangre/ejemplos_aceptacion.json` or
  independent reasoning, never from the production code under test.
- Never hardcode dataset-specific identifiers, dates, quantities or expected outcomes in
  production logic to satisfy acceptance tests. Production behavior must generalize to valid
  inputs beyond the provided dataset.
- Tests live in the app's `src/blood_bank/tests/` package (never a `tests.py` module), grouped as
  `unit/` (pure domain), `integration/` (PostgreSQL: models, services, integrations, concurrency,
  API) and `acceptance/` (CA1-CA7, dataset), with shared fixtures in `conftest.py`. Create each
  one only when it has content.
- Tests are deterministic and isolated. Integration and concurrency tests use real PostgreSQL.
  Synchronize threads with events and lock-wait detection, never arbitrary sleeps; every wait has
  a timeout. Check database invariants after service, concurrency and dataset tests.
- Never weaken an assertion, change an expectation without a business-contract reason, or delete,
  skip or xfail a test to hide a failure. Acceptance tests end with no skip, xfail or xpass.

## Safety and Git

- No secrets in the repository. Keep `.env.example` in sync with settings.
- No destructive operations on persistent databases (including `make reset-demo`) without
  explicit authorization. Tests use only the isolated test database.
- Never overwrite or revert user changes. No commits, pushes, deployments or history rewrites
  without explicit authorization.

## Commands

<!-- Keep in sync with the Makefile. -->
- `make help`: list the available targets (also the default goal).
- `make up` / `make down`: start (bootstrap --demo loads the dataset and replays its requests,
  then the API and maintenance start; waits until the API answers HTTP) or stop; `down` keeps
  data.
- `make test`: full pytest suite on PostgreSQL; `ARGS` passes extra pytest arguments, e.g.
  `make test ARGS="src/blood_bank/tests/integration -q"`.
- `make lint`: Ruff lint and format check, `uv lock --check`, Django system checks and
  `makemigrations blood_bank --check --dry-run`.
- `make fmt`: apply Ruff formatting and safe fixes.
- `make defense-demo`: the defense scenario (30 O- requested, 12 available) on the isolated test
  database, printing the real HTTP answers.
- `make reset-demo CONFIRM=yes`: destructive; erases the demo database and loads it again. Never
  run it on the user's resources without explicit authorization.

## Definition of done

1. Run the relevant tests, then the full suite when feasible.
2. Run `make lint`.
3. Review the whole diff for scope, leftovers and secrets.
4. Report changed files, relevant decisions, the commands run with their actual results, and any
   validation that could not be run and why.

Never invent or extrapolate test results, coverage, performance figures or reviews.

## Implementation mode

When asked to implement something:
- Read the relevant requirements and existing code; identify the invariants the change affects.
- Work in small TDD increments and implement only the requested scope.
- Do not change an approved architectural decision without stating and justifying it first.
- Finish with the Definition of done report.

## Review mode

When asked to review code or architecture:
- Stay read-only: do not modify implementation or test files without explicit authorization, and
  never apply your own suggestions.
- Whenever practical, review the implementation independently before reading previous review
  conclusions or implementation summaries.
- Review staged, unstaged and relevant untracked files; `git diff` alone may not contain the
  complete implementation. Include the quality of the tests in the review.
- Derive expectations independently from R1-R8 and CA1-CA7; passing tests are not proof of
  correctness. Actively look for counterexamples that violate business invariants.
- Look for functional bugs, race conditions, data-integrity problems, regressions, missed edge
  cases, requirement violations and over-engineering. Prefer real defects over style preferences
  and avoid hypothetical refactors.
- Approved architectural decisions are the baseline, but challenge them when there is evidence of
  a correctness, maintainability or performance problem: explain the impact and propose
  alternatives without changing the implementation.
- Run the available tests when possible, only against the isolated test environment.
- Report each finding with severity, file and line, problem, reproduction scenario, impact and
  recommended fix. Severities: P0 critical correctness or data-integrity failure; P1 major
  functional defect or requirement violation; P2 relevant edge case or maintainability issue;
  P3 minor improvement.
- Distinguish confirmed defects from potential risks and optional improvements, and state any
  uncertainty explicitly.
- If there are no relevant findings, say so. Never invent issues. The user decides what changes.

## AI usage documentation

The README section on AI usage (in Spanish) states only facts that actually happened: tools used,
what they produced, what was questioned or corrected, and how it was validated. Never claim a
review, result or contribution that did not occur.
