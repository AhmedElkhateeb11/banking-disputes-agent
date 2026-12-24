# 0010 — Use reciprocal rank fusion for policy search

**Decision** — Use hybrid search (BM25 and dense, fused by reciprocal rank) for `search_policy`.
The agents get the tool in a later change, with before/after evals.

## Context

Analysts ask about a particular procedure, describe a situation in their own words, or need several
rules to reach a decision. Search has to cite the clause identifier and source file. The existing
agents still receive their original policy and tool lists so their saved model answers remain usable.

The corpus has 79 DHP clauses, 34 SOP steps and 10 fraud playbook entries. Each entry retains its
title where present. The supplied documents name no individual approver. The initial approval authority
is the repository manifest in `services/retrieval/approved.sha256`. Its hashes identify the exact
supplied files. Review changes to the files and manifest together. A new file outside the manifest is
ignored and a changed digest aborts ingestion. No customer or merchant evidence enters this index.

The seed service runs the ingestion after it creates the bank schema (`scripts/seed_bank.py`), and
`uv run python -m scripts.ingest_policy` runs it alone with the owner connection.
It replaces the active set atomically, retiring absent clauses and retaining prior versions by digest.
The reader gets SELECT only. The actor has no grant. Search excludes unapproved, retired and incompatible
model revisions. Only the analyst may call the tool. Retrieval scores order evidence and confer no
authority to approve an action.

## Comparison

[Measured run](../../results/retrieval/20261224T214013Z_retrieval.json) on
[44 authored questions](../../data/retrieval_eval/queries.jsonl), including six per dispute type
and eight cross-cutting questions. The run records the base commit of the uncommitted worktree,
input hashes, model archive digest, per-kind scores and each gold clause's rank. No sampling or LLM
prompt was used. Recall is the mean fraction of each question's gold clauses found. MRR averages the
reciprocal rank of the first correct clause. An absent hit contributes zero.

| Method | Recall@1 | Recall@3 | Recall@5 | MRR |
| --- | ---: | ---: | ---: | ---: |
| BM25 | 0.6932 | 0.8864 | 0.9091 | 0.8306 |
| Dense | 0.6364 | 0.8636 | 0.8864 | 0.8150 |
| Hybrid | 0.7386 | 0.8977 | 0.9091 | 0.8696 |

- BM25 uses case-folded word tokens, clause IDs and text, positive IDF, k1 = 1.5 and b = 0.75.
- Dense search embeds clause text and queries with the same CPU model. The measured model is
  sentence-transformers/all-MiniLM-L6-v2 from Chroma's ONNX export, pinned by archive and file SHA-256.
  We use it through ONNX Runtime and tokenizers, the same runtime as the injection guard, instead of
  adding FastEmbed. BGE-small was not measured. The run used ONNX Runtime 1.32.0, tokenizers 1.0.1 and
  NumPy 2.5.5.
- Hybrid adds 1 / (60 + rank) from each list, starting at rank one. Only positive BM25 matches
  contribute lexical votes. Clause ID breaks ties. The in-memory evaluator uses normalized dot products
  and Postgres uses pgvector cosine distance. Both pass similarities to the same ranking code.
  The database test compares their top five after excluding an unapproved and a retired row.

Hybrid tied BM25 at five and led at one, three and MRR. Prefer the higher early recall because
analysts inspect the top suggestions first. Multi-clause recall@5 was only 0.75 for all methods.
A search result alone cannot establish that every relevant rule has been considered. We deferred a
reranker because it adds a second model and cannot recover clauses absent from its candidate set.
These are selection results on a small authored set. They do not measure downstream dispute outcomes.

## Operations and consequences

The warm in-memory comparison averaged 12.97 ms per query for all three rankings together.
It excludes loading, corpus encoding, database round trips and MCP. The model and tokenizer add
91,099,267 uncompressed bytes. The shared service image (`services/agent/Dockerfile`) downloads and
checks them at build time, so the read-only containers need neither network access nor a writable cache.
We checked this by encoding a query in the built image with `--read-only --network none`.
`make retrieval-eval` reproduces the table; its first run downloads and verifies the model into `.cache/`.
Rerun after corpus, label, tokenizer, model, ranking or filtering changes. Reingest after corpus or
embedding changes. Measure agent behavior separately before enabling this tool for any agent.
