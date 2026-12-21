# Context budget for team docs

A session's context is finite, and accuracy drops as it fills. Text the work does not need is not free: it lowers recall of the text the work does need. This file holds the practices behind TEAM.md, Standard (reads by index, per-entry caps) and where each comes from.

## Practices

- Read whole only what every session needs: TEAM.md, the repo's philosophy and principles, the team section of its ops doc. Every other long doc is read by its index (`lc team index <doc>`), then by the entries the work touches (`lc team get <doc> <term or line>`).
- One entry, one place. A glossary term, an invariant row or a TODO line has a cap (`docLimits` in `.claude/team.json`). Detail past the cap moves verbatim to a file of its own (`docs/context/<term>.md`, `docs/invariants/<section>.md`), and the entry keeps a summary and the path. A small file per entry lets a grep or a read land on a few KB.
- A doc states what is true now. What changed and when goes in the commit message, so the git log is the archive of every change; history, measurements and superseded decisions go to the evidence folder or log the entry points at, never back into the living text.
- Caps are checked by a program, not by reading: `lc team doc-limits` exits 1 on any entry over its cap. The gate runs it on every doc change and the memory lane at every wind-down.
- One fact, one place. Other docs point to it and never copy it, so a change is made once. What a doc states about the world outside it (a path, a gate verdict, a pull request, a ticket, an owner source date) is checked by a program too: `lc team drift` exits 1 on any that no longer holds.
- Wide reads go to one subagent, which returns conclusions with pointers, not the text.
- Keep the head of a prompt stable. Prompt caching then makes repeated reads cheap, though cached tokens still take room in the context.

## Tools weighed

- Index plus a lookup by term (taken): deterministic, testable, no state to sync. The hopsworks-docs MCP server works the same way (`search_docs`, then `get_section`).
- Embeddings over the docs (not taken): a vector index to rebuild at every doc change, and a retrieval that can miss the right entry without saying so. At about 1 MB of docs that change daily, grep and the index are enough.
- Prompt caching alone (not enough): it cuts cost and latency of a whole read and leaves the context as full.

## Sources

- Anthropic, Effective context engineering for AI agents: context has diminishing returns; keep identifiers and load content just in time. https://www.anthropic.com/engineering/effective-context-engineering-for-ai-agents
- Claude Code memory docs: keep CLAUDE.md under about 200 lines; the memory index is one line per entry, cut at 200 lines or 25 KB. https://code.claude.com/docs/en/memory
- Claude Code best practices: a rule that must hold belongs in a hook; a long procedure in a skill that loads on demand. https://code.claude.com/docs/en/best-practices
- Anthropic, Agent skills: three levels of disclosure (name, body, linked files). https://www.anthropic.com/engineering/equipping-agents-for-the-real-world-with-agent-skills
- Anthropic, Multi-agent research system: plans and outputs in files, subagents return references. https://www.anthropic.com/engineering/multi-agent-research-system
- Chroma, Context rot (2025): 18 models lose accuracy as input grows; focused prompts of about 300 tokens beat full ones of about 113k. https://www.trychroma.com/research/context-rot
- Manus, Context engineering lessons: the file system as memory; compression keeps a path back to what it dropped; stable prefixes for cache hits. https://manus.im/blog/Context-Engineering-for-AI-Agents-Lessons-from-Building-Manus
- LangChain, Context engineering for agents: write, select, compress, isolate. https://www.langchain.com/blog/context-engineering-for-agents
- llms.txt: a small markdown index an agent reads before it follows links. https://llmstxt.org/
- Fowler, Architecture decision record: one decision per page, superseded by a link, never edited. https://martinfowler.com/bliki/ArchitectureDecisionRecord.html
