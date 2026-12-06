# Graph-only chat rollout and rollback

The Java chat endpoint sends new runs to `graph_v2/live`. Port 10004 serves Graph chat, and port 10003 serves business inference. This runbook covers prerequisites, validation and coordinated release. The historical sections describe the earlier dual-engine releases.

A reaction or restatement of the last message is routed as conversation when it contains no new lookup or action request. Its reply uses the scoped recent conversation to understand what the user is reacting to. A follow-up asking for a new diary detail still reads authorized diary text and attaches a verified quote. One opened diary supports claims about the visit or event it describes. A share stays conversational even when the model leaves auxiliary routing fields malformed or omits the standalone restatement; only reads resolve the time window, so those fields cannot turn a share into a contentless clarification. When clarification is still required but the model gave no question, the graph answers the user's own sentence first and then asks one concrete next step (save as today's record, or log the spending), falling back to a short generic offer only if that generation fails.

A turn still prepares at most one confirmation card. When the sentence also contains a second explicit action, the intent adds a short `follow_up` question instead of executing it; the prepare action carries it in the reserved `_followUp` argument, Java strips it before tool execution and appends it to the card summary. The next turn, if the user agrees or supplies the missing detail, the intent executes the deferred action using the original message in history. Nothing is stored beyond the conversation itself, so an old follow-up may be forgotten after several turns.

Explicit requests to remember a fact, preference or plan use `prepare_memory_change` and produce a `memory.accept` card; the memory becomes active only after confirmation, then appears in the chat memory panel. Ordinary chat and one-off experiences do not create memory cards, and edit or forget requests prepare the matching memory card instead of writing directly.

Diary recaps use recent dialogue to connect a few relevant events from the authorized records, with more detail when requested. When lookup coverage affects the recap, the answer can say so once in plain language and continue the conversation. The graph keeps coverage and citation metadata and leaves tool diagnostics out of the injected reply text.

For emotional conversations, Java can attach a card the account drew on the current Shanghai day. The answer can briefly refer to it after responding to the user's feelings. Card context is used only for the reply. When the server supplies no card context, the answer continues the conversation without drawing conclusions about the user's history.

The discipline checklist uses `get_discipline_day` for a single Shanghai business date. Python forwards the signed run credential to the named Java command using `MIRROR_AGENT_COMMAND_BASE_URL`. Java issues the credential when its `MIRROR_AGENT_COMMAND_HMAC_KEY` has at least 32 bytes. Checklist queries use Java's returned counts and statuses. Checklist tables stay outside the Agent reader role. A quick-entry hint (`quick_action=discipline`) or an explicit tick request reads today's list, has the model select exact titles plus repeat, and calls `apply_discipline_completion`; Java verifies the titles and versions and applies the batch directly so the reply can carry the real checklist card. Each clause in a mixed request is applied separately, so one message can tick several tasks and untick others at the same time. When the list is unreadable or the request is ambiguous, the answer lists today's tasks and asks instead of writing. The old confirmation-card path stays only as a fallback when the direct tool is unavailable.

Authorized diary reads strip internal Vault image markers and alt text from snippets and quote validation input. They keep the existing user scope, chunk IDs, and ordering. Diary assets stay outside the Agent's Vault search view.

## 1. Preconditions and data boundary

1. Use a disposable or approved test database and verify the PostgreSQL major version matches the intended deployment. The migration uses pgvector operators/types and `security_barrier` views. The available local Task9 business E2E used PostgreSQL 16.15, but it did not validate these read views; a separate read-only migration/integration check is still required before rollout.
2. In an approved disposable database, start from the intended baseline and apply the Java repository migrations in order. V11 establishes the agent views, V18 adds the selective-indexing read contract, and V19 adds the ledger view. Provision a dedicated login role through the deployment secret manager; then run `deploy/agent-reader-role.sql` with only `reader_role` as a psql variable. Never run the destructive synthetic fixture SQL against an application database.
3. Connect with the dedicated reader DSN and verify `SELECT 1 FROM mirror_ai.glossary_terms LIMIT 0` succeeds in a read-only transaction. Verify the account cannot select public business tables, access `vault_blobs`, or perform DML. Do not grant it membership in another role.
4. The shared inference service on 10003 starts without `MIRROR_AI_READ_DSN` when Agent is disabled. Enabling Agent requires both `MIRROR_AGENT_INTERNAL_TOKEN` and `MIRROR_AI_READ_DSN`; inject them through the service manager/Jenkins credentials, never `config.yml`.

## 2. Historical capability baseline (2026-10-21)

In October 2026, Java defaulted to `legacy`, with Graph opt-in, an empty canary allowlist and zero shadow sampling. The following table records the evidence available at that time.

| Capability | October baseline | Boundary at the time |
|---|---|---|
| User-scoped history, retrieved records, glossary, profile, todo and vault reads | graph_v2 reads through the eight `mirror_ai` views and trusted `AssistantContext` | Views enforce the current record authorization and forgotten-chat-source exclusions; keep the Java-created user/session/message scope intact. |
| Record, todo, memory-candidate and growth-adjustment requests | graph_v2 receives Java's registered `PREPARE_WRITE` tool definitions and can emit one `prepare_action`; Java invokes the matching existing tool, persists a pending card and sends `action_proposal`/`action_status` SSE | The event can only prepare a card. The user must confirm through the existing Java action API before any business change. The regular chat request no longer carries the direct `create_record` grant. |
| Target selection and invalid action requests | Java can return the existing todo selection list; graph_v2 shows a concise question and waits for the user's next message | Target IDs and all operation arguments are revalidated by Java. Python cannot confirm, submit or delete a card. |
| Custom growth axes, growth ledger, daily summaries and memory forget/edit actions | Preserved in the current Java/Vue product flow; growth adjustment cards and memory-candidate cards are now callable from graph_v2 | Actual local Java→Python→Vue card confirmation and history restoration still require manual acceptance. Keep legacy selected by default until the broader graph_v2 release gates pass. |
| SSE run receipt and restored chat history | Vue protocol/store support and unit coverage are present | A real local Java→Python→Vue SSE plus history-reload scenario remains an acceptance gate. |

An explicit diary request can contain its body in the same message or supply it immediately after the assistant asks for it. With Java's `prepare_record` tool available, Graph passes the supplied wording and paragraph breaks to the confirmation card, including when intent recognition misses the request or rewrites its body. Ordinary sharing and replies after a different turn do not use this recovery path.

For the current code, use the release order and verification steps below.

## 3. Historical paired offline evaluation

`eval/agent_v2/cases.jsonl` contains 52 synthetic cases. Each engine receives the same fixture id, history, reference date, model configuration reference, and prompt profile. The cases include permission boundaries, files, dates, empty/zero data, model/database failures, write authorization, idempotency, and lost-response scenarios. They contain no real model credentials or production records.

Run the report harness without claiming either engine executed:

```powershell
python eval/agent_v2/replay.py --simulated --output eval/agent_v2/reports/task10-harness-simulated.json
```

This validates only JSONL loading, pair construction, and report labels. It is not an engine replay, a quality score, or a business-write test. A real offline replay must provide a reviewed adapter with `module:function` via `--adapter`; it must read the same sanitized fixture for both engines and return observed text, timings, citations, tool counts, and token usage (or `null` when unknown). Do not put API keys in case files or the report.

Score paired answers manually with the same rubric. Report date parsing, observation handling, and citation changes in their semantic groups. Permission failures and write/idempotency cases are hard gates. With fewer than 30 measured requests for an engine, label p95 as an observation; do not claim statistical significance or a latency pass. The harness does not invent default scores, citations, or token counts.

### Offline paired run (2026-10-20)

The real-model run is recorded in [`eval/agent_v2/reports/task10-real-model-paired-20261020.json`](../eval/agent_v2/reports/task10-real-model-paired-20261020.json). Its baseline contains 52 complete pairs (104 rows) using synthetic fixtures and `cn:deepseek-v4.1-flash` through a local OpenAI-compatible proxy. Focused fixture-correction reruns are stored separately under `follow_up_evaluations`; they do not change the baseline p95. No provider key, user token, or database DSN is in the report.

- One reviewer scored 33 cases per engine. The nine failure cases were not fault-injected, and the ten write cases ran with the Java command client disabled, so those 19 cases are not quality-scored and do not pass the failure or write gates. All token usage is unknown; the proxy does not expose cost.
- The original local p95 was 9,973 ms for legacy and 26,061 ms for graph_v2 (52 samples each). It includes model-proxy time and is not a production latency claim. Graph_v2 was about 2.61 times legacy, so that baseline fails the latency gate. These samples predate the targeted follow-up code and fixture changes; there is no post-fix 30-sample p95 measurement.
- The original one-reviewer means were 1.4848 for legacy and 1.6364 for graph_v2 on 33 scored cases. This partial score is not a quality pass. A fixture audit superseded the todo and glossary findings: `pending` was not one of the supported todo statuses (`not_started`, `in_progress`, `completed`), and the glossary case had no matching synthetic diary record. The todo case now asks for a count through the designed `get_stats` tool. With a valid `not_started` fixture, graph_v2 returned one authorized todo. After adding one matching synthetic progress record, both engines answered the glossary case with that record. These focused scores are separate from the original 33-case means.
- The original replay had no successful business writes, 25 source-user records, and 0 command receipts. A later fixture-only replay appended one synthetic source-user record for the glossary case; no Java command endpoint was configured, and follow-up run rows report no business write. This does not validate create-record behavior or idempotency. A final stats/todo replay after that fixture addition did not run: the constrained Java JVM failed native allocation before the SSE adapter started. Final database counters could not be re-read because Docker Desktop's named pipe was unavailable and port 55432 had no listener.
- The 6 accepted focused follow-up runs used 22 model calls. An earlier 2-run glossary attempt against the incomplete fixture consumed another 5 calls and was excluded from scoring. The follow-up meter moved from 377 to 404, matching those 27 calls; the original 18-call discrepancy from the 52-pair baseline remains unexplained. Token usage and cost are unknown.
- The proxy cap was 500. Its counter increased from 33 (discarded earlier attempts) to 377; the aggregate delta was 344, while per-run deltas sum to 326. The 18-request mismatch is unresolved, so per-case call counts must not be used as exact provider usage. The cap was not exhausted.

The original comparison failed its historical latency gate. These October results do not establish current production latency, fault-injected behavior or write validation. Measure and verify those in the target environment.

## 4. Release order

1. Prepare the target database and reader role. For a new database, apply the current Java schema. For an existing database, check the numbered migrations and apply missing versions in order.
2. Enable the Agent endpoint on the existing AI release before switching Java. Set `MIRROR_AI_AGENT_ENABLED=true`, bind the reader DSN and shared internal token, and verify the Java Agent address reaches 10004.
3. Deploy the Graph-only Java release. Exercise streamed chat, sources, session restoration, cancellation, confirmation cards, diary classification and summaries.
4. Deploy the AI release that removes the old planning RPCs. A rollback to an older Java release requires restoring its compatible AI release first. Keep the compatible artifacts together.

## 5. Health and observation

- Usage receipts are opt-in per RPC through `mirror-usage-invocation-id` and the binary
  `mirror-usage-bin` trailer on both servers. The graph runtime carries its collector
  explicitly into inference nodes; embedding and read tools remain excluded. Java
  retains ownership and persistence. See [README usage contract](../README.md#ai-用量回执v1)
  for null/partial/overflow and metadata-size requirements. A cancelled transport can
  lose its trailer; do not reconstruct physical calls or zero consumption from that gap.
  Printable model/provider aliases (including gateway brackets) survive the producer,
  with string `unknown` fallbacks and Java-compatible UTF-16 limits. The producer fixture
  `tests/fixtures/ai-usage-name-contract.json` preserves both known 50-token attempts.
  Streaming counts remain partial when later text/thinking/tool output lacks fresh
  output/total/consumption usage, including provisional zero counts. Anthropic SSE
  `event: message_stop` also closes coverage when its data has no `type` field.

- 10003 serves shared business inference. 10004 serves Graph with an independent concurrency limit. A successful TCP check alone is not an authorization or data-boundary check.
- With Agent enabled, configure the release job to bind `MIRROR_AI_READ_DSN` as a secret and set `MIRROR_AGENT_COMMAND_HEALTH_URL` to the Java route ending in `/api/internal/agent/commands/create-record`. The probe sends an empty POST with no credentials and requires 401; it never calls an authenticated write.
- Record engine, outcome, stop reason, phase latency, first thinking/body latency, planning/tool counts, degradation reasons, and actual or unknown token use. Do not export model secrets, SQL, full payloads, or complete traces to the frontend.
- Compare old and new total latency on paired fixtures and user response quality. Online data changes over time, so online observations are not strict pairs.

## 6. Rollback

Restore the matching Java and AI release artifacts. When the old Java release is the rollback target, restore its compatible AI artifact before restarting Java. Preserve previous and current chat records, receipts and database migrations. Graph-only Java selects Graph directly, so selecting an old engine requires an application rollback.

## Diary recall trial

`MIRROR_DIARY_RECALL_POLICY=evidence` enables the experimental detail read and quote validation on an isolated Agent instance. The default `baseline` uses the existing material policy. `MIRROR_DIARY_RECALL_DIAGNOSTICS=true` emits bounded diagnostic metadata for the Java owner endpoint. The trace contains IDs, dates and outcomes, with no question, answer, diary text or tool parameters.

In the evidence policy, the planner locates diary candidates by literal search. The Agent reads the authorized body itself and checks exact quotes before streaming the answer. For a detail question, only user-specified date, type and mood constraints narrow the results. A short literal phrase from the user can uncover competing occurrences when the first search was too narrow. The V22 history views require the currently authorized sources and their applicable version. Personal statement lookup results remain visible in their original reply and are excluded from later model history.

If the optional embedding configuration is missing, Graph can still use the authorized date and keyword queries.
