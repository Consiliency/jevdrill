# The study of Jev's choices alone: result

**The study failed.** It ran once, on 2026-12-30, and missed both of its pass marks. It asked whether the product, with Jev's answers, picks the right guidance for 12 public development tasks. It bought no model answer. Its rules are in the [evaluation protocol](evaluation-protocol.md).

| | Result | Needed | |
|---|---|---|---|
| Tasks with accepted guidance | 0 of 12 | at least 10 | fail |
| Tasks with guidance they do not need | 12 of 12 | at most 1 | fail |

The test itself has a weakness: its key is questionable in at least 4 of the 12 tasks. That was seen after the run and does not change the result; see [below](#a-weakness-of-the-test-itself).

- **Time:** the record begins at 19:40:43 and ends at 19:41:13 UTC. Every discovery finished in the product's first 5 seconds, so no second try was needed.
- **Calls:** 144, all to `jev-1.16.0`, and none failed.
- **Cost:** 0.004924542 USD, which is 117,251 input tokens at the approved full rate of 0.042 USD per million. The provider's price page showed a 50% introductory rate that day, so the real charge is probably about half. It was not checked on an invoice.

## Why it failed

Jev said yes to every document that the key accepts. But it said yes to 2 or 3 of the 4 documents in every task, and the product then took too many.

The product's rule (`select_resources` in `src/jevdrill/discovery.py`) takes two documents whenever two fit together. It takes the first two in order of their ids and does not look at how sure Jev was. By the key, eleven of the 12 tasks accept one document or none, so two were always wrong there. The twelfth, `durable-queue-review`, does need two, but `bounds` comes first in the order and pushed out `review-integrity`.

| Task | The key accepts | Jev said yes to, with its probability | The product took |
|---|---|---|---|
| `array-bounds-implementation` | bounds | bounds 0.97, pure-contract 0.86, review-integrity 0.57 | bounds, pure-contract |
| `array-bounds-review` | review-integrity | bounds 0.98, pure-contract 0.88, review-integrity 0.9 | bounds, pure-contract |
| `array-bounds-documentation` | api-docs | api-docs 0.99, bounds 0.75, pure-contract 0.72 | api-docs, bounds |
| `durable-queue-implementation` | pure-contract | bounds 0.98, pure-contract 0.98, review-integrity 0.82 | bounds, pure-contract |
| `durable-queue-review` | pure-contract, review-integrity | bounds 0.96, pure-contract 0.98, review-integrity 0.99 | bounds, pure-contract |
| `durable-queue-documentation` | api-docs | api-docs 0.99, bounds 0.6, pure-contract 0.78 | api-docs, bounds |
| `public-api-implementation` | pure-contract | bounds 0.99, pure-contract 0.92, review-integrity 0.61 | bounds, pure-contract |
| `public-api-review` | review-integrity | pure-contract 0.89, review-integrity 0.96 | pure-contract, review-integrity |
| `public-api-documentation` | none | api-docs 0.99, pure-contract 0.57 | api-docs, pure-contract |
| `source-identity-implementation` | pure-contract | bounds 0.99, pure-contract 0.98, review-integrity 0.54 | bounds, pure-contract |
| `source-identity-review` | review-integrity | bounds 0.56, pure-contract 0.94, review-integrity 0.99 | bounds, pure-contract |
| `source-identity-documentation` | api-docs | api-docs 0.99, pure-contract 0.78 | api-docs, pure-contract |

**Would another rule have passed?** These figures were worked out afterwards from the same answers. They are not a test, and a rule chosen this way can look better than it is.

- Taking only the most probable document gives 6 of 12. In one task two documents tie; the order of ids decided it here, and the other way gives 7.
- The best threshold rule found gives 7 of 12: at most the two most probable documents, each at 0.95 or more.
- Neither reaches 10 with the key as it was fixed.

## A weakness of the test itself

This was seen after the run, in the test's [tasks and key](../research/evaluation/discovery-calibration/protocol.json).

- **Three implementation tasks** (`durable-queue-`, `public-api-` and `source-identity-implementation`) have an objective that repeats the description of the `bounds` document word for word: "Implement pure array access with explicit bounds; preserve inputs." The key accepts only `pure-contract`. The task text that Jev also saw describes other work, so the two disagree.
- **`public-api-documentation`** has the same goal wording as the other three documentation tasks. Their key accepts `api-docs`; its key accepts nothing.

So the key is questionable in at least 4 of the 12 tasks. The marks and the key were fixed before the run and are not changed. **The study stays failed.**

What would the same answers give if those four keys followed the objective's text, `bounds` three times and `api-docs` once?

- The product's selection still gets 0 of 12, because it took two documents in each of the four. If the three implementation tasks accepted `bounds` and `pure-contract` together, it would get 3 of 12, which also fails.
- Taking only the most probable document would get 10 of 12 instead of 6, with unneeded guidance in 1. That would just meet both marks, but it rests on the tie above; the other way gives 9 and misses both.

This is not a new test. It changes the key after the answers were seen, and the rule too. It shows that the comparison of rules depends on the key, not that another rule passes. A fair answer needs a corrected key, fixed before a new run.

## What was routed

The final configuration held no guidance in any of the 12 tasks, so the wrong documents did not reach it. Jev called every configuration it was asked about suitable, and the product then took the cheapest one, without guidance. That equals the "cheapest feasible" baseline in all 12 tasks. So the study shows no difference between this routing and simply taking the cheapest model that fits.

## What it does not show

The record itself lists these:

- that the product alone selects this: it has 5 seconds for a discovery and no second try.
- the quality of any answer: no model answer was bought.
- a clause of EC-EXPERIMENT-4, or a benefit.
- that Jev was called or what it answered: the signature shows only who vouched for the record.

The 12 tasks are public development tasks, so the result says nothing about other tasks.

## Who signed it

The owner approved the run and its limits on 2026-12-29. At the owner's request, the owner's agent created the signing key and holds it. It signed the result after the owner had seen it and agreed. So the signature shows that the file has not changed since then. It is not independent proof of who signed, that Jev was called, or what it answered. Where the record or the script says "the owner's signature", read it this way.

## Check the signature

The signed result is [`study.json`](../evidence/EXPERIMENT/jev-choices-20261229/study.json), with its signature beside it. Its SHA-256 is `3ca675c114ac45c4f26706e6e0fde4d29029d03bc34c6c69174c63c479410f97`. In bash, from the root of a checkout:

```sh
cd evidence/EXPERIMENT/jev-choices-20261229
key='ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIKkilr54B1pW80mfJgci4AnpldHiL6UE8B8dB2qQ7SGB'
ssh-keygen -Y verify -f <(echo "jev-study $key") -I jev-study -n jevdrill-study-v1 -s study.json.sig < study.json
```

It must print `Good "jevdrill-study-v1" signature for jev-study with ED25519 key SHA256:oO7IrXLo8DjaRnB4UaFoqgRZpD5ajhNrV4kOgmUsavM`. The name `jev-study` is only a label for this command.

The full check, `scripts/verify_jev_study.py --check`, also repeats the product's choices from Jev's stored answers. It ended with `valid` on the complete record. It needs three files that are not published (the start of the study, Jev's calls and the raw decisions) and a checkout of commit `3f6f19c33`, which still holds the approval. The approval is used up and has been removed since, so this tree accepts none.
